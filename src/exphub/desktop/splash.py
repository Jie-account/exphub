"""Zero-dependency native Win32 borderless splash card via ctypes (3 ms import, zero Tcl/Tk)."""

from __future__ import annotations

import ctypes
import sys
import threading

if sys.platform == "win32":
    from ctypes import wintypes
else:  # pragma: no cover - 非 Windows 平台避免导入 Win32 专属 wintypes
    wintypes = None  # type: ignore[assignment]

WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_CLOSE = 0x0010
WM_ERASEBKGND = 0x0014

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080

SW_SHOWNOACTIVATE = 4
DT_CENTER = 0x00000001
DT_VCENTER = 0x00000004
DT_SINGLELINE = 0x00000020
TRANSPARENT = 1
FW_BOLD = 700
FW_NORMAL = 400
DEFAULT_CHARSET = 1
OUT_DEFAULT_PRECIS = 0
CLIP_DEFAULT_PRECIS = 0
CLEARTYPE_QUALITY = 5
DEFAULT_PITCH = 0
SM_CXSCREEN = 0
SM_CYSCREEN = 1

# RGB -> Win32 COLORREF (0x00BBGGRR)
_COLOR_BG = 0x002A170F      # #0f172a
_COLOR_BORDER = 0x00F8BD38  # #38bdf8
_COLOR_TITLE = 0x00F8BD38   # #38bdf8
_COLOR_TEXT = 0x00E1D5CB    # #cbd5e1
_COLOR_ACCENT = 0x0099D334  # #34d399


class SplashScreen:
    """Thread-isolated native Win32 borderless splash window with zero external deps."""

    def __init__(
        self,
        *,
        title: str = "ExpHub",
        subtitle: str = "正在启动 ExpHub 本地引擎...",
        enabled: bool = True,
    ) -> None:
        self._title = title
        self._subtitle = subtitle
        self._enabled = enabled and (sys.platform == "win32")
        self._close_event = threading.Event()
        self._hwnd: int | None = None
        self._thread: threading.Thread | None = None
        self._ready_event = threading.Event()
        self.last_error: str | None = None

    @property
    def hwnd(self) -> int | None:
        return self._hwnd

    def start(self) -> None:
        if not self._enabled or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run_win32, name="exphub-splash", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._close_event.set()
        hwnd = self._hwnd
        if hwnd and sys.platform == "win32":
            try:
                ctypes.windll.user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _run_win32(self) -> None:  # pragma: no cover - Win32 GUI message loop
        try:
            user32 = ctypes.windll.user32
            gdi32 = ctypes.windll.gdi32
            kernel32 = ctypes.windll.kernel32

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

            class PAINTSTRUCT(ctypes.Structure):
                _fields_ = [
                    ("hdc", wintypes.HDC),
                    ("fErase", wintypes.BOOL),
                    ("rcPaint", wintypes.RECT),
                    ("fRestore", wintypes.BOOL),
                    ("fIncUpdate", wintypes.BOOL),
                    ("rgbReserved", ctypes.c_byte * 32),
                ]

            user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.DefWindowProcW.restype = LRESULT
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
            user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.UpdateWindow.argtypes = [wintypes.HWND]
            user32.DestroyWindow.argtypes = [wintypes.HWND]
            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
            user32.BeginPaint.restype = wintypes.HDC
            user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
            user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
            user32.FrameRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
            user32.DrawTextW.argtypes = [
                wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT), wintypes.UINT
            ]
            gdi32.CreateSolidBrush.argtypes = [wintypes.DWORD]
            gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
            gdi32.CreateFontW.argtypes = [
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                wintypes.LPCWSTR,
            ]
            gdi32.CreateFontW.restype = wintypes.HFONT
            gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
            gdi32.SelectObject.restype = wintypes.HGDIOBJ
            gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
            gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
            gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.DWORD]
            kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

            width, height = 360, 132
            bg_brush = gdi32.CreateSolidBrush(_COLOR_BG)
            border_brush = gdi32.CreateSolidBrush(_COLOR_BORDER)
            accent_brush = gdi32.CreateSolidBrush(_COLOR_ACCENT)
            title_font = gdi32.CreateFontW(
                -28, 0, 0, 0, FW_BOLD, 0, 0, 0, DEFAULT_CHARSET,
                OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY, DEFAULT_PITCH,
                "Segoe UI",
            )
            sub_font = gdi32.CreateFontW(
                -15, 0, 0, 0, FW_NORMAL, 0, 0, 0, DEFAULT_CHARSET,
                OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY, DEFAULT_PITCH,
                "Microsoft YaHei UI",
            )

            title_text = self._title
            sub_text = self._subtitle

            def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == WM_ERASEBKGND:
                    return 1
                if msg == WM_PAINT:
                    ps = PAINTSTRUCT()
                    hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                    full_rc = wintypes.RECT(0, 0, width, height)
                    user32.FillRect(hdc, ctypes.byref(full_rc), bg_brush)
                    user32.FrameRect(hdc, ctypes.byref(full_rc), border_brush)

                    # Top accent bar (3 px)
                    bar_rc = wintypes.RECT(1, 1, width - 1, 4)
                    user32.FillRect(hdc, ctypes.byref(bar_rc), accent_brush)

                    gdi32.SetBkMode(hdc, TRANSPARENT)

                    old_font = gdi32.SelectObject(hdc, title_font)
                    gdi32.SetTextColor(hdc, _COLOR_TITLE)
                    title_rc = wintypes.RECT(16, 22, width - 16, 62)
                    user32.DrawTextW(hdc, title_text, -1, ctypes.byref(title_rc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)

                    gdi32.SelectObject(hdc, sub_font)
                    gdi32.SetTextColor(hdc, _COLOR_TEXT)
                    sub_rc = wintypes.RECT(16, 68, width - 16, 108)
                    user32.DrawTextW(hdc, sub_text, -1, ctypes.byref(sub_rc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)

                    gdi32.SelectObject(hdc, old_font)
                    user32.EndPaint(hwnd, ctypes.byref(ps))
                    return 0
                if msg == WM_CLOSE:
                    user32.DestroyWindow(hwnd)
                    return 0
                if msg == WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
                return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

            wnd_proc_cb = WNDPROC(_wnd_proc)
            hinst = kernel32.GetModuleHandleW(None)
            class_name = f"ExpHubSplashClass_{id(self)}"

            wc = WNDCLASSW()
            wc.lpfnWndProc = wnd_proc_cb
            wc.hInstance = hinst
            wc.hbrBackground = bg_brush
            wc.lpszClassName = class_name
            user32.RegisterClassW(ctypes.byref(wc))

            screen_w = user32.GetSystemMetrics(SM_CXSCREEN)
            screen_h = user32.GetSystemMetrics(SM_CYSCREEN)
            pos_x = max(0, (screen_w - width) // 2)
            pos_y = max(0, (screen_h - height) // 2)

            hwnd = user32.CreateWindowExW(
                WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
                class_name,
                title_text,
                WS_POPUP | WS_VISIBLE,
                pos_x,
                pos_y,
                width,
                height,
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
            self._ready_event.set()
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            user32.UpdateWindow(hwnd)

            if self._close_event.is_set():
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)

            msg_struct = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg_struct), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg_struct))
                user32.DispatchMessageW(ctypes.byref(msg_struct))

            for obj in (bg_brush, border_brush, accent_brush, title_font, sub_font):
                gdi32.DeleteObject(obj)
            user32.UnregisterClassW(class_name, hinst)
            self._hwnd = None
        except Exception as exc:
            self.last_error = str(exc)
            self._ready_event.set()
