"""Hide and show a browser's windows on Windows. Does nothing on other systems.

A hidden window stays "visible" to Chromium but sits far outside every screen, without a taskbar button. Really hiding it
(SW_HIDE) does not last: Chromium shows the window again whenever a tab opens.
"""

import sys

OFFSCREEN = -32000

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    GWL_EXSTYLE = -20
    GW_OWNER = 4
    WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, WS_EX_NOACTIVATE = 0x80, 0x40000, 0x08000000
    HIDDEN_STYLE = WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE  # No taskbar button, no Alt+Tab, never takes the keyboard.
    SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x1, 0x2, 0x4, 0x10
    SW_HIDE, SW_SHOWNOACTIVATE, SW_SHOWNA = 0, 4, 8
    HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
    SPI_GETWORKAREA = 0x30

    _user32 = ctypes.WinDLL("user32")
    _EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = [_EnumProc, wintypes.LPARAM]
    _user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetWindow.restype = wintypes.HWND
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
    _user32.IsIconic.argtypes = _user32.IsZoomed.argtypes = [wintypes.HWND]
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
    _user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]

    def _browser_windows(pid: int) -> list[int]:
        """The browser's own windows, leaving out the menus and bubbles that belong to them."""
        found: list[int] = []

        def visit(handle: int, _extra: int) -> bool:
            owner_pid = wintypes.DWORD()
            _user32.GetWindowThreadProcessId(handle, ctypes.byref(owner_pid))
            if owner_pid.value == pid and not _user32.GetWindow(handle, GW_OWNER) and _user32.GetWindowTextLengthW(handle):
                name = ctypes.create_unicode_buffer(64)
                _user32.GetClassNameW(handle, name, 64)
                if name.value == "Chrome_WidgetWin_1":
                    found.append(handle)
            return True

        _user32.EnumWindows(_EnumProc(visit), 0)
        return found

    def has_windows(pid: int) -> bool:
        return bool(_browser_windows(pid))

    def hide_windows(pid: int) -> int:
        """Move the windows off every screen and off the taskbar. Returns how many windows the browser has."""
        handles = _browser_windows(pid)
        for handle in handles:
            style = _user32.GetWindowLongW(handle, GWL_EXSTYLE)
            arranged = _user32.IsIconic(handle) or _user32.IsZoomed(handle)
            if style & HIDDEN_STYLE == HIDDEN_STYLE and not arranged:
                continue
            _user32.ShowWindow(handle, SW_HIDE)  # The taskbar only notices a style change across hide and show.
            _user32.SetWindowLongW(handle, GWL_EXSTYLE, (style & ~WS_EX_APPWINDOW) | HIDDEN_STYLE)
            if arranged:  # Otherwise the next tab restores a minimized window to its old place on the screen.
                _user32.ShowWindow(handle, SW_SHOWNOACTIVATE)
            _user32.SetWindowPos(handle, None, OFFSCREEN, OFFSCREEN, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
            _user32.ShowWindow(handle, SW_SHOWNA)
        return len(handles)

    def show_windows(pid: int) -> int:
        """Bring the windows back on top of the others, without taking the keyboard from what the user is typing in."""
        area = wintypes.RECT()
        _user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(area), 0)
        handles = _browser_windows(pid)
        for handle in handles:
            style = _user32.GetWindowLongW(handle, GWL_EXSTYLE)
            _user32.ShowWindow(handle, SW_HIDE)
            _user32.SetWindowLongW(handle, GWL_EXSTYLE, style & ~HIDDEN_STYLE)
            _user32.SetWindowPos(handle, None, area.left + 40, area.top + 40, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
            _user32.ShowWindow(handle, SW_SHOWNOACTIVATE)
            for level in (HWND_TOPMOST, HWND_NOTOPMOST):
                _user32.SetWindowPos(handle, level, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
        return len(handles)

else:

    def has_windows(pid: int) -> bool:
        return False

    def hide_windows(pid: int) -> int:
        return 0

    def show_windows(pid: int) -> int:
        return 0
