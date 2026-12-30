"""Standard Win32 PostMessageW background keyboard and mouse helpers."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import time

WM_ACTIVATE = 0x0006
WA_ACTIVE = 1
WM_SETFOCUS = 0x0007
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
MK_LBUTTON = 0x0001
VK_LBUTTON = 0x01
VK_RBUTTON = 0x02

MAPVK_VK_TO_VSC = 0


def make_key_lparam(vk: int, is_up: bool = False, scan_code: int | None = None) -> int:
    """Build the lParam for WM_KEYDOWN / WM_KEYUP including the hardware scan code."""
    if scan_code is None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        scan_code = int(user32.MapVirtualKeyW(int(vk), MAPVK_VK_TO_VSC))
    lparam = 1 | ((scan_code & 0xFF) << 16)
    if is_up:
        lparam |= (1 << 30) | (1 << 31)
    return lparam


def make_mouse_lparam(x: int, y: int) -> int:
    """Pack client-area (x, y) coordinates into an lParam for mouse messages."""
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def _post_message(hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    return bool(user32.PostMessageW(hwnd, msg, wparam, lparam))


def post_key_hold(
    hwnd: int,
    vk: int,
    hold_seconds: float = 0.12,
    wake_window: bool = False,
) -> bool:
    """Send WM_KEYDOWN, wait hold_seconds, then send WM_KEYUP to hwnd.

    When wake_window is True, posts WM_ACTIVATE(WA_ACTIVE) and WM_SETFOCUS first
    without changing the OS foreground window.
    """
    ok = True
    if wake_window:
        ok = _post_message(hwnd, WM_ACTIVATE, WA_ACTIVE, 0) and ok
        ok = _post_message(hwnd, WM_SETFOCUS, 0, 0) and ok

    down_lparam = make_key_lparam(vk, is_up=False)
    up_lparam = make_key_lparam(vk, is_up=True)
    try:
        ok = _post_message(hwnd, WM_KEYDOWN, vk, down_lparam) and ok
        time.sleep(hold_seconds)
    finally:
        ok = _post_message(hwnd, WM_KEYUP, vk, up_lparam) and ok
    return ok


def _get_cursor_pos() -> tuple[int, int] | None:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    pt = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        return None
    return (int(pt.x), int(pt.y))


def _set_cursor_pos(x: int, y: int) -> bool:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    return bool(user32.SetCursorPos(int(x), int(y)))


def _client_to_screen(hwnd: int, client_x: int, client_y: int) -> tuple[int, int] | None:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    pt = wintypes.POINT(int(client_x), int(client_y))
    if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        return None
    return (int(pt.x), int(pt.y))


def _is_mouse_button_down() -> bool:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    return bool(
        (user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
        or (user32.GetAsyncKeyState(VK_RBUTTON) & 0x8000)
    )


def _wait_for_idle_mouse(
    max_wait_seconds: float = 1.5,
    quiet_seconds: float = 0.25,
    poll_seconds: float = 0.03,
    get_pos=_get_cursor_pos,
    is_button_down=_is_mouse_button_down,
    clock_fn=time.monotonic,
    sleep_fn=time.sleep,
) -> float:
    """Wait until the user stops moving the mouse and releases LMB/RMB, up to max_wait_seconds."""
    start = clock_fn()
    quiet_start: float | None = None
    last_pos = get_pos()
    max_iters = int(max_wait_seconds / max(0.005, poll_seconds)) + 4

    for _ in range(max_iters):
        now = clock_fn()
        elapsed = now - start
        if elapsed >= max_wait_seconds:
            return elapsed

        btn_down = is_button_down()
        pos = get_pos()
        moved = (
            last_pos is not None
            and pos is not None
            and (abs(pos[0] - last_pos[0]) > 3 or abs(pos[1] - last_pos[1]) > 3)
        )

        if btn_down or moved:
            quiet_start = None
            last_pos = pos
        else:
            if quiet_start is None:
                quiet_start = now
            if (now - quiet_start) >= quiet_seconds:
                return elapsed

        step = min(poll_seconds, max(0.0, max_wait_seconds - elapsed))
        if step > 0:
            sleep_fn(step)

    return clock_fn() - start


def post_left_click(
    hwnd: int,
    client_x: int,
    client_y: int,
    hold_seconds: float = 0.08,
    wake_window: bool = False,
    cursor_assist: bool = True,
    hover_settle_seconds: float = 0.06,
    release_settle_seconds: float = 0.08,
    wait_idle_mouse: bool = True,
) -> bool:
    """Post a left mouse click at client-area coordinates (client_x, client_y).

    When cursor_assist is True, waits briefly for an idle mouse (if enabled),
    temporarily snaps the OS cursor to the target screen coordinate while posting
    WM_MOUSEMOVE, WM_LBUTTONDOWN, and WM_LBUTTONUP directly to hwnd, and waits
    briefly for hover and release so Unreal Engine finishes processing the click
    before the cursor restores.
    """
    ok = True
    old_pos: tuple[int, int] | None = None
    moved_cursor = False

    if cursor_assist:
        if wait_idle_mouse:
            _wait_for_idle_mouse()
        old_pos = _get_cursor_pos()
        screen_pos = _client_to_screen(hwnd, client_x, client_y)
        if screen_pos is not None:
            moved_cursor = _set_cursor_pos(screen_pos[0], screen_pos[1])

    try:
        if wake_window:
            ok = _post_message(hwnd, WM_ACTIVATE, WA_ACTIVE, 0) and ok
            ok = _post_message(hwnd, WM_SETFOCUS, 0, 0) and ok

        lparam = make_mouse_lparam(client_x, client_y)
        ok = _post_message(hwnd, WM_MOUSEMOVE, 0, lparam) and ok
        if hover_settle_seconds > 0:
            time.sleep(hover_settle_seconds)
        try:
            ok = _post_message(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam) and ok
            if hold_seconds > 0:
                time.sleep(hold_seconds)
        finally:
            ok = _post_message(hwnd, WM_LBUTTONUP, 0, lparam) and ok
            if cursor_assist and release_settle_seconds > 0:
                time.sleep(release_settle_seconds)
        return ok
    finally:
        if moved_cursor and old_pos is not None:
            _set_cursor_pos(old_pos[0], old_pos[1])


class BackgroundInputController:
    """Stateful PostMessage controller for holding A/D, tapping F, and clicking safely."""

    def __init__(
        self,
        hwnd: int,
        wake_window: bool = True,
        cursor_assist: bool = True,
    ) -> None:
        self.hwnd = int(hwnd)
        self.wake_window = bool(wake_window)
        self.cursor_assist = bool(cursor_assist)
        self._held_keys: set[int] = set()
        self._current_steer: str = "none"

    @property
    def current_steer(self) -> str:
        return self._current_steer

    def wake(self) -> bool:
        if not self.wake_window:
            return True
        ok = _post_message(self.hwnd, WM_ACTIVATE, WA_ACTIVE, 0)
        ok = _post_message(self.hwnd, WM_SETFOCUS, 0, 0) and ok
        return ok

    def key_down(self, vk: int) -> bool:
        vk = int(vk)
        if vk in self._held_keys:
            return True
        self.wake()
        ok = _post_message(self.hwnd, WM_KEYDOWN, vk, make_key_lparam(vk, is_up=False))
        self._held_keys.add(vk)
        return ok

    def key_up(self, vk: int) -> bool:
        vk = int(vk)
        if vk not in self._held_keys:
            return True
        self._held_keys.discard(vk)
        return _post_message(self.hwnd, WM_KEYUP, vk, make_key_lparam(vk, is_up=True))

    def set_steer(self, direction: str) -> None:
        """Hold 'left' (A), 'right' (D), or 'none', always releasing opposite key first."""
        direction = direction if direction in ("left", "right", "none") else "none"
        if direction == self._current_steer:
            return

        vk_a = ord("A")
        vk_d = ord("D")
        if direction == "left":
            self.key_up(vk_d)
            self.key_down(vk_a)
        elif direction == "right":
            self.key_up(vk_a)
            self.key_down(vk_d)
        else:
            self.key_up(vk_a)
            self.key_up(vk_d)
        self._current_steer = direction

    def tap_key(self, vk: int, hold_seconds: float = 0.08) -> bool:
        vk = int(vk)
        ok = self.wake()
        try:
            ok = _post_message(self.hwnd, WM_KEYDOWN, vk, make_key_lparam(vk, is_up=False)) and ok
            time.sleep(hold_seconds)
        finally:
            ok = _post_message(self.hwnd, WM_KEYUP, vk, make_key_lparam(vk, is_up=True)) and ok
            self._held_keys.discard(vk)
        return ok

    def click_client(
        self,
        x: int,
        y: int,
        hold_seconds: float = 0.08,
        wait_idle_mouse: bool = True,
    ) -> bool:
        return post_left_click(
            self.hwnd,
            int(x),
            int(y),
            hold_seconds=hold_seconds,
            wake_window=self.wake_window,
            cursor_assist=self.cursor_assist,
            wait_idle_mouse=wait_idle_mouse,
        )

    def release_all(self) -> None:
        for vk in list(self._held_keys):
            self.key_up(vk)
        self._current_steer = "none"
