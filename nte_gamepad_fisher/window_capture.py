"""Background window enumeration and PrintWindow capture using pure ctypes."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import numpy as np

PW_CLIENTONLY = 0x1
PW_RENDERFULLCONTENT = 0x2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
BI_RGB = 0
DIB_RGB_COLORS = 0
SRCCOPY = 0x00CC0020


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    pid: int
    process_name: str
    title: str
    client_left: int
    client_top: int
    client_width: int
    client_height: int
    is_minimized: bool


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


_dpi_initialized = False


def enable_dpi_awareness() -> str:
    """Enable Per-Monitor Aware V2 DPI scaling so coordinates match physical pixels."""
    global _dpi_initialized
    if _dpi_initialized:
        return "already_initialized"

    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            _dpi_initialized = True
            return "per_monitor_v2"
    except Exception:
        pass

    try:
        shcore = ctypes.windll.shcore
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        if shcore.SetProcessDpiAwareness(2) == 0:
            _dpi_initialized = True
            return "per_monitor_v1"
    except Exception:
        pass

    try:
        if user32.SetProcessDPIAware():
            _dpi_initialized = True
            return "system_aware"
    except Exception:
        pass

    return "unchanged"


def _get_process_name(pid: int) -> str:
    if pid <= 0:
        return ""
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf_len = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            return Path(buf.value).name
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _get_window_title(hwnd: int) -> str:
    user32 = ctypes.windll.user32
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def get_window_info(hwnd: int) -> WindowInfo | None:
    """Build WindowInfo for a given HWND."""
    user32 = ctypes.windll.user32
    if not user32.IsWindow(hwnd):
        return None

    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    is_minimized = bool(user32.IsIconic(hwnd))

    client = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(client))
    origin = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(origin))

    return WindowInfo(
        hwnd=int(hwnd),
        pid=int(pid.value),
        process_name=_get_process_name(int(pid.value)),
        title=_get_window_title(hwnd),
        client_left=int(origin.x),
        client_top=int(origin.y),
        client_width=max(0, int(client.right - client.left)),
        client_height=max(0, int(client.bottom - client.top)),
        is_minimized=is_minimized,
    )


def list_visible_windows() -> list[WindowInfo]:
    """Return visible top-level windows with titles."""
    user32 = ctypes.windll.user32
    windows: list[WindowInfo] = []

    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        title = _get_window_title(hwnd)
        if not title.strip():
            return True
        info = get_window_info(hwnd)
        if info is not None and (info.is_minimized or (info.client_width > 0 and info.client_height > 0)):
            windows.append(info)
        return True

    user32.EnumWindows(enum_proc_type(_callback), 0)
    return windows


def is_running_as_admin() -> bool:
    """Return True when the current process has Administrator privileges."""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


_NTE_KEYWORDS = ("nte", "neverness", "ht-win64", "htgame", "异环")
_EXCLUDED_KEYWORDS = ("yuiki", "antigravity")
_EXCLUDED_PROCESSES = (
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "windowsterminal.exe",
    "python.exe",
    "pythonw.exe",
    "code.exe",
)


def find_nte_window(windows: Iterable[WindowInfo] | None = None) -> WindowInfo | None:
    """Find the most likely NTE game window while ignoring browsers, terminals, Yuiki FQOL, and Antigravity."""
    candidates = list(windows) if windows is not None else list_visible_windows()
    matches: list[tuple[int, WindowInfo]] = []

    for win in candidates:
        proc_low = win.process_name.lower()
        title_low = win.title.lower()
        haystack = f"{proc_low} {title_low}"
        if proc_low in _EXCLUDED_PROCESSES:
            continue
        if any(ex in haystack for ex in _EXCLUDED_KEYWORDS):
            continue
        if not any(kw in haystack for kw in _NTE_KEYWORDS):
            continue

        score = 0
        if "htgame.exe" in proc_low or "ht-win64" in proc_low:
            score += 200
        if "neverness" in title_low or "异环" in title_low:
            score += 80
        if "nte" in proc_low or "nte" in title_low:
            score += 40
        if not win.is_minimized:
            score += 10
        if win.client_width >= 640 and win.client_height >= 360:
            score += 5
        matches.append((score, win))

    if not matches:
        return None
    matches.sort(key=lambda item: (item[0], item[1].client_width * item[1].client_height), reverse=True)
    return matches[0][1]


def is_frame_mostly_black(frame: np.ndarray, threshold: float = 2.0) -> bool:
    """Return True when the frame mean brightness is below threshold."""
    if frame is None or frame.size == 0:
        return True
    return float(np.mean(frame)) < threshold


def _read_dib_bgr(hdc: int, hbitmap: int, width: int, height: int) -> np.ndarray | None:
    gdi32 = ctypes.windll.gdi32
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height  # top-down DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB

    buf = ctypes.create_string_buffer(width * height * 4)
    lines = gdi32.GetDIBits(hdc, hbitmap, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
    if lines != height:
        return None
    arr = np.frombuffer(buf, dtype=np.uint8).reshape((height, width, 4))
    return arr[:, :, :3].copy()


def _print_window_to_bgr(hwnd: int, width: int, height: int, flags: int) -> tuple[np.ndarray | None, int]:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    wnd_dc = user32.GetDC(hwnd)
    if not wnd_dc:
        return None, int(ctypes.get_last_error())
    mem_dc = 0
    hbitmap = 0
    old_obj = 0
    try:
        mem_dc = gdi32.CreateCompatibleDC(wnd_dc)
        if not mem_dc:
            return None, int(ctypes.get_last_error())
        hbitmap = gdi32.CreateCompatibleBitmap(wnd_dc, width, height)
        if not hbitmap:
            return None, int(ctypes.get_last_error())
        old_obj = gdi32.SelectObject(mem_dc, hbitmap)
        ctypes.set_last_error(0)
        ok = user32.PrintWindow(hwnd, mem_dc, flags)
        err = int(ctypes.get_last_error())
        if not ok:
            return None, err
        frame = _read_dib_bgr(mem_dc, hbitmap, width, height)
        if frame is None:
            return None, int(ctypes.get_last_error())
        return frame, 0
    finally:
        if mem_dc and old_obj:
            gdi32.SelectObject(mem_dc, old_obj)
        if hbitmap:
            gdi32.DeleteObject(hbitmap)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, wnd_dc)


def capture_window_bgr_with_error(hwnd: int) -> tuple[np.ndarray | None, int]:
    """Capture a window's client area in BGR format via PrintWindow, returning (frame, last_error).

    Tries PW_CLIENTONLY | PW_RENDERFULLCONTENT (3) first so the returned bitmap
    matches the client area 1:1. Falls back to PW_RENDERFULLCONTENT (2) and
    crops to the client area offset if needed.
    """
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    if not user32.IsWindow(hwnd) or user32.IsIconic(hwnd):
        return None, 0

    client = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(client)):
        return None, int(ctypes.get_last_error())
    client_w = int(client.right - client.left)
    client_h = int(client.bottom - client.top)
    if client_w <= 0 or client_h <= 0:
        return None, 0

    frame, err = _print_window_to_bgr(hwnd, client_w, client_h, PW_CLIENTONLY | PW_RENDERFULLCONTENT)
    if frame is not None and not is_frame_mostly_black(frame):
        return frame, 0

    # Fallback: capture full window with PW_RENDERFULLCONTENT and crop client rect.
    win_rect = wintypes.RECT()
    origin = wintypes.POINT(0, 0)
    if not user32.GetWindowRect(hwnd, ctypes.byref(win_rect)) or not user32.ClientToScreen(
        hwnd, ctypes.byref(origin)
    ):
        return frame, err

    win_w = int(win_rect.right - win_rect.left)
    win_h = int(win_rect.bottom - win_rect.top)
    if win_w <= 0 or win_h <= 0:
        return frame, err

    full, full_err = _print_window_to_bgr(hwnd, win_w, win_h, PW_RENDERFULLCONTENT)
    if full is None:
        return frame, full_err or err

    off_x = max(0, int(origin.x - win_rect.left))
    off_y = max(0, int(origin.y - win_rect.top))
    crop_x2 = min(full.shape[1], off_x + client_w)
    crop_y2 = min(full.shape[0], off_y + client_h)
    if crop_x2 <= off_x or crop_y2 <= off_y:
        return frame, err

    cropped = full[off_y:crop_y2, off_x:crop_x2].copy()
    if frame is not None and is_frame_mostly_black(cropped):
        return frame, 0
    return cropped, 0


def capture_window_bgr(hwnd: int) -> np.ndarray | None:
    """Capture a window's client area in BGR format via PrintWindow."""
    frame, _err = capture_window_bgr_with_error(hwnd)
    return frame


