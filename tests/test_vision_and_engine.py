"""Tests for vision detection, steering hysteresis, config persistence, and FishingEngine."""

from __future__ import annotations

from pathlib import Path
import numpy as np
import cv2

from nte_gamepad_fisher.fishing_engine import FishingEngine, VK_F, safe_click_center
from nte_gamepad_fisher.settings_loader import (
    FisherConfig,
    Region,
    load_fisher_config,
    load_yuiki_settings,
    save_fisher_config,
)
from nte_gamepad_fisher.vision import (
    MinigameReading,
    compute_steering,
    detect_bite,
    detect_catch,
    detect_minigame,
)
from nte_gamepad_fisher.window_capture import WindowInfo

APPDATA_YUIKI = Path.home() / "AppData" / "Roaming" / "Yuiki FQOL"
TEST_OUTPUT = Path(__file__).resolve().parent.parent / "test_output"


def test_real_bite_and_non_bite_detection():
    settings = load_yuiki_settings()
    bite_img = cv2.imread(str(APPDATA_YUIKI / "captures" / "bite.png"))
    assert bite_img is not None
    assert detect_bite(bite_img, settings.blue_color, settings.saturation_floor_pct) >= 1500

    non_bite_img = cv2.imread(str(TEST_OUTPUT / "bite.png"))
    assert non_bite_img is not None
    assert detect_bite(non_bite_img, settings.blue_color, settings.saturation_floor_pct) < 50


def test_real_minigame_detection_and_frames():
    settings = load_yuiki_settings()
    mg_img = cv2.imread(str(APPDATA_YUIKI / "captures" / "minigame.png"))
    assert mg_img is not None
    reading = detect_minigame(
        mg_img,
        settings.yellow_color,
        settings.green_color,
        settings.saturation_floor_pct,
    )
    assert reading.active is True
    assert 710 <= reading.green_left <= 725
    assert 925 <= reading.green_right <= 940
    assert reading.yellow_x is not None
    assert 520 <= reading.yellow_x <= 540

    frames = sorted((APPDATA_YUIKI / "frames").glob("mg_225206_*.png"))
    assert frames, "Expected saved minigame sample frames"
    active_count = 0
    for frame_path in frames[:10]:
        img = cv2.imread(str(frame_path))
        if img is None:
            continue
        r = detect_minigame(
            img,
            settings.yellow_color,
            settings.green_color,
            settings.saturation_floor_pct,
        )
        if r.active:
            active_count += 1
    assert active_count >= 5


def test_real_catch_template_detection():
    settings = load_yuiki_settings()
    tmpl = cv2.imread(settings.catch_template_path, cv2.IMREAD_GRAYSCALE)
    assert tmpl is not None
    assert detect_catch(tmpl, tmpl) >= 95.0

    non_catch = cv2.imread(str(TEST_OUTPUT / "catch.png"))
    assert non_catch is not None
    assert detect_catch(non_catch, tmpl) < 20.0

    black = np.zeros((45, 562, 3), dtype=np.uint8)
    score = detect_catch(black, tmpl)
    assert score == 0.0
    assert np.isfinite(score)


def test_compute_steering_hysteresis():
    # Green span [400, 600], center = 500, margin=60 -> trig=[460, 540], settle=40 -> inner=[480, 520]
    r_left = MinigameReading(True, 400, 600, 440.0, 2000, 100)
    assert compute_steering(r_left, "none", None, 60, 40) == ("right", 440.0)

    r_right = MinigameReading(True, 400, 600, 560.0, 2000, 100)
    assert compute_steering(r_right, "none", None, 60, 40) == ("left", 560.0)

    # Inside trigger zone but outside inner settle zone: hold current direction
    r_hold_r = MinigameReading(True, 400, 600, 470.0, 2000, 100)
    assert compute_steering(r_hold_r, "right", 440.0, 60, 40) == ("right", 470.0)
    assert compute_steering(r_hold_r, "none", 440.0, 60, 40) == ("none", 470.0)

    # Inside inner settle zone: release
    r_settled = MinigameReading(True, 400, 600, 500.0, 2000, 100)
    assert compute_steering(r_settled, "right", 470.0, 60, 40) == ("none", 500.0)
    assert compute_steering(r_settled, "left", 530.0, 60, 40) == ("none", 500.0)

    # Yellow temporarily occluded -> uses last_yellow_x
    r_occluded = MinigameReading(True, 400, 600, None, 2000, 0)
    assert compute_steering(r_occluded, "none", 430.0, 60, 40) == ("right", 430.0)


def test_fisher_config_roundtrip(tmp_path):
    cfg_path = tmp_path / "fisher_config.json"
    cfg = FisherConfig(wake_window=False, catch_threshold_pct=65, dismiss_fallback_seconds=4.0, always_on_top=True, max_fps=45)
    save_fisher_config(cfg, cfg_path)
    loaded = load_fisher_config(cfg_path)
    assert loaded == cfg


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
        self.closed = False

    def capture(self, _hwnd: int):
        if self._idx >= len(self._frames):
            self._on_exhausted()
            return self._frames[-1], 0
        frame = self._frames[self._idx]
        self._idx += 1
        return frame, 0

    def close(self) -> None:
        self.closed = True


