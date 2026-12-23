import os
import platform
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional

import requests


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
    def __init__(self, state_dir: Path, specs: Optional[List[BrowserSpec]] = None):
        self.state_dir = Path(state_dir)
        self.specs = specs or DEFAULT_BROWSER_SPECS
        self._keep_localhost_off_proxy()

    def cdp_urls(self, auto_launch: bool = True) -> List[str]:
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

    def primary_url(self) -> Optional[str]:
        """One endpoint for live search: the first configured one, else the first browser that launches."""
        configured = self.cdp_urls(auto_launch=False)
        if configured:
            return configured[0]
        if self._auto_launch_enabled():
            for spec in self.specs:
                if self._is_installed(spec) and self._launch(spec):
                    return self._endpoint(spec)
        return None

    def setup(self) -> Dict[str, object]:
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

    def _active_url(self, spec: BrowserSpec) -> Optional[str]:
        """Return the endpoint of the browser that owns our dedicated profile, if it is running.

        Chromium records its port and a unique id in the profile. Matching the id guarantees that we
        never attach to an unrelated browser that happens to listen on the same port.
        """
        try:
            port, ws_path = (self._profile_dir(spec) / "DevToolsActivePort").read_text(encoding="utf-8").split()[:2]
            url = f"http://127.0.0.1:{int(port)}"
            info = requests.get(f"{url}/json/version", timeout=2).json()
            return url if info["webSocketDebuggerUrl"].endswith(ws_path) else None
        except (OSError, ValueError, KeyError, requests.RequestException):
            return None

    def _windows_exe(self, spec: BrowserSpec) -> Optional[Path]:
        if not spec.win_exe_path:
            return None
        for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            root = os.environ.get(variable)
            if root and (Path(root) / spec.win_exe_path).exists():
                return Path(root) / spec.win_exe_path
        return None

    def _launch(self, spec: BrowserSpec) -> bool:
        """Make sure the browser with our dedicated profile is running and reachable."""
        if self._active_url(spec):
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
        profile = self._profile_dir(spec)
        profile.mkdir(parents=True, exist_ok=True)
        # Port 0 lets Chromium pick a free port. It overwrites DevToolsActivePort on start; never delete that file,
        # because a running browser does not write it again.
        command += [
            "--remote-debugging-port=0",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "about:blank",
        ]
        try:
            subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags
            )
        except OSError:
            return False
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self._active_url(spec):
                return True
            time.sleep(0.3)
        return False

    def _is_installed(self, spec: BrowserSpec) -> bool:
        if platform.system() == "Darwin":
            return Path(spec.mac_app_path).exists()
        if platform.system() == "Windows":
            return self._windows_exe(spec) is not None
        return False

    def _auto_launch_enabled(self) -> bool:
        return os.environ.get("VOZ_AUTO_LAUNCH_BROWSERS", "1").lower() not in {"0", "false", "no", "off"}

    def _split_env_urls(self, value: Optional[str]) -> List[str]:
        if not value:
            return []
        return [part.strip() for part in value.replace("\n", ",").split(",") if part.strip()]

    def _dedupe(self, values: Iterable[str]) -> List[str]:
        seen = set()
        result = []
        for value in values:
            if value and value not in seen:
                seen.add(value)
                result.append(value)
        return result