class FastWindowCapturer:
    """Reusable PrintWindow capturer that caches its GDI bitmap and DIB buffer across frames."""

    def __init__(self) -> None:
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self._hwnd: int = 0
        self._width: int = 0
        self._height: int = 0
        self._wnd_dc: int = 0
        self._mem_dc: int = 0
        self._hbitmap: int = 0
        self._old_obj: int = 0
        self._buf = None
        self._bmi: _BITMAPINFO | None = None

    def _allocate(self, hwnd: int, width: int, height: int) -> bool:
        self.close()
        wnd_dc = self._user32.GetDC(hwnd)
        if not wnd_dc:
            return False
        mem_dc = self._gdi32.CreateCompatibleDC(wnd_dc)
        if not mem_dc:
            self._user32.ReleaseDC(hwnd, wnd_dc)
            return False
        hbitmap = self._gdi32.CreateCompatibleBitmap(wnd_dc, width, height)
        if not hbitmap:
            self._gdi32.DeleteDC(mem_dc)
            self._user32.ReleaseDC(hwnd, wnd_dc)
            return False
        old_obj = self._gdi32.SelectObject(mem_dc, hbitmap)

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        self._hwnd = hwnd
        self._width = width
        self._height = height
        self._wnd_dc = wnd_dc
        self._mem_dc = mem_dc
        self._hbitmap = hbitmap
        self._old_obj = old_obj
        self._bmi = bmi
        self._buf = ctypes.create_string_buffer(width * height * 4)
        return True

    def capture(self, hwnd: int) -> tuple[np.ndarray | None, int]:
        """Capture hwnd's client area as a BGR ndarray, returning (frame, last_error)."""
        if not self._user32.IsWindow(hwnd) or self._user32.IsIconic(hwnd):
            return None, 0

        client = wintypes.RECT()
        if not self._user32.GetClientRect(hwnd, ctypes.byref(client)):
            return None, int(ctypes.get_last_error())
        width = int(client.right - client.left)
        height = int(client.bottom - client.top)
        if width <= 0 or height <= 0:
            return None, 0

        if self._hwnd != hwnd or self._width != width or self._height != height or not self._mem_dc:
            if not self._allocate(hwnd, width, height):
                return capture_window_bgr_with_error(hwnd)

        ctypes.set_last_error(0)
        ok = self._user32.PrintWindow(hwnd, self._mem_dc, PW_CLIENTONLY | PW_RENDERFULLCONTENT)
        err = int(ctypes.get_last_error())
        if ok and self._buf is not None and self._bmi is not None:
            lines = self._gdi32.GetDIBits(
                self._mem_dc,
                self._hbitmap,
                0,
                height,
                self._buf,
                ctypes.byref(self._bmi),
                DIB_RGB_COLORS,
            )
            if lines == height:
                arr = np.frombuffer(self._buf, dtype=np.uint8).reshape((height, width, 4))
                frame = arr[:, :, :3].copy()
                if not is_frame_mostly_black(frame):
                    return frame, 0

        # Fall back to full-window PrintWindow crop if client-only failed or was black.
        return capture_window_bgr_with_error(hwnd)

    def close(self) -> None:
        """Release cached GDI handles safely (idempotent)."""
        if self._mem_dc and self._old_obj:
            self._gdi32.SelectObject(self._mem_dc, self._old_obj)
        if self._hbitmap:
            self._gdi32.DeleteObject(self._hbitmap)
        if self._mem_dc:
            self._gdi32.DeleteDC(self._mem_dc)
        if self._hwnd and self._wnd_dc:
            self._user32.ReleaseDC(self._hwnd, self._wnd_dc)
        self._hwnd = 0
        self._width = 0
        self._height = 0
        self._wnd_dc = 0
        self._mem_dc = 0
        self._hbitmap = 0
        self._old_obj = 0
        self._buf = None
        self._bmi = None

    def __enter__(self) -> "FastWindowCapturer":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
