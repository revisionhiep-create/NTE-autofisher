"""Tests for OCR-driven Auto-Sell, City Stamina parsing, and Double Stamina Week."""

from __future__ import annotations

from pathlib import Path
import cv2
import numpy as np

from nte_gamepad_fisher.auto_seller import (
    SellResult,
    StaminaReading,
    VK_ESCAPE,
    compute_fish_hold_tab_point,
    compute_next_sell_target,
    find_ocr_button,
    has_fish_selected,
    parse_city_stamina,
    peek_city_stamina,
    run_auto_sell,
)
from nte_gamepad_fisher.fishing_engine import FishingEngine, VK_F
from nte_gamepad_fisher.ocr_helper import OcrLine, run_ocr
from nte_gamepad_fisher.settings_loader import (
    FisherConfig,
    load_fisher_config,
    load_yuiki_settings,
    save_fisher_config,
)
from nte_gamepad_fisher.vision import compute_auto_layout
from nte_gamepad_fisher.window_capture import WindowInfo

SELL_CAPTURES = Path(__file__).resolve().parent.parent / "sell_captures"
APPDATA_YUIKI = Path.home() / "AppData" / "Roaming" / "Yuiki FQOL"


def _line(text: str, nx: float, ny: float, w: int = 1280, h: int = 720, conf: float = 0.99) -> OcrLine:
    cx = nx * w
    cy = ny * h
    return OcrLine(
        text=text,
        confidence=conf,
        box=((cx - 10, cy - 10), (cx + 10, cy - 10), (cx + 10, cy + 10), (cx - 10, cy + 10)),
        center_x=cx,
        center_y=cy,
    )


def test_parse_city_stamina_on_real_captures():
    for fname in ("sell_screen_20261229_104654.png", "sell_screen_20261229_105552.png"):
        img = cv2.imread(str(SELL_CAPTURES / fname))
        assert img is not None, f"Missing capture {fname}"
        h, w = img.shape[:2]
        lines = run_ocr(img, max_width=1400)
        stamina = parse_city_stamina(lines, w, h)
        assert stamina == StaminaReading(670, 700), f"{fname} parsed stamina={stamina}"


def test_find_sell_buttons_on_real_fish_hold_capture():
    img = cv2.imread(str(SELL_CAPTURES / "sell_screen_20261229_105552.png"))
    assert img is not None
    h, w = img.shape[:2]
    lines = run_ocr(img, max_width=1400)

    assert find_ocr_button(lines, ("fish hold",), w, h, region_norm=(0.08, 0.16, 0.45, 0.34)) is not None
    assert has_fish_selected(lines, w, h) is True

    sell_btn = find_ocr_button(lines, ("sell",), w, h, region_norm=(0.65, 0.80, 0.96, 0.96), exact=True)
    assert sell_btn is not None
    assert 0.75 <= (sell_btn.center_x / w) <= 0.90
    assert 0.84 <= (sell_btn.center_y / h) <= 0.94
    assert sell_btn.text.strip().lower() == "sell"

    qs_btn = find_ocr_button(
        lines, ("quick sell", "quicksell"), w, h, region_norm=(0.42, 0.80, 0.70, 0.96), exact=False
    )
    assert qs_btn is not None
    assert 0.48 <= (qs_btn.center_x / w) <= 0.65
    assert 0.84 <= (qs_btn.center_y / h) <= 0.94


def test_quick_sell_bulk_handles_confirm_and_dismiss():
    states = [
        _fish_hold_lines(634, "Fish A") + [_line("QUICKSELL", 0.553, 0.896)],
        [_line("Confirm", 0.50, 0.65)],
        [_line("Press empty area to close", 0.50, 0.90)],
        _fish_hold_lines(334, "Fish B") + [_line("QUICKSELL", 0.553, 0.896)],
        [],  # after Esc
    ]
    idx = [0]

    def ocr_fn(_img):
        res = states[min(idx[0], len(states) - 1)]
        idx[0] += 1
        return res

    inp = _DummyInput()
    res = run_auto_sell(
        hwnd=1,
        capturer=_DummyCapturer(),
        input_ctrl=inp,
        use_city_stamina=True,
        use_quick_sell=True,
        ocr_fn=ocr_fn,
        sleep_fn=lambda _s: None,
    )
    assert res.reason == "quick_sell_complete"
    assert res.stamina_spent == 300
    assert res.stamina_after == StaminaReading(334, 700)
    assert VK_ESCAPE in inp.taps


