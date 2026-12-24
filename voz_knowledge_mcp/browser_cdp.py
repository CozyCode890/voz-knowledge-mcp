import json
import os
import platform
import subprocess
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .idle_close import MARKER, active_browser, hidden_pid, send_command, take_lock
from .window import OFFSCREEN, has_windows, hide_windows, show_windows


@dataclass(frozen=True)
class BrowserSpec:
    name: str
    env_name: str
    port: int
    mac_app_path: str
    win_exe_path: str = ""

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


DEFAULT_BROWSER_SPECS = [
    BrowserSpec("chrome", "VOZ_CHROME_CDP_URL", 9223, "/Applications/Google Chrome.app", "Google/Chrome/Application/chrome.exe"),
    BrowserSpec("brave", "VOZ_BRAVE_CDP_URL", 9222, "/Applications/Brave Browser.app", "BraveSoftware/Brave-Browser/Application/brave.exe"),
    BrowserSpec("edge", "VOZ_EDGE_CDP_URL", 9224, "/Applications/Microsoft Edge.app", "Microsoft/Edge/Application/msedge.exe"),
    BrowserSpec("chromium", "VOZ_CHROMIUM_CDP_URL", 9225, "/Applications/Chromium.app", "Chromium/Application/chrome.exe"),
    BrowserSpec("arc", "VOZ_ARC_CDP_URL", 9226, "/Applications/Arc.app"),
    BrowserSpec("vivaldi", "VOZ_VIVALDI_CDP_URL", 9227, "/Applications/Vivaldi.app", "Vivaldi/Application/vivaldi.exe"),
    BrowserSpec("opera", "VOZ_OPERA_CDP_URL", 9228, "/Applications/Opera.app"),
    BrowserSpec("coccoc", "VOZ_COCCOC_CDP_URL", 9229, "/Applications/CocCoc.app", "CocCoc/Browser/Application/browser.exe"),
]


