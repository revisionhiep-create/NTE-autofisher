"""Phase 1 tests for settings loading, window matching, and PrintWindow capture."""

from __future__ import annotations

import numpy as np

from nte_gamepad_fisher.background_input import make_key_lparam, make_mouse_lparam
from nte_gamepad_fisher.settings_loader import (
    Region,
    load_yuiki_settings,
    region_to_window_local,
)
from nte_gamepad_fisher.window_capture import (
    WindowInfo,
    capture_window_bgr,
    capture_window_bgr_with_error,
    enable_dpi_awareness,
    find_nte_window,
    is_frame_mostly_black,
    list_visible_windows,
)


def test_load_real_yuiki_settings():
    settings = load_yuiki_settings()
    assert settings.minigame == Region(1392, 95, 1067, 31)
    assert settings.bite == Region(3551, 1362, 162, 154)
    assert settings.catch == Region(1636, 1431, 562, 45)
    assert settings.yellow_color.calibrated is True
    assert (settings.yellow_color.r, settings.yellow_color.g, settings.yellow_color.b) == (
        254,
        247,
        162,
    )
    assert settings.green_color.calibrated is True
    assert (settings.green_color.r, settings.green_color.g, settings.green_color.b) == (
        46,
        211,
        178,
    )
    assert settings.blue_color.calibrated is True
    assert (settings.blue_color.r, settings.blue_color.g, settings.blue_color.b) == (
        32,
        123,
        251,
    )


def test_region_to_window_local_fullscreen_and_offset():
    bite = Region(3551, 1362, 162, 154)
    assert region_to_window_local(bite, 0, 0, 3840, 1600) == (3551, 1362, 3713, 1516)

    win_reg = Region(500, 300, 200, 100)
    assert region_to_window_local(win_reg, 400, 250, 1920, 1080) == (100, 50, 300, 150)

    # Partially clipped at right/bottom edge
    assert region_to_window_local(Region(1800, 1000, 300, 200), 0, 0, 1920, 1080) == (
        1800,
        1000,
        1920,
        1080,
    )

    # Out of bounds or unconfigured
    assert region_to_window_local(Region(4000, 100, 50, 50), 0, 0, 3840, 1600) is None
    assert region_to_window_local(Region(0, 0, 0, 0), 0, 0, 3840, 1600) is None


def test_find_nte_window_filters_correctly():
    windows = [
        WindowInfo(1, 100, "Yuiki FQOL.exe", "Yuiki FQOL", 0, 0, 800, 600, False),
        WindowInfo(2, 200, "Antigravity.exe", "NTE Auto Fishing - Antigravity", 0, 0, 1200, 800, False),
        WindowInfo(3, 300, "HT-Win64-Shipping.exe", "Neverness to Everness", 0, 0, 3840, 1600, False),
        WindowInfo(4, 400, "chrome.exe", "Twitch - Google Chrome", 0, 0, 1920, 1080, False),
    ]
    found = find_nte_window(windows)
    assert found is not None
    assert found.hwnd == 3

    only_ignored = [windows[0], windows[1], windows[3]]
    assert find_nte_window(only_ignored) is None


def test_find_nte_window_ignores_chrome_and_matches_htgame():
    windows = [
        WindowInfo(
            10,
            27764,
            "chrome.exe",
            "NTE-tools/NTE-Drive-Calculator: Drive Calculater for Neverness to Everness (NTE). - Google Chrome",
            -31991,
            -32000,
            181,
            25,
            True,
        ),
        WindowInfo(20, 44828, "HTGame.exe", "NTE  ", 0, 0, 3840, 1600, False),
        WindowInfo(30, 500, "cmd.exe", "C:\\windows\\system32\\cmd.exe - NTE test", 0, 0, 900, 500, False),
    ]
    found = find_nte_window(windows)
    assert found is not None
    assert found.hwnd == 20
    assert found.process_name == "HTGame.exe"


def test_is_frame_mostly_black():
    black = np.zeros((100, 100, 3), dtype=np.uint8)
    bright = np.full((100, 100, 3), 120, dtype=np.uint8)
    assert is_frame_mostly_black(black) is True
    assert is_frame_mostly_black(bright) is False


def test_capture_window_bgr_smoke():
    enable_dpi_awareness()
    windows = [
        w
        for w in list_visible_windows()
        if not w.is_minimized and w.client_width >= 200 and w.client_height >= 200
    ]
    assert windows, "Expected at least one visible non-minimized window"

    captured = None
    for win in windows:
        frame = capture_window_bgr(win.hwnd)
        if frame is not None and frame.ndim == 3 and frame.shape[2] == 3:
            captured = frame
            break

    assert captured is not None
    assert captured.shape[0] > 0 and captured.shape[1] > 0


def test_capture_window_bgr_with_error_smoke():
    enable_dpi_awareness()
    windows = [
        w
        for w in list_visible_windows()
        if not w.is_minimized and w.client_width >= 200 and w.client_height >= 200
    ]
    assert windows, "Expected at least one visible non-minimized window"

    result = None
    for win in windows:
        frame, err = capture_window_bgr_with_error(win.hwnd)
        if frame is not None and frame.ndim == 3 and frame.shape[2] == 3:
            result = (frame, err)
            break

    assert result is not None
    assert result[1] == 0


def test_make_key_lparam_flags_and_scancode():
    down = make_key_lparam(ord("A"), is_up=False, scan_code=0x1E)
    up = make_key_lparam(ord("A"), is_up=True, scan_code=0x1E)
    assert down == (1 | (0x1E << 16))
    assert up == (1 | (0x1E << 16) | (1 << 30) | (1 << 31))


def test_make_mouse_lparam_packing():
    assert make_mouse_lparam(123, 456) == ((456 << 16) | 123)
    assert make_mouse_lparam(0, 0) == 0
    assert make_mouse_lparam(3840, 1600) == ((1600 << 16) | 3840)
