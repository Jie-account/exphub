"""零外部依赖的 Windows 原生系统托盘实现（基于 ctypes + Shell_NotifyIconW）。"""

from __future__ import annotations

import ctypes
import sys
import threading
from pathlib import Path
from typing import Callable

if sys.platform == "win32":
    from ctypes import wintypes
else:  # pragma: no cover - 非 Windows 平台避免导入 Win32 专属 wintypes
    wintypes = None  # type: ignore[assignment]

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
WM_CONTEXTMENU = 0x007B
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_APP = 0x8000
WM_TRAYICON = WM_APP + 20

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040
IDI_APPLICATION = 32512

MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800

TPM_LEFTALIGN = 0x0000
TPM_RIGHTBUTTON = 0x0002
TPM_BOTTOMALIGN = 0x0020
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

MENU_ID_SHOW = 1001
MENU_ID_QUIT = 1002


if sys.platform == "win32":

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _NotifyIconTimeoutOrVersion(ctypes.Union):
        _fields_ = [
            ("uTimeout", wintypes.UINT),
            ("uVersion", wintypes.UINT),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        """Win32 NOTIFYICONDATAW（Vista+ 完整结构，x64 固定 976 字节）。"""

        _anonymous_ = ("u",)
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
            ("u", _NotifyIconTimeoutOrVersion),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", GUID),
            ("hBalloonIcon", wintypes.HICON),
        ]

else:  # pragma: no cover - 非 Windows 平台占位定义，保障跨平台模块导入与单元测试通过
    GUID = None  # type: ignore[assignment]
    _NotifyIconTimeoutOrVersion = None  # type: ignore[assignment]
    NOTIFYICONDATAW = None  # type: ignore[assignment]


