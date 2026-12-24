"""Runs the dedicated CloakBrowser that VOZ pages open in, shared by every server and one-off command."""

import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

from .idle_close import MARKER, active_browser, hidden_pid, send_command, take_lock
from .models import JsonDict
from .window import OFFSCREEN, has_windows, hide_windows, show_windows

# The browser's locale and timezone match the site it opens, because Cloudflare can notice a mismatch.
LOCALE, TIMEZONE = "vi-VN", "Asia/Ho_Chi_Minh"
LAUNCH_SECONDS = 30  # The first start after the download is slow.


class BrowserUnavailable(RuntimeError):
    """The dedicated browser could not be downloaded or started."""


class BrowserCdpManager:
    def __init__(self, state_dir: Path) -> None:
        # Chromium needs an absolute path, otherwise it resolves against its own directory.
        self.profile = (Path(state_dir) / "browser-profiles" / "cloakbrowser").resolve()
        self._keep_localhost_off_proxy()

    def endpoint(self) -> str:
        """Make sure the browser runs, and return the address of its local control port."""
        hidden = self._hiding_enabled()
        active = active_browser(self.profile)
        if active is None:
            self._launch(hidden)
            active = active_browser(self.profile)
        elif hidden:  # Does nothing to a browser whose window belongs to the user.
            self._keep_hidden()
        else:  # VOZ_SHOW_BROWSER was set after another server had hidden it.
            self.hand_to_user()
        if active is None:
            raise BrowserUnavailable("CloakBrowser vừa mở đã bị đóng.")
        return active[0]

    def reveal(self) -> None:
        """Show the hidden browser because the user has something to do in it."""
        if pid := hidden_pid(self.profile):
            show_windows(pid)

    def conceal(self) -> None:
        if pid := hidden_pid(self.profile):
            hide_windows(pid)

    def hand_to_user(self) -> None:
        """Show the browser and stop managing it: from now on the user closes it."""
        pid = hidden_pid(self.profile)
        (self.profile / MARKER).unlink(missing_ok=True)
        if pid is not None:
            show_windows(pid)

    def install(self) -> JsonDict:
        """Download the browser if needed, so that the first search does not have to wait for it."""
        self._binary()
        return self.status()

    def status(self) -> JsonDict:
        """Describe the browser without opening it."""
        try:
            from cloakbrowser import binary_info
        except ImportError as exc:
            raise BrowserUnavailable("Chưa cài thư viện cloakbrowser.") from exc
        override = os.environ.get("CLOAKBROWSER_BINARY_PATH")
        try:
            info = {"installed": Path(override).exists(), "version": None, "binary_path": override} if override else binary_info()
        except (RuntimeError, ValueError) as exc:  # Unsupported system, or a bad CLOAKBROWSER_VERSION.
            raise BrowserUnavailable(f"CloakBrowser không chạy được trên máy này: {exc}") from exc
        return {
            "ok": bool(info["installed"]),
            "browser_version": info["version"],
            "browser_path": info["binary_path"],
            "profile": str(self.profile),
            "running": active_browser(self.profile) is not None,
        }

    def _keep_localhost_off_proxy(self) -> None:
        # Only when a proxy variable exists: NO_PROXY alone makes Python ignore the Windows system proxy.
        names = {name.lower() for name, value in os.environ.items() if value}
        if names & {"http_proxy", "https_proxy", "all_proxy"}:
            current = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
            if "127.0.0.1" not in current:
                os.environ["NO_PROXY"] = os.environ["no_proxy"] = ",".join(filter(None, [current, "127.0.0.1"]))

    def _binary(self) -> str:
        # CloakBrowser's update notice suggests a version that needs a license key on every launch.
        os.environ.setdefault("CLOAKBROWSER_AUTO_UPDATE", "false")
        try:
            from cloakbrowser import ensure_binary
        except ImportError as exc:
            raise BrowserUnavailable("Chưa cài thư viện cloakbrowser.") from exc
        try:
            return str(ensure_binary())
        except Exception as exc:  # The wrapper raises its own, httpx's and system errors.
            raise BrowserUnavailable(f"Không tải được CloakBrowser: {exc}") from exc

    def _command(self, binary: str) -> list[str]:
        from cloakbrowser import build_args
        from cloakbrowser.config import persistent_seed_args

        # The seed is stored in the profile, so VOZ sees the same computer every time.
        args = build_args(True, persistent_seed_args(self.profile, True, None), timezone=TIMEZONE, locale=LOCALE, headless=False)
        if platform.system() != "Linux":  # Only containers need this, and VOZ pages carry third-party ads.
            args.remove("--no-sandbox")
        # Port 0 lets Chromium pick a free port. It overwrites DevToolsActivePort on start; never delete that file,
        # because a running browser does not write it again.
        return [
            binary,
            *args,
            "--remote-debugging-port=0",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={self.profile}",
            "--no-first-run",
            "--no-default-browser-check",
        ]

    def _launch(self, hidden: bool) -> None:
        binary = self._binary()
        from cloakbrowser.license import build_launch_env, license_error_for_code

        try:
            self.profile.mkdir(parents=True, exist_ok=True)
            command = self._command(binary)
        except (OSError, RuntimeError) as exc:
            raise BrowserUnavailable(f"Không tạo được hồ sơ trình duyệt: {exc}") from exc
        startup = None
        if hidden and sys.platform == "win32":
            # A window that Chromium opens at start takes the keyboard, so _open_hidden_window opens it instead.
            command += ["--no-startup-window", f"--window-position={OFFSCREEN},{OFFSCREEN}", "--disable-backgrounding-occluded-windows"]
            startup = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=subprocess.SW_HIDE)
        else:
            command.append("about:blank")
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                start_new_session=sys.platform != "win32",  # Other servers may still use it after this one exits.
                startupinfo=startup,
                env=build_launch_env(),  # None, meaning ours, unless the user keeps a license key where the browser cannot see it.
            )
        except OSError as exc:
            raise BrowserUnavailable(f"Không mở được CloakBrowser: {exc}") from exc
        deadline = time.monotonic() + LAUNCH_SECONDS
        while time.monotonic() < deadline:
            if active := active_browser(self.profile):
                if hidden and process.poll() is None:  # Otherwise another server started the browser first, and hides it.
                    (self.profile / MARKER).write_text(json.dumps({"id": active[1], "pid": process.pid}), encoding="utf-8")
                    self._keep_hidden()
                return
            code = process.poll()
            if code:  # Code 0 can mean that it handed over to a browser another server is starting.
                raise BrowserUnavailable(f"CloakBrowser tự thoát: {license_error_for_code(code) or f'mã lỗi {code}'}")
            time.sleep(0.3)
        if process.poll() is None:  # Left running, it would stay off-screen where nothing can show or close it.
            process.terminate()
        raise BrowserUnavailable(f"CloakBrowser không phản hồi sau {LAUNCH_SECONDS} giây.")

    def _keep_hidden(self) -> None:
        """Record this use of a browser we hid, and have it closed when idle.

        This must not hide the windows: another server may be showing them for the user to pass a check.
        """
        pid = hidden_pid(self.profile)
        if pid is None:
            return
        os.utime(self.profile / MARKER)
        if not has_windows(pid):  # Just launched, or the user closed the window while it was shown.
            self._open_hidden_window(pid)
        lock = take_lock(self.profile)
        if lock:  # Nobody is watching this browser yet.
            lock.close()
            # Not DETACHED_PROCESS: a virtual environment's python.exe starts a second one, which would open a console.
            subprocess.Popen(
                [sys.executable, "-m", "voz_knowledge_mcp.idle_close", str(self.profile)],
                cwd=Path(__file__).resolve().parent.parent,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

    def _open_hidden_window(self, pid: int) -> None:
        """Open an off-screen window in the background. Without one, the first tab would open a visible window."""
        send_command(self.profile, "Target.createTarget", {"url": "about:blank", "background": True})
        deadline = time.monotonic() + 5
        while not hide_windows(pid) and time.monotonic() < deadline:
            time.sleep(0.02)

    def _hiding_enabled(self) -> bool:
        shown = os.environ.get("VOZ_SHOW_BROWSER", "0").lower() in {"1", "true", "yes", "on"}
        return platform.system() == "Windows" and not shown
