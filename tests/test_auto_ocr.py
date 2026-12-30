"""Tests for any-screen-size auto-detection and offline OCR catch detection."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from nte_gamepad_fisher.fishing_engine import FishingEngine, VK_F
from nte_gamepad_fisher.ocr_helper import detect_catch_ocr
from nte_gamepad_fisher.settings_loader import FisherConfig, load_yuiki_settings
from nte_gamepad_fisher.vision import (
    compute_auto_layout,
    detect_bite,
    detect_catch_scaled,
    detect_minigame,
    scaled_bite_threshold,
)
from nte_gamepad_fisher.window_capture import WindowInfo

APPDATA_YUIKI = Path.home() / "AppData" / "Roaming" / "Yuiki FQOL"
TEST_OUTPUT = Path(__file__).resolve().parent.parent / "test_output"


def test_auto_layout_covers_all_resolutions():
    for w, h in ((1280, 720), (1920, 1080), (2560, 1440), (3840, 2160), (3840, 1600)):
        layout = compute_auto_layout(w, h)
        for x1, y1, x2, y2 in (layout.minigame, layout.bite, layout.catch):
            assert 0 <= x1 < x2 <= w
            assert 0 <= y1 < y2 <= h
        sx, sy = layout.safe_click
        assert 0 < sx < w
        assert 0 < sy < h

    # Real user calibrated regions at 3840x1600 must sit strictly inside auto-layout search zones.
    settings = load_yuiki_settings()
    layout_uw = compute_auto_layout(3840, 1600)
    for reg, zone in (
        (settings.minigame, layout_uw.minigame),
        (settings.bite, layout_uw.bite),
        (settings.catch, layout_uw.catch),
    ):
        assert zone[0] <= reg.x
        assert zone[1] <= reg.y
        assert reg.x + reg.w <= zone[2]
        assert reg.y + reg.h <= zone[3]


def test_ocr_detects_real_catch_banner_at_multiple_scales():
    settings = load_yuiki_settings()
    tmpl = cv2.imread(settings.catch_template_path)
    assert tmpl is not None

    for scale in (1.0, 0.67, 0.50):
        scaled = (
            tmpl
            if scale == 1.0
            else cv2.resize(
                tmpl,
                (max(1, int(round(tmpl.shape[1] * scale))), max(1, int(round(tmpl.shape[0] * scale)))),
                interpolation=cv2.INTER_AREA,
            )
        )
        # Pad slightly like a real auto catch band crop
        padded = cv2.copyMakeBorder(scaled, 20, 20, 40, 40, cv2.BORDER_CONSTANT, value=(20, 30, 50))
        matched, text, conf = detect_catch_ocr(padded)
        assert matched is True, f"Failed at scale={scale}: got {text!r}"
        assert conf >= 50.0


def test_ocr_rejects_non_catch_frames():
    non_catch = cv2.imread(str(TEST_OUTPUT / "catch.png"))
    assert non_catch is not None
    matched, _text, _conf = detect_catch_ocr(non_catch)
    assert matched is False

    preview = cv2.imread(str(TEST_OUTPUT / "nte_preview.png"))
    assert preview is not None
    layout = compute_auto_layout(preview.shape[1], preview.shape[0])
    x1, y1, x2, y2 = layout.catch
    matched2, _text2, _conf2 = detect_catch_ocr(preview[y1:y2, x1:x2])
    assert matched2 is False


def test_auto_mode_zero_false_positives_on_real_nte_preview():
    settings = load_yuiki_settings()
    preview = cv2.imread(str(TEST_OUTPUT / "nte_preview.png"))
    assert preview is not None
    h, w = preview.shape[:2]
    layout = compute_auto_layout(w, h)

    mx1, my1, mx2, my2 = layout.minigame
    bx1, by1, bx2, by2 = layout.bite
    mg = detect_minigame(
        preview[my1:my2, mx1:mx2],
        settings.yellow_color,
        settings.green_color,
        settings.saturation_floor_pct,
        height_scale=layout.height_scale,
    )
    bite_px = detect_bite(
        preview[by1:by2, bx1:bx2],
        settings.blue_color,
        settings.saturation_floor_pct,
    )
    bite_thr = scaled_bite_threshold(settings.bite_sensitivity, layout.height_scale)
    assert mg.active is False
    assert bite_px < bite_thr


def _build_scaled_1080p_assets(settings):
    w, h = 1920, 1080
    layout = compute_auto_layout(w, h)
    hs = layout.height_scale

    bite_raw = cv2.imread(str(APPDATA_YUIKI / "captures" / "bite.png"))
    mg_raw = cv2.imread(str(APPDATA_YUIKI / "captures" / "minigame.png"))
    catch_raw = cv2.imread(settings.catch_template_path)

    bite_s = cv2.resize(
        bite_raw,
        (int(round(bite_raw.shape[1] * hs)), int(round(bite_raw.shape[0] * hs))),
        interpolation=cv2.INTER_AREA,
    )
    mg_s = cv2.resize(
        mg_raw,
        (int(round(mg_raw.shape[1] * hs)), int(round(mg_raw.shape[0] * hs))),
        interpolation=cv2.INTER_AREA,
    )
    catch_s = cv2.resize(
        catch_raw,
        (int(round(catch_raw.shape[1] * hs)), int(round(catch_raw.shape[0] * hs))),
        interpolation=cv2.INTER_AREA,
    )

    f_idle = np.zeros((h, w, 3), dtype=np.uint8)

    f_bite = f_idle.copy()
    bx, by = layout.bite[0] + 80, layout.bite[1] + 80
    f_bite[by : by + bite_s.shape[0], bx : bx + bite_s.shape[1]] = bite_s

    f_mg_left = f_idle.copy()
    mx, my = (w - mg_s.shape[1]) // 2, layout.minigame[1] + 40
    f_mg_left[my : my + mg_s.shape[0], mx : mx + mg_s.shape[1]] = mg_s

    f_mg_right = f_idle.copy()
    f_mg_right[my : my + mg_s.shape[0], mx : mx + mg_s.shape[1]] = cv2.flip(mg_s, 1)

    f_catch = f_idle.copy()
    cx, cy = (w - catch_s.shape[1]) // 2, layout.catch[1] + 60
    f_catch[cy : cy + catch_s.shape[0], cx : cx + catch_s.shape[1]] = catch_s

    return layout, f_idle, f_bite, f_mg_left, f_mg_right, f_catch


def test_auto_mode_detects_scaled_bite_and_minigame_at_1080p():
    settings = load_yuiki_settings()
    layout, _f_idle, f_bite, f_mg_left, _f_mg_right, _f_catch = _build_scaled_1080p_assets(settings)

    bx1, by1, bx2, by2 = layout.bite
    bite_px = detect_bite(f_bite[by1:by2, bx1:bx2], settings.blue_color, settings.saturation_floor_pct)
    assert bite_px >= scaled_bite_threshold(settings.bite_sensitivity, layout.height_scale)

    mx1, my1, mx2, my2 = layout.minigame
    mg = detect_minigame(
        f_mg_left[my1:my2, mx1:mx2],
        settings.yellow_color,
        settings.green_color,
        settings.saturation_floor_pct,
        height_scale=layout.height_scale,
    )
    assert mg.active is True
    assert mg.green_right > mg.green_left
    assert mg.yellow_x is not None


class _FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def sleep(self, dt: float) -> None:
        self.t += max(0.0, dt)


class _FakeInput:
    def __init__(self) -> None:
        self.wake_window = True
        self.current_steer = "none"
        self.taps: list[int] = []
        self.steers: list[str] = []
        self.clicks: list[tuple[int, int]] = []
        self.release_count = 0

    def tap_key(self, vk: int, hold_seconds: float = 0.08) -> bool:
        self.taps.append(vk)
        return True

    def set_steer(self, direction: str) -> None:
        if direction != self.current_steer:
            self.steers.append(direction)
            self.current_steer = direction

    def click_client(self, x: int, y: int, hold_seconds: float = 0.05) -> bool:
        self.clicks.append((x, y))
        return True

    def release_all(self) -> None:
        self.current_steer = "none"
        self.release_count += 1


class _SequenceCapturer:
    def __init__(self, frames: list[np.ndarray], on_exhausted) -> None:
        self._frames = frames
        self._idx = 0
        self._on_exhausted = on_exhausted

    def capture(self, _hwnd: int):
        if self._idx >= len(self._frames):
            self._on_exhausted()
            return self._frames[-1], 0
        frame = self._frames[self._idx]
        self._idx += 1
        return frame, 0

    def close(self) -> None:
        pass


def test_fishing_engine_auto_ocr_full_cycle_1080p():
    settings = load_yuiki_settings()
    config = FisherConfig(auto_detect_regions=True, wake_window=True, dismiss_fallback_seconds=10.0)
    layout, f_idle, f_bite, f_mg_left, f_mg_right, f_catch = _build_scaled_1080p_assets(settings)
    win = WindowInfo(1, 100, "HTGame.exe", "NTE", 0, 0, 1920, 1080, False)
    clock = _FakeClock()
    fake_input = _FakeInput()

    sequence = (
        [f_idle] * 20
        + [f_bite]
        + [f_mg_left, f_mg_left, f_mg_right]
        + [f_idle] * 5
        + [f_catch] * 12
        + [f_idle] * 60
    )

    engine: FishingEngine | None = None

    def stop_engine() -> None:
        assert engine is not None
        engine.request_stop()

    logs: list[str] = []
    engine = FishingEngine(
        settings=settings,
        config=config,
        hwnd=1,
        on_log=logs.append,
        capturer=_SequenceCapturer(sequence, stop_engine),
        input_ctrl=fake_input,
        window_info_fn=lambda _h: win,
        clock_fn=clock.now,
        sleep_fn=clock.sleep,
    )
    engine.run()

    assert engine.fish_caught == 1
    assert fake_input.taps.count(VK_F) >= 4
    assert "right" in fake_input.steers
    assert "left" in fake_input.steers
    assert fake_input.clicks == []
    assert any(("OCR '" in ln or "catch match" in ln) for ln in logs), (
        f"Expected catch dismiss log, got: {logs}"
    )
    assert fake_input.current_steer == "none"
    assert fake_input.release_count >= 2


def test_detect_catch_scaled_fast_across_resolutions():
    settings = load_yuiki_settings()
    tmpl = cv2.imread(settings.catch_template_path, cv2.IMREAD_GRAYSCALE)
    assert tmpl is not None

    for w, h in ((1280, 720), (1920, 1080), (3840, 1600)):
        layout = compute_auto_layout(w, h)
        hs = layout.height_scale
        tw = max(8, int(round(tmpl.shape[1] * hs)))
        th = max(8, int(round(tmpl.shape[0] * hs)))
        t_s = cv2.resize(tmpl, (tw, th), interpolation=cv2.INTER_AREA if hs < 1.0 else cv2.INTER_LINEAR)
        bw = layout.catch[2] - layout.catch[0]
        bh = layout.catch[3] - layout.catch[1]
        band = np.full((bh, bw), 40, dtype=np.uint8)
        ox = (bw - tw) // 2
        oy = (bh - th) // 2
        band[oy : oy + th, ox : ox + tw] = t_s
        score = detect_catch_scaled(band, tmpl, height_scale=hs)
        assert score >= 85.0, f"Low score at {w}x{h}: {score:.1f}"

    non_catch = cv2.imread(str(TEST_OUTPUT / "catch.png"))
    assert non_catch is not None
    assert detect_catch_scaled(non_catch, tmpl, height_scale=1.0) < 35.0

    preview = cv2.imread(str(TEST_OUTPUT / "nte_preview.png"))
    assert preview is not None
    layout_p = compute_auto_layout(preview.shape[1], preview.shape[0])
    x1, y1, x2, y2 = layout_p.catch
    assert detect_catch_scaled(preview[y1:y2, x1:x2], tmpl, height_scale=layout_p.height_scale) < 35.0


def test_post_left_click_cursor_assist_restores_cursor_on_error(monkeypatch):
    import pytest
    import nte_gamepad_fisher.background_input as bi

    cursor_moves: list[tuple[int, int]] = []
    posted: list[tuple[int, int]] = []

    monkeypatch.setattr(bi, "_get_cursor_pos", lambda: (1500, 700))
    monkeypatch.setattr(bi, "_client_to_screen", lambda _hwnd, cx, cy: (cx + 10, cy + 20))
    monkeypatch.setattr(bi, "_set_cursor_pos", lambda x, y: (cursor_moves.append((x, y)) or True))

    def fake_post(_hwnd, msg, _wparam, _lparam):
        posted.append((msg, len(cursor_moves)))
        if msg == bi.WM_LBUTTONDOWN:
            raise RuntimeError("boom")
        return True

    monkeypatch.setattr(bi, "_post_message", fake_post)

    with pytest.raises(RuntimeError, match="boom"):
        bi.post_left_click(
            123,
            50,
            60,
            hold_seconds=0.0,
            wake_window=False,
            cursor_assist=True,
            hover_settle_seconds=0.0,
            release_settle_seconds=0.0,
            wait_idle_mouse=False,
        )

    # First snapped to converted screen pos (60, 80), then always restored to original (1500, 700)
    assert cursor_moves == [(60, 80), (1500, 700)]
    # WM_LBUTTONDOWN was sent after moving cursor to target, and WM_LBUTTONUP still fired in finally
    msgs = [m for m, _ in posted]
    assert bi.WM_LBUTTONDOWN in msgs
    assert bi.WM_LBUTTONUP in msgs


def test_post_left_click_waits_for_hover_and_release_before_cursor_restore(monkeypatch):
    import nte_gamepad_fisher.background_input as bi

    events: list[tuple] = []

    monkeypatch.setattr(bi, "_get_cursor_pos", lambda: (1500, 700))
    monkeypatch.setattr(bi, "_client_to_screen", lambda _hwnd, cx, cy: (cx + 10, cy + 20))
    monkeypatch.setattr(bi, "_set_cursor_pos", lambda x, y: (events.append(("cursor", x, y)) or True))
    monkeypatch.setattr(bi, "_post_message", lambda _h, msg, _w, _l: (events.append(("msg", msg)) or True))
    monkeypatch.setattr(bi.time, "sleep", lambda dt: events.append(("sleep", round(dt, 3))))

    ok = bi.post_left_click(
        123,
        50,
        60,
        hold_seconds=0.08,
        wake_window=False,
        cursor_assist=True,
        hover_settle_seconds=0.06,
        release_settle_seconds=0.08,
        wait_idle_mouse=False,
    )
    assert ok is True
    assert events == [
        ("cursor", 60, 80),
        ("msg", bi.WM_MOUSEMOVE),
        ("sleep", 0.06),
        ("msg", bi.WM_LBUTTONDOWN),
        ("sleep", 0.08),
        ("msg", bi.WM_LBUTTONUP),
        ("sleep", 0.08),
        ("cursor", 1500, 700),
    ]


def test_waiting_bite_smart_retry_dismisses_lingering_catch_popup():
    settings = load_yuiki_settings()
    config = FisherConfig(auto_detect_regions=True, wake_window=True)
    w, h = 1280, 720
    layout = compute_auto_layout(w, h)
    win = WindowInfo(1, 100, "HTGame.exe", "NTE", 0, 0, w, h, False)
    clock = _FakeClock()
    fake_input = _FakeInput()

    f_idle = np.zeros((h, w, 3), dtype=np.uint8)
    # Run long enough for >5s in WAITING_BITE + smart retry + re-cast, but FAR below 60s stuck timeout
    engine: FishingEngine | None = None
    logs: list[str] = []
    ocr_calls = [0]

    def fake_ocr(_img):
        ocr_calls[0] += 1
        # First OCR call (in WAITING_BITE smart retry) sees lingering popup; after click it's gone!
        if ocr_calls[0] == 1:
            return True, "Press empty area to close", 95.0
        return False, "", 0.0

    class _ClockCap:
        def capture(self, _hwnd):
            if clock.now() >= 15.0:
                engine.request_stop()
            return f_idle, 0

        def close(self):
            pass

    engine = FishingEngine(
        settings=settings,
        config=config,
        hwnd=1,
        on_log=logs.append,
        capturer=_ClockCap(),
        input_ctrl=fake_input,
        window_info_fn=lambda _h: win,
        ocr_fn=fake_ocr,
        clock_fn=clock.now,
        sleep_fn=clock.sleep,
    )
    engine.run()

    assert clock.now() < 20.0
    assert fake_input.clicks == []
    assert fake_input.taps.count(VK_F) >= 3
    assert any("Smart retry" in ln for ln in logs)


def test_wait_for_idle_mouse_waits_for_pause_and_button_release():
    import nte_gamepad_fisher.background_input as bi

    # Moving mouse stops after 2 polls -> waits until quiet window finishes
    clock1 = _FakeClock()
    positions = [(0, 0), (15, 0), (30, 0)]
    pos_idx = [0]

    def get_pos1():
        p = positions[min(pos_idx[0], len(positions) - 1)]
        pos_idx[0] += 1
        return p

    waited1 = bi._wait_for_idle_mouse(
        max_wait_seconds=1.5,
        quiet_seconds=0.10,
        poll_seconds=0.03,
        get_pos=get_pos1,
        is_button_down=lambda: False,
        clock_fn=clock1.now,
        sleep_fn=clock1.sleep,
    )
    assert 0.12 <= waited1 < 1.5

    # Held mouse button released after 3 polls -> waits until release + quiet window
    clock2 = _FakeClock()
    btn_polls = [0]

    def btn_down2():
        btn_polls[0] += 1
        return btn_polls[0] <= 3

    waited2 = bi._wait_for_idle_mouse(
        max_wait_seconds=1.5,
        quiet_seconds=0.10,
        poll_seconds=0.03,
        get_pos=lambda: (100, 100),
        is_button_down=btn_down2,
        clock_fn=clock2.now,
        sleep_fn=clock2.sleep,
    )
    assert 0.18 <= waited2 < 1.5

    # Continuously moving mouse caps at max_wait_seconds
    clock3 = _FakeClock()
    mx = [0]

    def get_pos3():
        mx[0] += 20
        return (mx[0], 0)

    waited3 = bi._wait_for_idle_mouse(
        max_wait_seconds=0.20,
        quiet_seconds=0.10,
        poll_seconds=0.03,
        get_pos=get_pos3,
        is_button_down=lambda: False,
        clock_fn=clock3.now,
        sleep_fn=clock3.sleep,
    )
    assert abs(waited3 - 0.20) < 0.01
