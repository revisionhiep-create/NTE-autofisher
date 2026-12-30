"""OCR-driven Fish Hold auto-seller with City Stamina and Double Stamina Week support."""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import re
import threading
import time
from typing import Callable, Iterable

import cv2
import numpy as np

from nte_gamepad_fisher.ocr_helper import OcrLine, is_catch_dismiss_text, run_ocr
from nte_gamepad_fisher.vision import compute_auto_layout, detect_catch_scaled

VK_ESCAPE = 0x1B

_STAMINA_RE = re.compile(r"\b(\d{1,4})\s*/\s*(\d{2,4})\b")
_BUNDLED_CATCH_TEMPLATE_PATH = Path(__file__).resolve().parent / "assets" / "catch_prompt.png"
_cached_catch_template: np.ndarray | None = None
_catch_template_loaded = False


def _get_catch_template() -> np.ndarray | None:
    global _cached_catch_template, _catch_template_loaded
    if not _catch_template_loaded:
        _catch_template_loaded = True
        if _BUNDLED_CATCH_TEMPLATE_PATH.is_file():
            _cached_catch_template = cv2.imread(
                str(_BUNDLED_CATCH_TEMPLATE_PATH), cv2.IMREAD_GRAYSCALE
            )
    return _cached_catch_template


def _has_dismiss_overlay(
    frame: np.ndarray | None,
    lines: Iterable[OcrLine],
    w: int,
    h: int,
) -> bool:
    if any(is_catch_dismiss_text(ln.text) for ln in lines):
        return True
    tmpl = _get_catch_template()
    if frame is not None and frame.size > 0 and tmpl is not None:
        layout = compute_auto_layout(w, h)
        x1, y1, x2, y2 = layout.catch
        crop = frame[y1:y2, x1:x2]
        if crop.size > 0:
            score = detect_catch_scaled(crop, tmpl, height_scale=layout.height_scale)
            if score >= 55.0:
                return True
    return False


@dataclass(frozen=True)
class StaminaReading:
    current: int
    maximum: int


@dataclass(frozen=True)
class SellResult:
    fish_sold: int
    stamina_before: StaminaReading | None
    stamina_after: StaminaReading | None
    stamina_depleted: bool
    reason: str
    stamina_spent: int = 0


def compute_next_sell_target(
    sell_every_n_fish: int,
    remaining_stamina: int | None,
    observed_stamina_per_fish: float | None,
    double_stamina_week: bool = False,
) -> int:
    """Compute how many fish to catch before the next sell trip.

    Uses sell_every_n_fish (default 50) until an actual stamina-per-fish rate
    is observed, then shrinks the final batch so it doesn't over-fish near 0.
    """
    base = max(1, int(sell_every_n_fish))
    if remaining_stamina is None or remaining_stamina <= 0:
        return base
    if observed_stamina_per_fish is not None and observed_stamina_per_fish > 0:
        needed = math.ceil(float(remaining_stamina) / float(observed_stamina_per_fish))
        return max(1, min(base, needed))
    return base


def game_content_rect_16_9(win_w: int, win_h: int) -> tuple[int, int, int, int]:
    """Return centered 16:9 UI rectangle (left, top, content_w, content_h) inside any window."""
    w = max(1, int(win_w))
    h = max(1, int(win_h))
    base_aspect = 16.0 / 9.0
    if (w / float(h)) >= base_aspect:
        content_h = h
        content_w = min(w, int(round(content_h * base_aspect)))
        left = (w - content_w) // 2
        return (left, 0, content_w, content_h)
    content_w = w
    content_h = min(h, int(round(content_w / base_aspect)))
    top = (h - content_h) // 2
    return (0, top, content_w, content_h)


def compute_fish_hold_tab_point(win_w: int, win_h: int) -> tuple[int, int]:
    """Return client (x, y) of the 2nd sidebar tab (Fish Hold cube icon)."""
    left, top, cw, ch = game_content_rect_16_9(win_w, win_h)
    return (left + int(round(cw * 0.072)), top + int(round(ch * 0.382)))