def test_quick_sell_waits_for_delayed_reward_popup_reads_new_stamina_and_closes_menu():
    states = [
        _fish_hold_lines(628, "Fish A") + [_line("QUICKSELL", 0.553, 0.896)],  # initial Fish Hold
        [_line("Confirm", 0.61, 0.67)],  # Quick Sell Confirm modal
        [],  # transient animation frame right after Confirm
        [_line("Press empty area to close", 0.50, 0.90)],  # delayed reward overlay
        [_line("Fish Hold", 0.18, 0.25), _line("610/700", 0.84, 0.05)],  # back on Fish Hold (updated stamina!)
        [_line("Fish Hold", 0.18, 0.25), _line("610/700", 0.84, 0.05)],  # _close_menu sees Fish Hold -> Esc
        [],  # closed cleanly!
    ]
    idx = [0]

    def ocr_fn(_img):
        res = states[min(idx[0], len(states) - 1)]
        idx[0] += 1
        return res

    inp = _DummyInput()
    res = run_auto_sell(
        hwnd=1,
        capturer=_DummyCapturer(),
        input_ctrl=inp,
        use_city_stamina=True,
        use_quick_sell=True,
        ocr_fn=ocr_fn,
        sleep_fn=lambda _s: None,
    )
    assert res.reason == "quick_sell_complete"
    assert res.stamina_before == StaminaReading(628, 700)
    assert res.stamina_after == StaminaReading(610, 700)
    assert res.stamina_spent == 18
    # Dismissed reward popup at safe corner (3% x 5% of 1280x720 = 38, 36)
    assert (38, 36) in inp.clicks
    assert VK_ESCAPE in inp.taps


def test_peek_city_stamina_reads_and_closes():
    states = [
        [],
        [_line("Fish Market", 0.22, 0.25), _line("634/700", 0.84, 0.05)],
        [],
    ]
    idx = [0]

    def ocr_fn(_img):
        res = states[min(idx[0], len(states) - 1)]
        idx[0] += 1
        return res

    inp = _DummyInput()
    stamina = peek_city_stamina(
        hwnd=1,
        capturer=_DummyCapturer(),
        input_ctrl=inp,
        store_open_key="Q",
        ocr_fn=ocr_fn,
        sleep_fn=lambda _s: None,
    )
    assert stamina == StaminaReading(634, 700)
    assert ord("Q") in inp.taps
    assert VK_ESCAPE in inp.taps


def test_compute_next_sell_target_adapts_near_zero():
    assert compute_next_sell_target(50, 634, 6.0, False) == 50
    assert compute_next_sell_target(50, 34, 6.0, False) == 6
    assert compute_next_sell_target(50, 34, None, False) == 50
    assert compute_next_sell_target(50, 0, 6.0, False) == 50


class _DummyCapturer:
    def __init__(self, w: int = 1280, h: int = 720) -> None:
        self.frame = np.zeros((h, w, 3), dtype=np.uint8)

    def capture(self, _hwnd: int):
        return self.frame, 0

    def close(self) -> None:
        pass


class _DummyInput:
    def __init__(self) -> None:
        self.taps: list[int] = []
        self.clicks: list[tuple[int, int]] = []

    def tap_key(self, vk: int, hold_seconds: float = 0.08) -> bool:
        self.taps.append(vk)
        return True

    def click_client(self, x: int, y: int, hold_seconds: float = 0.05) -> bool:
        self.clicks.append((x, y))
        return True

    def release_all(self) -> None:
        pass


def _fish_hold_lines(stamina_cur: int, fish_name: str = "Red Cap") -> list[OcrLine]:
    return [
        _line("Fish Hold", 0.18, 0.25),
        _line(f"{stamina_cur}/700", 0.84, 0.05),
        _line(fish_name, 0.72, 0.26),
        _line("Selling Price: 10", 0.82, 0.74),
        _line("Sell", 0.82, 0.89),
    ]