def _make_blank_frame(w: int = 3840, h: int = 1600) -> np.ndarray:
    return np.zeros((h, w, 3), dtype=np.uint8)


def _paste_region(canvas: np.ndarray, reg: Region, img: np.ndarray) -> None:
    resized = cv2.resize(img, (reg.w, reg.h)) if (img.shape[1], img.shape[0]) != (reg.w, reg.h) else img
    canvas[reg.y : reg.y + reg.h, reg.x : reg.x + reg.w] = resized


def test_fishing_engine_full_cycle_and_cleanup():
    settings = load_yuiki_settings()
    config = FisherConfig(
        wake_window=True,
        catch_threshold_pct=55,
        dismiss_fallback_seconds=3.5,
        max_fps=60,
        auto_detect_regions=False,
    )
    clock = _FakeClock()
    fake_input = _FakeInput()
    win = WindowInfo(1, 100, "HTGame.exe", "NTE", 0, 0, 3840, 1600, False)

    bite_img = cv2.imread(str(APPDATA_YUIKI / "captures" / "bite.png"))
    mg_img = cv2.imread(str(APPDATA_YUIKI / "captures" / "minigame.png"))
    catch_gray = cv2.imread(settings.catch_template_path, cv2.IMREAD_GRAYSCALE)
    catch_bgr = cv2.cvtColor(catch_gray, cv2.COLOR_GRAY2BGR)

    # Frame with yellow LEFT of green -> steers 'right'
    f_mg_left = _make_blank_frame()
    _paste_region(f_mg_left, settings.minigame, mg_img)

    # Frame with yellow RIGHT of green -> steers 'left'
    f_mg_right = _make_blank_frame()
    _paste_region(f_mg_right, settings.minigame, cv2.flip(mg_img, 1))

    # Frame with bite active (after 0.8s ignore window)
    f_bite = _make_blank_frame()
    _paste_region(f_bite, settings.bite, bite_img)

    # Blank frame for idle / minigame exit
    f_idle = _make_blank_frame()

    # Frame with catch template visible
    f_catch = _make_blank_frame()
    _paste_region(f_catch, settings.catch, catch_bgr)

    # Build deterministic sequence:
    # 1..20 idle (~1s so past 0.8s cast ignore window), then bite, then minigame left, right, 5x exit, then catch, then enough frames to trigger dismiss+transition
    sequence: list[np.ndarray] = (
        [f_idle] * 20
        + [f_bite]
        + [f_mg_left, f_mg_left, f_mg_right]
        + [f_idle] * 5
        + [f_catch] * 10
        + [f_idle] * 60
    )

    engine: FishingEngine | None = None

    def stop_engine() -> None:
        assert engine is not None
        engine.request_stop()

    capturer = _SequenceCapturer(sequence, stop_engine)
    logs: list[str] = []
    engine = FishingEngine(
        settings=settings,
        config=config,
        hwnd=1,
        on_log=logs.append,
        capturer=capturer,
        input_ctrl=fake_input,
        window_info_fn=lambda _h: win,
        clock_fn=clock.now,
        sleep_fn=clock.sleep,
    )
    engine.run()

    assert engine.fish_caught == 1
    assert fake_input.taps.count(VK_F) >= 4  # initial cast + hook + dismiss catch + re-cast
    assert "right" in fake_input.steers
    assert "left" in fake_input.steers
    assert fake_input.clicks == []
    assert fake_input.current_steer == "none"
    assert fake_input.release_count >= 2


def test_fishing_engine_stuck_recovery():
    settings = load_yuiki_settings()
    config = FisherConfig(
        wake_window=True,
        catch_threshold_pct=55,
        dismiss_fallback_seconds=3.5,
        max_fps=60,
        auto_detect_regions=False,
    )
    clock = _FakeClock()
    fake_input = _FakeInput()
    win = WindowInfo(1, 100, "HTGame.exe", "NTE", 0, 0, 3840, 1600, False)

    f_idle = _make_blank_frame()
    # Enough frames at ~0.05s each to exceed stuck_timeout=60s (~1300 frames)
    sequence = [f_idle] * 1300
    engine: FishingEngine | None = None

    def stop_engine() -> None:
        assert engine is not None
        engine.request_stop()

    capturer = _SequenceCapturer(sequence, stop_engine)
    engine = FishingEngine(
        settings=settings,
        config=config,
        hwnd=1,
        capturer=capturer,
        input_ctrl=fake_input,
        window_info_fn=lambda _h: win,
        clock_fn=clock.now,
        sleep_fn=clock.sleep,
    )
    engine.run()

    expected_cx, expected_cy = safe_click_center(settings.safe_click_spot, 0, 0, 3840, 1600)
    assert (expected_cx, expected_cy) in fake_input.clicks
    assert fake_input.taps.count(VK_F) >= 2  # initial cast + re-cast after stuck recovery
    assert fake_input.current_steer == "none"