class BrowserCdpManager:
    def __init__(self, state_dir: Path, specs: list[BrowserSpec] | None = None) -> None:
        self.state_dir = Path(state_dir)
        self.specs = specs or DEFAULT_BROWSER_SPECS
        self._keep_localhost_off_proxy()

    def cdp_urls(self, auto_launch: bool = True) -> list[str]:
        ordered = []
        ordered.extend(self._split_env_urls(os.environ.get("VOZ_BROWSER_CDP_URLS")))
        for spec in self.specs:
            value = os.environ.get(spec.env_name)
            if value:
                ordered.append(value.strip())
        generic = os.environ.get("VOZ_BROWSER_CDP_URL")
        if generic:
            ordered.append(generic.strip())

        if auto_launch and self._auto_launch_enabled():
            for spec in self.specs:
                if self._is_installed(spec) and self._launch(spec):
                    ordered.append(self._endpoint(spec))
                    time.sleep(float(os.environ.get("VOZ_BROWSER_CDP_LAUNCH_WAIT", "1.0")))
        return self._dedupe(ordered)

    def primary_url(self) -> str | None:
        """One endpoint for live search: the first configured one, else the first browser that launches."""
        configured = self.cdp_urls(auto_launch=False)
        if configured:
            return configured[0]
        if self._auto_launch_enabled():
            for spec in self.specs:
                if self._is_installed(spec) and self._launch(spec, hidden=self._hiding_enabled()):
                    return self._endpoint(spec)
        return None

    def reveal(self, endpoint: str) -> None:
        """Show the hidden browser because the user has something to do in it."""
        profile = self._hidden_profile(endpoint)
        if profile and (pid := hidden_pid(profile)):
            show_windows(pid)

    def conceal(self, endpoint: str) -> None:
        profile = self._hidden_profile(endpoint)
        if profile and (pid := hidden_pid(profile)):
            hide_windows(pid)

    def touch(self, endpoint: str) -> None:
        """Note that the hidden browser is in use, so that it is not closed as idle."""
        profile = self._hidden_profile(endpoint)
        if profile:
            os.utime(profile / MARKER)

    def setup(self) -> dict[str, object]:
        launched = []
        skipped = []
        for spec in self.specs:
            if not self._is_installed(spec):
                skipped.append({"browser": spec.name, "reason": "not installed"})
                continue
            ok = self._launch(spec)
            if ok:
                url = self._endpoint(spec)
                launched.append({"browser": spec.name, "url": url, "port": int(url.rsplit(":", 1)[1])})
            else:
                skipped.append({"browser": spec.name, "reason": "launch failed"})
        return {"urls": [item["url"] for item in launched], "launched": launched, "skipped": skipped}

    def _keep_localhost_off_proxy(self) -> None:
        # Only when a proxy variable exists: NO_PROXY alone makes Python ignore the Windows system proxy.
        names = {name.lower() for name, value in os.environ.items() if value}
        if names & {"http_proxy", "https_proxy", "all_proxy"}:
            current = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
            if "127.0.0.1" not in current:
                os.environ["NO_PROXY"] = os.environ["no_proxy"] = ",".join(filter(None, [current, "127.0.0.1"]))

    def _endpoint(self, spec: BrowserSpec) -> str:
        return self._active_url(spec) or spec.url

    def _profile_dir(self, spec: BrowserSpec) -> Path:
        # Chromium needs an absolute path, otherwise it resolves against its own directory.
        return (self.state_dir / "browser-profiles" / spec.name).resolve()

    def _active_url(self, spec: BrowserSpec) -> str | None:
        """Return the endpoint of the browser that owns our dedicated profile, if it is running."""
        active = active_browser(self._profile_dir(spec))
        return active[0] if active else None

    def _hidden_profile(self, endpoint: str) -> Path | None:
        """The profile of the browser we hid at this endpoint. Browsers the user set up themself have none."""
        for spec in self.specs:
            profile = self._profile_dir(spec)
            if (profile / MARKER).exists() and self._active_url(spec) == endpoint:
                return profile
        return None

    def _keep_hidden(self, profile: Path) -> None:
        """Record this use of a browser we hid, and have it closed when idle.

        This must not hide the windows: another server may be showing them for the user to pass a check.
        """
        pid = hidden_pid(profile)
        if pid is None:
            return
        os.utime(profile / MARKER)
        if not has_windows(pid):  # Just launched, or the user closed the window while it was shown.
            self._open_hidden_window(profile, pid)
        lock = take_lock(profile)
        if lock:  # Nobody is watching this browser yet.
            lock.close()
            # Not DETACHED_PROCESS: a virtual environment's python.exe starts a second one, which would open a console.
            subprocess.Popen(
                [sys.executable, "-m", "voz_knowledge_mcp.idle_close", str(profile)],
                cwd=Path(__file__).resolve().parent.parent,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

    def _hand_to_user(self, profile: Path) -> None:
        """Show a browser we hid and stop managing it: from now on the user closes it."""
        pid = hidden_pid(profile)
        (profile / MARKER).unlink(missing_ok=True)
        if pid is not None:
            show_windows(pid)

    def _windows_exe(self, spec: BrowserSpec) -> Path | None:
        if not spec.win_exe_path:
            return None
        for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            root = os.environ.get(variable)
            if root and (Path(root) / spec.win_exe_path).exists():
                return Path(root) / spec.win_exe_path
        return None

    def _launch(self, spec: BrowserSpec, hidden: bool = False) -> bool:
        """Make sure the browser with our dedicated profile is running and reachable.

        A browser that is already running with a visible window was opened for the user, so `hidden` leaves it alone.
        """
        profile = self._profile_dir(spec)
        if self._active_url(spec):
            if hidden:
                self._keep_hidden(profile)
            else:
                self._hand_to_user(profile)
            return True
        system = platform.system()
        flags = 0
        if system == "Darwin" and Path(spec.mac_app_path).exists():
            command = ["open", "-na", spec.mac_app_path, "--args"]
        elif system == "Windows" and self._windows_exe(spec):
            command = [str(self._windows_exe(spec))]
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            return False
        profile.mkdir(parents=True, exist_ok=True)
        # Port 0 lets Chromium pick a free port. It overwrites DevToolsActivePort on start; never delete that file,
        # because a running browser does not write it again.
        command += [
            "--remote-debugging-port=0",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        startup = None
        if hidden and sys.platform == "win32":
            # A window that Chromium opens at start takes the keyboard, so _open_hidden_window opens it instead.
            command += ["--no-startup-window", f"--window-position={OFFSCREEN},{OFFSCREEN}", "--disable-backgrounding-occluded-windows"]
            startup = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=subprocess.SW_HIDE)
        else:
            command.append("about:blank")
        try:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags, startupinfo=startup
            )
        except OSError:
            return False
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self._active_url(spec):
                if hidden:
                    self._start_hiding(profile, process)
                return True
            time.sleep(0.3)
        if process.poll() is None:  # Left running, a hidden browser would stay where nothing can show or close it.
            process.terminate()
        return False

    def _start_hiding(self, profile: Path, process: "subprocess.Popen[bytes]") -> None:
        active = active_browser(profile)
        if not active or process.poll() is not None:  # Another server started the browser first, and hides it.
            return
        (profile / MARKER).write_text(json.dumps({"id": active[1], "pid": process.pid}), encoding="utf-8")
        self._keep_hidden(profile)

    def _open_hidden_window(self, profile: Path, pid: int) -> None:
        """Open an off-screen window in the background. Without one, the first tab would open a visible window."""
        try:
            send_command(profile, "Target.createTarget", {"url": "about:blank", "background": True})
        except ImportError:  # Playwright is missing, which the caller reports.
            return
        deadline = time.monotonic() + 5
        while not hide_windows(pid) and time.monotonic() < deadline:
            time.sleep(0.02)

    def _is_installed(self, spec: BrowserSpec) -> bool:
        if platform.system() == "Darwin":
            return Path(spec.mac_app_path).exists()
        if platform.system() == "Windows":
            return self._windows_exe(spec) is not None
        return False

    def _auto_launch_enabled(self) -> bool:
        return os.environ.get("VOZ_AUTO_LAUNCH_BROWSERS", "1").lower() not in {"0", "false", "no", "off"}

    def _hiding_enabled(self) -> bool:
        shown = os.environ.get("VOZ_SHOW_BROWSER", "0").lower() in {"1", "true", "yes", "on"}
        return platform.system() == "Windows" and not shown

    def _split_env_urls(self, value: str | None) -> list[str]:
        if not value:
            return []
        return [part.strip() for part in value.replace("\n", ",").split(",") if part.strip()]

    def _dedupe(self, values: Iterable[str]) -> list[str]:
        seen = set()
        result = []
        for value in values:
            if value and value not in seen:
                seen.add(value)
                result.append(value)
        return result