def compute_close_menu_point(win_w: int, win_h: int) -> tuple[int, int]:
    """Return client (x, y) of the top-right X button on the Fishing Master menu."""
    return (int(round(max(1, win_w) * 0.955)), int(round(max(1, win_h) * 0.058)))


def _normalize_text(text: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", str(text).lower()).strip()


def parse_city_stamina(
    lines: Iterable[OcrLine],
    img_w: int,
    img_h: int,
) -> StaminaReading | None:
    """Parse City Stamina (e.g. '670/700') from the top-right HUD band."""
    if img_w <= 0 or img_h <= 0:
        return None
    for line in lines:
        if line.center_x < (img_w * 0.70) or line.center_y > (img_h * 0.14):
            continue
        match = _STAMINA_RE.search(line.text)
        if not match:
            continue
        current = int(match.group(1))
        maximum = int(match.group(2))
        if maximum >= 50 and 0 <= current <= maximum * 2:
            return StaminaReading(current=current, maximum=maximum)
    return None


def find_ocr_button(
    lines: Iterable[OcrLine],
    targets: Iterable[str],
    img_w: int,
    img_h: int,
    region_norm: tuple[float, float, float, float] | None = None,
    exact: bool = False,
) -> OcrLine | None:
    """Find the first OCR line matching target phrases inside an optional normalized box."""
    norm_targets = [_normalize_text(t) for t in targets if _normalize_text(t)]
    if not norm_targets or img_w <= 0 or img_h <= 0:
        return None

    for line in lines:
        nx = line.center_x / float(img_w)
        ny = line.center_y / float(img_h)
        if region_norm is not None:
            x1, y1, x2, y2 = region_norm
            if not (x1 <= nx <= x2 and y1 <= ny <= y2):
                continue
        norm = _normalize_text(line.text)
        if not norm:
            continue
        if exact:
            if norm in norm_targets:
                return line
        else:
            if any(t in norm for t in norm_targets):
                return line
    return None


def has_fish_selected(lines: Iterable[OcrLine], img_w: int, img_h: int) -> bool:
    """Return True if the Fish Hold right detail pane shows a selected fish."""
    return (
        find_ocr_button(
            lines,
            ("selling price", "survives for"),
            img_w,
            img_h,
            region_norm=(0.60, 0.18, 0.98, 0.85),
            exact=False,
        )
        is not None
    )


def _is_fish_hold_open(lines: list[OcrLine], img_w: int, img_h: int) -> bool:
    return (
        find_ocr_button(lines, ("fish hold",), img_w, img_h, region_norm=(0.08, 0.16, 0.45, 0.34))
        is not None
    )


def _is_fish_market_open(lines: list[OcrLine], img_w: int, img_h: int) -> bool:
    return (
        find_ocr_button(lines, ("fish market",), img_w, img_h, region_norm=(0.08, 0.16, 0.50, 0.34))
        is not None
    )


def _right_pane_signature(lines: Iterable[OcrLine], img_w: int) -> str:
    return "|".join(
        _normalize_text(ln.text)
        for ln in lines
        if ln.center_x >= img_w * 0.60 and _normalize_text(ln.text)
    )


def _sleep_interruptible(
    seconds: float,
    stop_event: threading.Event | None,
    sleep_fn: Callable[[float], None],
) -> bool:
    if stop_event is None:
        sleep_fn(max(0.0, seconds))
        return False
    remaining = max(0.0, seconds)
    while remaining > 0:
        if stop_event.is_set():
            return True
        step = min(0.05, remaining)
        sleep_fn(step)
        remaining -= step
    return stop_event.is_set()


def peek_city_stamina(
    hwnd: int,
    capturer,
    input_ctrl,
    store_open_key: str = "Q",
    stop_event: threading.Event | None = None,
    on_log: Callable[[str], None] | None = None,
    ocr_fn: Callable[[np.ndarray], list[OcrLine]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> StaminaReading | None:
    """Briefly open the fishing menu, read City Stamina via OCR, and close it."""
    log = on_log or (lambda _msg: None)
    ocr_runner = ocr_fn if ocr_fn is not None else (lambda img: run_ocr(img, max_width=1400))
    open_key = str(store_open_key or "Q").strip().upper()
    if open_key not in ("Q", "R"):
        open_key = "Q"

    def _scan() -> tuple[int, int, list[OcrLine]] | None:
        frame, _err = capturer.capture(hwnd)
        if frame is None or frame.size == 0:
            return None
        h, w = frame.shape[:2]
        return w, h, ocr_runner(frame)

    def _close_menu() -> None:
        input_ctrl.tap_key(VK_ESCAPE, hold_seconds=0.10)
        sleep_fn(0.55)
        check = _scan()
        if check is None:
            return
        cw, ch, clines = check
        if _is_fish_hold_open(clines, cw, ch) or _is_fish_market_open(clines, cw, ch):
            cx, cy = compute_close_menu_point(cw, ch)
            input_ctrl.click_client(cx, cy)
            sleep_fn(0.45)

    scan = _scan()
    if scan is None:
        return None
    w, h, lines = scan
    opened = False
    try:
        if not _is_fish_hold_open(lines, w, h) and not _is_fish_market_open(lines, w, h):
            log(f"Checking City Stamina ({open_key})...")
            input_ctrl.tap_key(ord(open_key), hold_seconds=0.10)
            if _sleep_interruptible(0.85, stop_event, sleep_fn):
                check = _scan()
                if check is not None and (
                    _is_fish_hold_open(check[2], check[0], check[1])
                    or _is_fish_market_open(check[2], check[0], check[1])
                ):
                    opened = True
                return None
            scan = _scan()
            if scan is None:
                return None
            w, h, lines = scan
            if _is_fish_hold_open(lines, w, h) or _is_fish_market_open(lines, w, h):
                opened = True
            else:
                return None

        return parse_city_stamina(lines, w, h)
    finally:
        if opened:
            _close_menu()


def run_auto_sell(
    hwnd: int,
    capturer,
    input_ctrl,
    use_city_stamina: bool = True,
    double_stamina_week: bool = False,
    store_open_key: str = "Q",
    use_quick_sell: bool = True,
    max_fish_per_trip: int = 100,
    stop_event: threading.Event | None = None,
    on_log: Callable[[str], None] | None = None,
    ocr_fn: Callable[[np.ndarray], list[OcrLine]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> SellResult:
    """Open Fish Hold, sell fish (optionally draining City Stamina), and close the menu."""
    log = on_log or (lambda _msg: None)
    ocr_runner = ocr_fn if ocr_fn is not None else (lambda img: run_ocr(img, max_width=1400))
    open_key = str(store_open_key or "Q").strip().upper()
    if open_key not in ("Q", "R"):
        open_key = "Q"

    def _scan_with_frame() -> tuple[np.ndarray, int, int, list[OcrLine]] | None:
        frame, _err = capturer.capture(hwnd)
        if frame is None or frame.size == 0:
            return None
        h, w = frame.shape[:2]
        return frame, w, h, ocr_runner(frame)

    def _scan() -> tuple[int, int, list[OcrLine]] | None:
        res = _scan_with_frame()
        if res is None:
            return None
        _frame, w, h, lines = res
        return w, h, lines

    def _close_menu(last_frame=None, last_w=0, last_h=0, last_lines=None) -> None:
        if last_lines is not None and _has_dismiss_overlay(last_frame, last_lines, last_w, last_h):
            sx, sy = int(round(last_w * 0.03)), int(round(last_h * 0.05))
            log(f"Dismissing overlay before closing menu -> click ({sx}, {sy})")
            input_ctrl.click_client(sx, sy)
            sleep_fn(0.6)
        input_ctrl.tap_key(VK_ESCAPE, hold_seconds=0.10)
        sleep_fn(0.6)

        for _attempt in range(2):
            res = _scan_with_frame()
            if res is None:
                return
            cframe, cw, ch, clines = res
            if _has_dismiss_overlay(cframe, clines, cw, ch):
                sx, sy = int(round(cw * 0.03)), int(round(ch * 0.05))
                log(f"Dismissing overlay before closing menu -> click ({sx}, {sy})")
                input_ctrl.click_client(sx, sy)
                sleep_fn(0.6)
                continue
            if _is_fish_hold_open(clines, cw, ch) or _is_fish_market_open(clines, cw, ch):
                cx, cy = compute_close_menu_point(cw, ch)
                log(f"Menu still open -> clicking X ({cx}, {cy})")
                input_ctrl.click_client(cx, cy)
                sleep_fn(0.6)
                continue
            break

    scan = _scan()
    if scan is None:
        log("Auto-sell failed: could not capture NTE window.")
        return SellResult(0, None, None, False, "capture_failed")

    w, h, lines = scan
    opened_menu = False
    if not _is_fish_hold_open(lines, w, h) and not _is_fish_market_open(lines, w, h):
        for attempt in range(2):
            if attempt == 0:
                log(f"Opening fishing menu ({open_key})...")
            else:
                log(f"Retrying fishing menu ({open_key})...")
            input_ctrl.tap_key(ord(open_key), hold_seconds=0.10)
            if _sleep_interruptible(0.9, stop_event, sleep_fn):
                return SellResult(0, None, None, False, "stopped")
            scan = _scan()
            if scan is None:
                return SellResult(0, None, None, False, "capture_failed")
            w, h, lines = scan
            if _is_fish_hold_open(lines, w, h) or _is_fish_market_open(lines, w, h):
                opened_menu = True
                break
            if attempt == 0 and _sleep_interruptible(0.5, stop_event, sleep_fn):
                return SellResult(0, None, None, False, "stopped")

    if _is_fish_market_open(lines, w, h) and not _is_fish_hold_open(lines, w, h):
        tx, ty = compute_fish_hold_tab_point(w, h)
        log(f"Switching from Fish Market to Fish Hold tab ({tx}, {ty})...")
        input_ctrl.click_client(tx, ty)
        opened_menu = True
        if _sleep_interruptible(0.7, stop_event, sleep_fn):
            _close_menu()
            return SellResult(0, None, None, False, "stopped")
        scan = _scan()
        if scan is None:
            _close_menu()
            return SellResult(0, None, None, False, "capture_failed")
        w, h, lines = scan

    if not _is_fish_hold_open(lines, w, h):
        log("Could not open Fish Hold screen. Make sure you are standing at a fishing spot.")
        # Never press Esc when no menu is open — Esc exits NTE's fishing pose!
        if opened_menu and _is_fish_market_open(lines, w, h):
            _close_menu()
        return SellResult(0, None, None, False, "fish_hold_not_found")

    stamina_before = parse_city_stamina(lines, w, h)
    stamina_now = stamina_before
    fish_sold = 0
    stamina_depleted = False
    reason = "limit_reached"
    no_change_streak = 0
    empty_retry_done = False

    per_fish = 2 if double_stamina_week else 1
    if stamina_before is not None:
        est_fish = math.ceil(stamina_before.current / per_fish) if stamina_before.current > 0 else 0
        mode = "2x Double Stamina" if double_stamina_week else "1x normal"
        log(
            f"City Stamina: {stamina_before.current}/{stamina_before.maximum} "
            f"(~{est_fish} fish to drain at {mode})"
        )
    else:
        log("City Stamina readout not detected; selling available unlocked fish.")

    try:
        if use_city_stamina and stamina_before is not None and stamina_before.current <= 0:
            stamina_depleted = True
            reason = "city_stamina_already_zero"
            return SellResult(0, stamina_before, stamina_before, True, reason, stamina_spent=0)

        # Fast bulk path: QUICK SELL sells unlocked fish all at once when available.
        if use_quick_sell and has_fish_selected(lines, w, h):
            qs_btn = find_ocr_button(
                lines,
                ("quick sell", "quicksell"),
                w,
                h,
                region_norm=(0.42, 0.80, 0.70, 0.96),
                exact=False,
            )
            if qs_btn is not None:
                prev_sig = _right_pane_signature(lines, w)
                log("Clicking QUICK SELL...")
                input_ctrl.click_client(int(round(qs_btn.center_x)), int(round(qs_btn.center_y)))
                if _sleep_interruptible(0.6, stop_event, sleep_fn):
                    return SellResult(0, stamina_before, stamina_now, False, "stopped", stamina_spent=0)
                confirmed = False
                scan_f = _scan_with_frame()
                if scan_f is not None:
                    frame, w, h, lines = scan_f
                    # Handle Confirm dialog first if shown.
                    modal_btn = find_ocr_button(
                        lines,
                        ("confirm", "ok", "yes", "sell all"),
                        w,
                        h,
                        region_norm=(0.25, 0.30, 0.88, 0.92),
                        exact=True,
                    )
                    if modal_btn is not None:
                        confirmed = True
                        log(f"Confirming Quick Sell ({modal_btn.text})...")
                        input_ctrl.click_client(
                            int(round(modal_btn.center_x)), int(round(modal_btn.center_y))
                        )
                        if _sleep_interruptible(0.65, stop_event, sleep_fn):
                            return SellResult(0, stamina_before, stamina_now, False, "stopped", stamina_spent=0)

                    # Poll up to 6 times until reward overlay is dismissed and Fish Hold returns.
                    for _ in range(6):
                        scan_f = _scan_with_frame()
                        if scan_f is None:
                            break
                        frame, w, h, lines = scan_f
                        if _has_dismiss_overlay(frame, lines, w, h):
                            sx, sy = int(round(w * 0.03)), int(round(h * 0.05))
                            log(f"Dismissing Quick Sell reward popup -> click ({sx}, {sy})")
                            input_ctrl.click_client(sx, sy)
                            if _sleep_interruptible(0.65, stop_event, sleep_fn):
                                return SellResult(0, stamina_before, stamina_now, False, "stopped", stamina_spent=0)
                            continue
                        modal_btn = find_ocr_button(
                            lines,
                            ("confirm", "ok", "yes", "sell all"),
                            w,
                            h,
                            region_norm=(0.25, 0.30, 0.88, 0.92),
                            exact=True,
                        )
                        if modal_btn is not None:
                            confirmed = True
                            log(f"Confirming Quick Sell ({modal_btn.text})...")
                            input_ctrl.click_client(
                                int(round(modal_btn.center_x)), int(round(modal_btn.center_y))
                            )
                            if _sleep_interruptible(0.6, stop_event, sleep_fn):
                                return SellResult(0, stamina_before, stamina_now, False, "stopped", stamina_spent=0)
                            continue
                        if _is_fish_hold_open(lines, w, h):
                            break
                        if _sleep_interruptible(0.6, stop_event, sleep_fn):
                            return SellResult(0, stamina_before, stamina_now, False, "stopped", stamina_spent=0)

                    stamina_now = parse_city_stamina(lines, w, h)
                    new_sig = _right_pane_signature(lines, w)
                    fish_gone = not has_fish_selected(lines, w, h)
                    delta = (
                        (stamina_before.current - stamina_now.current)
                        if (stamina_before is not None and stamina_now is not None)
                        else 0
                    )
                    if confirmed or delta > 0 or fish_gone or new_sig != prev_sig:
                        stamina_depleted = bool(
                            use_city_stamina and stamina_now is not None and stamina_now.current <= 0
                        )
                        est_sold = max(1, delta // 6) if delta > 0 else 1
                        if stamina_now is not None:
                            log(
                                f"Quick Sell complete | City Stamina: "
                                f"{stamina_now.current}/{stamina_now.maximum} (-{max(0, delta)})"
                            )
                        else:
                            log("Quick Sell complete (Fish Hold cleared).")
                        return SellResult(
                            fish_sold=est_sold,
                            stamina_before=stamina_before,
                            stamina_after=stamina_now,
                            stamina_depleted=stamina_depleted,
                            reason="city_stamina_depleted" if stamina_depleted else "quick_sell_complete",
                            stamina_spent=max(0, delta),
                        )
                    log("Quick Sell did not trigger a sale; falling back to single Sell...")

        if use_city_stamina and stamina_before is not None:
            limit = min(max_fish_per_trip, math.ceil(stamina_before.current / per_fish))
        else:
            limit = max_fish_per_trip

        while fish_sold < limit:
            if stop_event is not None and stop_event.is_set():
                reason = "stopped"
                break

            sell_btn = find_ocr_button(
                lines,
                ("sell",),
                w,
                h,
                region_norm=(0.65, 0.80, 0.96, 0.96),
                exact=True,
            )
            if sell_btn is None or not has_fish_selected(lines, w, h):
                if fish_sold >= 1 and not empty_retry_done:
                    empty_retry_done = True
                    if _sleep_interruptible(0.6, stop_event, sleep_fn):
                        reason = "stopped"
                        break
                    scan = _scan()
                    if scan is not None:
                        w, h, lines = scan
                        stamina_now = parse_city_stamina(lines, w, h)
                        continue
                reason = "fish_hold_empty"
                log("No unlocked sellable fish left in Fish Hold.")
                break
            empty_retry_done = False

            prev_stamina = stamina_now
            prev_sig = _right_pane_signature(lines, w)

            input_ctrl.click_client(int(round(sell_btn.center_x)), int(round(sell_btn.center_y)))
            if _sleep_interruptible(0.45, stop_event, sleep_fn):
                reason = "stopped"
                break

            scan = _scan()
            if scan is None:
                reason = "capture_failed"
                break
            w, h, lines = scan

            confirm_btn = find_ocr_button(
                lines,
                ("confirm", "ok", "yes"),
                w,
                h,
                region_norm=(0.25, 0.30, 0.75, 0.80),
                exact=False,
            )
            if confirm_btn is not None:
                input_ctrl.click_client(
                    int(round(confirm_btn.center_x)), int(round(confirm_btn.center_y))
                )
                if _sleep_interruptible(0.45, stop_event, sleep_fn):
                    reason = "stopped"
                    break
                scan = _scan()
                if scan is None:
                    reason = "capture_failed"
                    break
                w, h, lines = scan

            if any(is_catch_dismiss_text(ln.text) for ln in lines):
                sx, sy = int(round(w * 0.03)), int(round(h * 0.05))
                input_ctrl.click_client(sx, sy)
                if _sleep_interruptible(0.45, stop_event, sleep_fn):
                    reason = "stopped"
                    break
                scan = _scan()
                if scan is None:
                    reason = "capture_failed"
                    break
                w, h, lines = scan

            stamina_now = parse_city_stamina(lines, w, h)
            new_sig = _right_pane_signature(lines, w)
            fish_gone = not has_fish_selected(lines, w, h)

            stamina_dropped = (
                prev_stamina is not None
                and stamina_now is not None
                and stamina_now.current < prev_stamina.current
            )
            if stamina_dropped:
                delta = prev_stamina.current - stamina_now.current
                fish_sold += 1
                no_change_streak = 0
                log(
                    f"Sold fish #{fish_sold} | City Stamina: "
                    f"{stamina_now.current}/{stamina_now.maximum} (-{delta})"
                )
            elif new_sig != prev_sig or fish_gone:
                fish_sold += 1
                no_change_streak = 0
                log(f"Sold fish #{fish_sold}")
            else:
                no_change_streak += 1
                log(f"Sell click did not register ({no_change_streak}/3); retrying...")
                if no_change_streak >= 3:
                    reason = "no_change_detected"
                    log("Fish Hold did not change after 3 sell clicks (fish may be locked); stopping.")
                    break

            if use_city_stamina and stamina_now is not None and stamina_now.current <= 0:
                stamina_depleted = True
                reason = "city_stamina_depleted"
                log("City Stamina reached 0!")
                break

        spent = (
            max(0, stamina_before.current - stamina_now.current)
            if (stamina_before is not None and stamina_now is not None)
            else 0
        )
        return SellResult(
            fish_sold,
            stamina_before,
            stamina_now,
            stamina_depleted,
            reason,
            stamina_spent=spent,
        )
    finally:
        _close_menu()