class SystemTrayIcon:
    """独立线程运行的 Windows 系统托盘图标，支持左键唤起与右键菜单退出。"""

    def __init__(
        self,
        *,
        on_show: Callable[[], None],
        on_quit: Callable[[], None],
        icon_path: Path | None = None,
        tooltip: str = "ExpHub · 本地经验与 Agent 指令工作台",
        enabled: bool = True,
    ) -> None:
        self._on_show = on_show
        self._on_quit = on_quit
        self._icon_path = icon_path
        self._tooltip = tooltip[:127]
        self._enabled = enabled and (sys.platform == "win32")
        self._thread: threading.Thread | None = None
        self._hwnd: int | None = None
        self._ready_event = threading.Event()
        self._stop_event = threading.Event()
        self._active = False
        self.last_error: str | None = None

    @property
    def is_active(self) -> bool:
        """托盘图标是否已成功注册并处于运行中。"""
        return self._active and not self._stop_event.is_set()

    @property
    def hwnd(self) -> int | None:
        return self._hwnd

    def start(self, *, wait_ready_timeout: float = 2.0) -> bool:
        """启动托盘消息循环线程并等待注册完成，返回托盘是否成功激活。"""
        if not self._enabled:
            self._ready_event.set()
            return False
        if self._thread is not None:
            return self.is_active
        self._thread = threading.Thread(target=self._run_win32, name="exphub-tray", daemon=True)
        self._thread.start()
        if wait_ready_timeout > 0:
            self._ready_event.wait(timeout=wait_ready_timeout)
        return self.is_active

    def stop(self) -> None:
        """关闭托盘消息窗口并移除任务栏托盘图标。"""
        self._stop_event.set()
        self._active = False
        hwnd = self._hwnd
        if hwnd and sys.platform == "win32":
            try:
                ctypes.windll.user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            if threading.current_thread() is not self._thread:
                self._thread.join(timeout=2.0)

    @staticmethod
    def _invoke_async(callback: Callable[[], None], name: str) -> None:
        """异步触发业务回调，避免阻塞 Win32 托盘消息泵或引发死锁。"""

        def _runner() -> None:
            try:
                callback()
            except Exception:
                pass

        threading.Thread(target=_runner, name=name, daemon=True).start()

    def _run_win32(self) -> None:  # pragma: no cover - Win32 GUI message loop
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

            LRESULT = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(
                LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
            )

            class WNDCLASSW(ctypes.Structure):
                _fields_ = [
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HICON),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                ]

            kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

            user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
            user32.RegisterWindowMessageW.restype = wintypes.UINT
            user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
            user32.RegisterClassW.restype = wintypes.ATOM
            user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
            user32.UnregisterClassW.restype = wintypes.BOOL
            user32.CreateWindowExW.argtypes = [
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
            ]
            user32.CreateWindowExW.restype = wintypes.HWND
            user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.DefWindowProcW.restype = LRESULT
            user32.DestroyWindow.argtypes = [wintypes.HWND]
            user32.DestroyWindow.restype = wintypes.BOOL
            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.PostMessageW.restype = wintypes.BOOL
            user32.PostQuitMessage.argtypes = [ctypes.c_int]
            user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
            user32.GetMessageW.restype = wintypes.BOOL
            user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.DispatchMessageW.restype = LRESULT
            user32.LoadImageW.argtypes = [
                wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT
            ]
            user32.LoadImageW.restype = wintypes.HANDLE
            user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
            user32.LoadIconW.restype = wintypes.HICON
            user32.DestroyIcon.argtypes = [wintypes.HICON]
            user32.DestroyIcon.restype = wintypes.BOOL
            user32.CreatePopupMenu.argtypes = []
            user32.CreatePopupMenu.restype = wintypes.HMENU
            user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
            user32.AppendMenuW.restype = wintypes.BOOL
            user32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
            user32.SetMenuDefaultItem.restype = wintypes.BOOL
            user32.DestroyMenu.argtypes = [wintypes.HMENU]
            user32.DestroyMenu.restype = wintypes.BOOL
            user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
            user32.GetCursorPos.restype = wintypes.BOOL
            user32.SetForegroundWindow.argtypes = [wintypes.HWND]
            user32.SetForegroundWindow.restype = wintypes.BOOL
            user32.TrackPopupMenu.argtypes = [
                wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
            ]
            user32.TrackPopupMenu.restype = wintypes.UINT

            shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
            shell32.Shell_NotifyIconW.restype = wintypes.BOOL

            # 优先加载 ExpHub .ico 图标，失败时回退系统默认应用图标
            hicon = None
            owns_icon = False
            if self._icon_path and self._icon_path.exists():
                loaded = user32.LoadImageW(
                    None,
                    str(self._icon_path),
                    IMAGE_ICON,
                    0,
                    0,
                    LR_LOADFROMFILE | LR_DEFAULTSIZE,
                )
                if loaded:
                    hicon = loaded
                    owns_icon = True
            if not hicon:
                hicon = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))

            wm_taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
            icon_id = 1
            nid_holder: dict[str, NOTIFYICONDATAW] = {}

            def _build_nid(hwnd_val: int) -> NOTIFYICONDATAW:
                nid = NOTIFYICONDATAW()
                nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
                nid.hWnd = hwnd_val
                nid.uID = icon_id
                nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
                nid.uCallbackMessage = WM_TRAYICON
                nid.hIcon = hicon
                nid.szTip = self._tooltip
                return nid

            def _show_context_menu(hwnd_val: int) -> None:
                hmenu = user32.CreatePopupMenu()
                if not hmenu:
                    return
                try:
                    user32.AppendMenuW(hmenu, MF_STRING, MENU_ID_SHOW, "显示 ExpHub")
                    user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                    user32.AppendMenuW(hmenu, MF_STRING, MENU_ID_QUIT, "退出 ExpHub")
                    user32.SetMenuDefaultItem(hmenu, MENU_ID_SHOW, 0)

                    pt = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    # Win32 标准做法：先置前景再 TrackPopupMenu，随后发 WM_NULL 确保点击外部立即收起菜单
                    user32.SetForegroundWindow(hwnd_val)
                    cmd = int(
                        user32.TrackPopupMenu(
                            hmenu,
                            TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                            pt.x,
                            pt.y,
                            0,
                            hwnd_val,
                            None,
                        )
                    )
                    user32.PostMessageW(hwnd_val, WM_NULL, 0, 0)
                finally:
                    user32.DestroyMenu(hmenu)

                if cmd == MENU_ID_SHOW:
                    self._invoke_async(self._on_show, "exphub-tray-show")
                elif cmd == MENU_ID_QUIT:
                    self._invoke_async(self._on_quit, "exphub-tray-quit")

            def _wnd_proc(hwnd_val: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == WM_TRAYICON:
                    mouse_event = lparam & 0xFFFF
                    if mouse_event == WM_LBUTTONUP:
                        self._invoke_async(self._on_show, "exphub-tray-show")
                        return 0
                    if mouse_event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                        _show_context_menu(hwnd_val)
                        return 0
                    return 0
                if wm_taskbar_created and msg == wm_taskbar_created:
                    # Explorer 重启后自动重新注册托盘图标
                    nid = _build_nid(hwnd_val)
                    nid_holder["nid"] = nid
                    shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
                    return 0
                if msg == WM_QUERYENDSESSION:
                    return 1
                if msg == WM_ENDSESSION:
                    if wparam:
                        self._invoke_async(self._on_quit, "exphub-tray-endsession")
                    return 0
                if msg == WM_CLOSE:
                    nid = nid_holder.get("nid")
                    if nid is not None:
                        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                        nid_holder.clear()
                    user32.DestroyWindow(hwnd_val)
                    return 0
                if msg == WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
                return int(user32.DefWindowProcW(hwnd_val, msg, wparam, lparam))

            wnd_proc_cb = WNDPROC(_wnd_proc)
            hinst = kernel32.GetModuleHandleW(None)
            class_name = f"ExpHubTrayClass_{id(self)}"

            wc = WNDCLASSW()
            wc.lpfnWndProc = wnd_proc_cb
            wc.hInstance = hinst
            wc.lpszClassName = class_name
            user32.RegisterClassW(ctypes.byref(wc))

            hwnd = user32.CreateWindowExW(
                0,
                class_name,
                "ExpHubTrayWindow",
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                hinst,
                None,
            )
            if not hwnd:
                self.last_error = "CreateWindowExW returned NULL"
                self._ready_event.set()
                return

            self._hwnd = int(hwnd)
            nid = _build_nid(int(hwnd))
            nid_holder["nid"] = nid
            added = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
            if not added:
                err_code = ctypes.get_last_error()
                self.last_error = f"Shell_NotifyIconW(NIM_ADD) failed (err={err_code})"
                user32.DestroyWindow(hwnd)
                user32.UnregisterClassW(class_name, hinst)
                if owns_icon and hicon:
                    user32.DestroyIcon(hicon)
                self._hwnd = None
                self._ready_event.set()
                return

            self._active = True
            self._ready_event.set()

            if self._stop_event.is_set():
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)

            msg_struct = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg_struct), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg_struct))
                user32.DispatchMessageW(ctypes.byref(msg_struct))

            nid_left = nid_holder.get("nid")
            if nid_left is not None:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid_left))
            if owns_icon and hicon:
                user32.DestroyIcon(hicon)
            user32.UnregisterClassW(class_name, hinst)
            self._active = False
            self._hwnd = None
        except Exception as exc:
            self.last_error = str(exc)
            self._active = False
            self._ready_event.set()