def test_auto_sell_drains_city_stamina_1x_and_2x():
    # 1x mode starting from closed menu -> opens Q -> Fish Market -> Fish Hold tab -> sells 3 -> 0 -> Esc
    states_1x = [
        [],  # closed
        [_line("Fish Market", 0.22, 0.25), _line("3/700", 0.84, 0.05)],  # after Q
        _fish_hold_lines(3, "Fish A"),  # after clicking Fish Hold tab
        _fish_hold_lines(2, "Fish B"),
        _fish_hold_lines(1, "Fish C"),
        _fish_hold_lines(0, "Fish D"),
        [],  # after Esc
    ]
    idx_1x = [0]

    def ocr_1x(_img):
        res = states_1x[min(idx_1x[0], len(states_1x) - 1)]
        idx_1x[0] += 1
        return res

    inp1 = _DummyInput()
    res1 = run_auto_sell(
        hwnd=1,
        capturer=_DummyCapturer(),
        input_ctrl=inp1,
        use_city_stamina=True,
        double_stamina_week=False,
        store_open_key="Q",
        use_quick_sell=False,
        ocr_fn=ocr_1x,
        sleep_fn=lambda _s: None,
    )
    assert res1.fish_sold == 3
    assert res1.stamina_depleted is True
    assert res1.reason == "city_stamina_depleted"
    assert ord("Q") in inp1.taps
    assert compute_fish_hold_tab_point(1280, 720) in inp1.clicks
    assert VK_ESCAPE in inp1.taps

    # 2x Double Stamina mode with a Confirm popup on first sell: 4/700 -> 2/700 -> 0/700
    states_2x = [
        _fish_hold_lines(4, "Fish A"),  # already open on Fish Hold
        [_line("Confirm", 0.50, 0.65)],  # confirm popup after clicking Sell
        _fish_hold_lines(2, "Fish B"),  # after confirming first sell
        _fish_hold_lines(0, "Fish C"),  # after second sell
        [],  # after Esc
    ]
    idx_2x = [0]

    def ocr_2x(_img):
        res = states_2x[min(idx_2x[0], len(states_2x) - 1)]
        idx_2x[0] += 1
        return res

    inp2 = _DummyInput()
    res2 = run_auto_sell(
        hwnd=1,
        capturer=_DummyCapturer(),
        input_ctrl=inp2,
        use_city_stamina=True,
        double_stamina_week=True,
        store_open_key="R",
        use_quick_sell=False,
        ocr_fn=ocr_2x,
        sleep_fn=lambda _s: None,
    )
    assert res2.fish_sold == 2
    assert res2.stamina_depleted is True
    assert res2.reason == "city_stamina_depleted"
    assert VK_ESCAPE in inp2.taps


def test_auto_sell_no_change_guard_stops_safely():
    same_lines = _fish_hold_lines(100, "Locked Fish")
    inp = _DummyInput()
    res = run_auto_sell(
        hwnd=1,
        capturer=_DummyCapturer(),
        input_ctrl=inp,
        use_city_stamina=True,
        use_quick_sell=False,
        ocr_fn=lambda _img: same_lines,
        sleep_fn=lambda _s: None,
    )
    assert res.fish_sold == 0
    assert res.stamina_depleted is False
    assert res.reason == "no_change_detected"
    assert VK_ESCAPE in inp.taps


def test_auto_sell_survives_transient_animation_frame():
    states = [
        _fish_hold_lines(10, "Fish A"),  # initial Fish Hold
        [_line("Fish Hold", 0.18, 0.25), _line("9/700", 0.84, 0.05)],  # transient animation: no Sell btn yet
        _fish_hold_lines(9, "Fish B"),  # re-scan recovers and sells Fish B!
        _fish_hold_lines(8, "Fish C"),  # after selling Fish B
        [],  # empty after Fish C -> re-scan
        [],  # still empty -> fish_hold_empty
        [],  # after Esc
    ]
    idx = [0]

    def ocr_fn(_img):
        res = states[min(idx[0], len(states) - 1)]
        idx[0] += 1
        return res

    inp = _DummyInput()
    res = run_auto_sell(
        hwnd=1,
        capturer=_DummyCapturer(),
        input_ctrl=inp,
        use_city_stamina=True,
        use_quick_sell=False,
        max_fish_per_trip=5,
        ocr_fn=ocr_fn,
        sleep_fn=lambda _s: None,
    )
    assert res.fish_sold == 3
    assert res.reason == "fish_hold_empty"
    assert VK_ESCAPE in inp.taps


def test_fisher_config_auto_sell_roundtrip(tmp_path):
    cfg_path = tmp_path / "fisher_config.json"
    cfg = FisherConfig(
        auto_sell_enabled=True,
        sell_every_n_fish=12,
        sell_for_city_stamina=True,
        double_stamina_week=True,
        store_open_key="R",
    )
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


class _EngineFakeInput:
    def __init__(self) -> None:
        self.wake_window = True
        self.cursor_assist = True
        self.current_steer = "none"
        self.taps: list[int] = []
        self.clicks: list[tuple[int, int]] = []
        self.release_count = 0

    def tap_key(self, vk: int, hold_seconds: float = 0.08) -> bool:
        self.taps.append(vk)
        return True

    def set_steer(self, direction: str) -> None:
        self.current_steer = direction

    def click_client(self, x: int, y: int, hold_seconds: float = 0.05) -> bool:
        self.clicks.append((x, y))
        return True

    def release_all(self) -> None:
        self.current_steer = "none"
        self.release_count += 1


