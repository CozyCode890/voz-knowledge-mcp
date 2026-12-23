"""Close the hidden browser once nothing has used it for a while.

Runs as its own process, `python -m voz_knowledge_mcp.idle_close <profile folder>`, because several MCP servers and
one-off commands share the browser and any of them may exit first.
"""

import contextlib
import json
import os
import sys
import time
from pathlib import Path
from typing import IO

import requests

IDLE_SECONDS = 600
CHECK_SECONDS = 20
MARKER = "voz-hidden.json"  # Which running browser we hid. Its modification time is the last use.
LOCK = "voz-idle.lock"


def active_browser(profile: Path) -> tuple[str, str] | None:
    """Return the endpoint and unique id of the browser that owns this profile, if it is running.

    Chromium records its port and a unique id in the profile. Matching the id guarantees that we
    never attach to an unrelated browser that happens to listen on the same port.
    """
    try:
        port, ws_path = (profile / "DevToolsActivePort").read_text(encoding="utf-8").split()[:2]
        url = f"http://127.0.0.1:{int(port)}"
        info = requests.get(f"{url}/json/version", timeout=2).json()
        return (url, ws_path) if info["webSocketDebuggerUrl"].endswith(ws_path) else None
    except (OSError, ValueError, KeyError, requests.RequestException):
        return None


def hidden_pid(profile: Path) -> int | None:
    """The process id of the running browser if we hid it, or None if the window is the user's to manage."""
    try:
        marker = json.loads((profile / MARKER).read_text(encoding="utf-8"))
        browser_id, pid = str(marker["id"]), int(marker["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    active = active_browser(profile)
    return pid if active and active[1] == browser_id else None


def take_lock(profile: Path) -> IO[bytes] | None:
    """Become the profile's only watcher. The lock lasts until the file is closed or the process ends."""
    if sys.platform != "win32":
        return None
    import msvcrt

    handle = (profile / LOCK).open("ab")
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        return handle
    except OSError:
        handle.close()
        return None


def idle_seconds(profile: Path) -> float:
    return time.time() - (profile / MARKER).stat().st_mtime


def send_command(profile: Path, method: str, params: dict[str, object] | None = None) -> None:
    """Send one DevTools command to the profile's browser. Must not run inside an open sync_playwright block."""
    from playwright.sync_api import Error, sync_playwright

    active = active_browser(profile)
    if not active:
        return
    with sync_playwright() as playwright, contextlib.suppress(Error):  # Closing the browser drops the connection.
        playwright.chromium.connect_over_cdp(active[0], timeout=10_000).new_browser_cdp_session().send(method, params)


def close_browser(profile: Path) -> None:
    send_command(profile, "Browser.close")


def watch(profile: Path, idle_limit: float = IDLE_SECONDS, pause: float = CHECK_SECONDS) -> None:
    misses = 0
    while misses < 3:  # One slow answer does not mean the browser is gone.
        time.sleep(pause)
        if hidden_pid(profile) is None:
            misses += 1
            continue
        misses = 0
        try:
            if idle_seconds(profile) >= idle_limit:
                close_browser(profile)
        except FileNotFoundError:  # The window was just handed to the user.
            continue


def main() -> None:
    profile = Path(sys.argv[1])
    lock = take_lock(profile)
    if lock:
        with lock:
            watch(profile, float(os.environ.get("VOZ_BROWSER_IDLE_SECONDS", IDLE_SECONDS)))


if __name__ == "__main__":
    main()
