from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Callable


class SystemTray:
    """Native Windows system tray icon + global hotkeys via Win32 ctypes."""

    def __init__(
        self,
        icon_path: Path | None,
        tooltip: str,
        on_show: Callable[[], None],
        on_mini: Callable[[], None],
        on_next: Callable[[], None],
        on_previous: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_new_quote: Callable[[], None],
        on_quit: Callable[[], None],
        is_paused: Callable[[], bool],
    ):
        self.icon_path = icon_path
        self.tooltip = tooltip[:120]
        self.on_show = on_show
        self.on_mini = on_mini
        self.on_next = on_next
        self.on_previous = on_previous
        self.on_toggle_pause = on_toggle_pause
        self.on_new_quote = on_new_quote
        self.on_quit = on_quit
        self.is_paused = is_paused
        self._hwnd = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._nid = None

    def start(self) -> None:
        if os.name != "nt":
            return
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="tray", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.5)

    def stop(self) -> None:
        if os.name != "nt" or not self._hwnd:
            return
        try:
            import ctypes
            WM_CLOSE = 0x0010
            ctypes.windll.user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        except Exception:
            pass

    def _run(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32

        WM_DESTROY = 0x0002
        WM_CLOSE = 0x0010
        WM_HOTKEY = 0x0312
        WM_LBUTTONUP = 0x0202
        WM_LBUTTONDBLCLK = 0x0203
        WM_RBUTTONUP = 0x0205
        WM_USER = 0x0400
        WM_TRAYICON = WM_USER + 20

        NIF_MESSAGE = 0x01
        NIF_ICON = 0x02
        NIF_TIP = 0x04
        NIM_ADD = 0x00
        NIM_DELETE = 0x02

        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        LR_DEFAULTSIZE = 0x0040
        IDI_APPLICATION = 32512

        MF_STRING = 0x0000
        MF_SEPARATOR = 0x0800
        TPM_RIGHTBUTTON = 0x0002
        TPM_RETURNCMD = 0x0100

        MOD_ALT = 0x0001
        MOD_CONTROL = 0x0002
        MOD_NOREPEAT = 0x4000
        VK_LEFT = 0x25
        VK_RIGHT = 0x27
        VK_SPACE = 0x20
        VK_Q = 0x51

        HK_NEXT = 1
        HK_PREV = 2
        HK_PAUSE = 3
        HK_QUOTE = 4

        ID_SHOW = 1001
        ID_MINI = 1002
        ID_NEXT = 1003
        ID_PREV = 1004
        ID_PAUSE = 1005
        ID_QUOTE = 1006
        ID_QUIT = 1007

        WNDPROCTYPE = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROCTYPE),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256),
                ("uVersion", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD),
            ]

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t

        hinst = kernel32.GetModuleHandleW(None)
        hicon = None
        if self.icon_path and self.icon_path.is_file():
            hicon = user32.LoadImageW(None, str(self.icon_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
        if not hicon:
            hicon = user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION, wintypes.LPCWSTR))

        def show_menu(hwnd):
            menu = user32.CreatePopupMenu()
            user32.AppendMenuW(menu, MF_STRING, ID_SHOW, "Open PrismWall Studio")
            user32.AppendMenuW(menu, MF_STRING, ID_MINI, "Toggle Floating Mini-Bar")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, ID_NEXT, "Next Wallpaper\tCtrl+Alt+Right")
            user32.AppendMenuW(menu, MF_STRING, ID_PREV, "Previous Wallpaper\tCtrl+Alt+Left")
            pause_label = "Resume Rotation\tCtrl+Alt+Space" if self.is_paused() else "Pause Rotation\tCtrl+Alt+Space"
            user32.AppendMenuW(menu, MF_STRING, ID_PAUSE, pause_label)
            user32.AppendMenuW(menu, MF_STRING, ID_QUOTE, "New Quote Now\tCtrl+Alt+Q")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, ID_QUIT, "Quit PrismWall")
            pt = POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, pt.x, pt.y, 0, hwnd, None)
            user32.DestroyMenu(menu)
            if cmd == ID_SHOW:
                self.on_show()
            elif cmd == ID_MINI:
                self.on_mini()
            elif cmd == ID_NEXT:
                self.on_next()
            elif cmd == ID_PREV:
                self.on_previous()
            elif cmd == ID_PAUSE:
                self.on_toggle_pause()
            elif cmd == ID_QUOTE:
                self.on_new_quote()
            elif cmd == ID_QUIT:
                self.on_quit()

        def wnd_proc(hwnd, msg, wparam, lparam):
            if msg == WM_TRAYICON:
                if lparam in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self.on_show()
                elif lparam == WM_RBUTTONUP:
                    show_menu(hwnd)
                return 0
            if msg == WM_HOTKEY:
                if wparam == HK_NEXT:
                    self.on_next()
                elif wparam == HK_PREV:
                    self.on_previous()
                elif wparam == HK_PAUSE:
                    self.on_toggle_pause()
                elif wparam == HK_QUOTE:
                    self.on_new_quote()
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                for hk in (HK_NEXT, HK_PREV, HK_PAUSE, HK_QUOTE):
                    user32.UnregisterHotKey(hwnd, hk)
                if self._nid is not None:
                    shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
                    self._nid = None
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        wndproc_cb = WNDPROCTYPE(wnd_proc)
        cls_name = f"PrismWallTrayWnd_{id(self)}"
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = wndproc_cb
        wc.hInstance = hinst
        wc.hIcon = hicon
        wc.lpszClassName = cls_name
        user32.RegisterClassExW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(0, cls_name, "PrismWallTray", 0, 0, 0, 0, 0, None, None, hinst, None)
        self._hwnd = hwnd
        if hwnd:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAYICON
            nid.hIcon = hicon
            nid.szTip = self.tooltip
            self._nid = nid
            shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
            mods = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT
            user32.RegisterHotKey(hwnd, HK_NEXT, mods, VK_RIGHT)
            user32.RegisterHotKey(hwnd, HK_PREV, mods, VK_LEFT)
            user32.RegisterHotKey(hwnd, HK_PAUSE, mods, VK_SPACE)
            user32.RegisterHotKey(hwnd, HK_QUOTE, mods, VK_Q)
        self._ready.set()

        msg = wintypes.MSG()
        while hwnd and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self._hwnd = None