class _SeqCapturer:
    def __init__(self, frames: list[np.ndarray]) -> None:
        self._frames = frames
        self._idx = 0

    def capture(self, _hwnd: int):
        frame = self._frames[min(self._idx, len(self._frames) - 1)]
        self._idx += 1
        return frame, 0

    def close(self) -> None:
        pass


def test_fishing_engine_auto_sell_stops_when_stamina_depleted():
    settings = load_yuiki_settings()
    config = FisherConfig(
        auto_detect_regions=True,
        dismiss_fallback_seconds=1.0,
        auto_sell_enabled=True,
        sell_every_n_fish=1,
        sell_for_city_stamina=True,
        double_stamina_week=True,
        peek_stamina_on_start=False,
    )
    w, h = 1920, 1080
    layout = compute_auto_layout(w, h)
    hs = layout.height_scale
    mg_raw = cv2.imread(str(APPDATA_YUIKI / "captures" / "minigame.png"))
    mg_s = cv2.resize(mg_raw, (int(round(mg_raw.shape[1] * hs)), int(round(mg_raw.shape[0] * hs))))
    f_idle = np.zeros((h, w, 3), dtype=np.uint8)
    f_mg = f_idle.copy()
    mx, my = (w - mg_s.shape[1]) // 2, layout.minigame[1] + 40
    f_mg[my : my + mg_s.shape[0], mx : mx + mg_s.shape[1]] = mg_s

    sequence = [f_mg, f_mg] + [f_idle] * 80
    sell_calls: list[dict] = []

    def stub_sell(**kwargs):
        sell_calls.append(kwargs)
        return SellResult(
            fish_sold=1,
            stamina_before=StaminaReading(2, 700),
            stamina_after=StaminaReading(0, 700),
            stamina_depleted=True,
            reason="city_stamina_depleted",
        )

    clock = _FakeClock()
    fake_input = _EngineFakeInput()
    win = WindowInfo(1, 100, "HTGame.exe", "NTE", 0, 0, w, h, False)
    engine = FishingEngine(
        settings=settings,
        config=config,
        hwnd=1,
        capturer=_SeqCapturer(sequence),
        input_ctrl=fake_input,
        window_info_fn=lambda _h: win,
        ocr_fn=lambda _img: (False, "", 0.0),
        sell_fn=stub_sell,
        clock_fn=clock.now,
        sleep_fn=clock.sleep,
    )
    engine.run()

    assert engine.fish_caught == 1
    assert len(sell_calls) == 1
    assert sell_calls[0]["double_stamina_week"] is True
    assert fake_input.taps.count(VK_F) == 1  # only initial cast — stopped instead of re-casting!


def test_fishing_engine_stops_immediately_when_peeked_stamina_is_zero():
    settings = load_yuiki_settings()
    config = FisherConfig(
        auto_detect_regions=True,
        auto_sell_enabled=True,
        sell_for_city_stamina=True,
        peek_stamina_on_start=True,
    )
    clock = _FakeClock()
    fake_input = _EngineFakeInput()
    win = WindowInfo(1, 100, "HTGame.exe", "NTE", 0, 0, 1280, 720, False)
    engine = FishingEngine(
        settings=settings,
        config=config,
        hwnd=1,
        capturer=_SeqCapturer([np.zeros((720, 1280, 3), dtype=np.uint8)]),
        input_ctrl=fake_input,
        window_info_fn=lambda _h: win,
        ocr_fn=lambda _img: (False, "", 0.0),
        peek_fn=lambda **_kw: StaminaReading(0, 700),
        clock_fn=clock.now,
        sleep_fn=clock.sleep,
    )
    engine.run()

    assert engine.fish_caught == 0
    assert fake_input.taps == []


def test_auto_sell_and_peek_never_press_escape_when_menu_fails_to_open():
    inp_sell = _DummyInput()
    res = run_auto_sell(
        hwnd=1,
        capturer=_DummyCapturer(),
        input_ctrl=inp_sell,
        use_city_stamina=True,
        store_open_key="Q",
        use_quick_sell=True,
        ocr_fn=lambda _img: [],
        sleep_fn=lambda _s: None,
    )
    assert res.reason == "fish_hold_not_found"
    assert inp_sell.taps.count(ord("Q")) == 2
    assert VK_ESCAPE not in inp_sell.taps
    assert inp_sell.clicks == []

    inp_peek = _DummyInput()
    st = peek_city_stamina(
        hwnd=1,
        capturer=_DummyCapturer(),
        input_ctrl=inp_peek,
        store_open_key="Q",
        ocr_fn=lambda _img: [],
        sleep_fn=lambda _s: None,
    )
    assert st is None
    assert VK_ESCAPE not in inp_peek.taps
    assert inp_peek.clicks == []
