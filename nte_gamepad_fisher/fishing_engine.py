"""Background auto-fishing state machine driving PrintWindow + PostMessage."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import threading
import time
from typing import Callable

import cv2
import numpy as np

from nte_gamepad_fisher.auto_seller import (
    SellResult,
    StaminaReading,
    compute_next_sell_target,
    peek_city_stamina,
    run_auto_sell,
)
from nte_gamepad_fisher.background_input import BackgroundInputController
from nte_gamepad_fisher.ocr_helper import detect_catch_ocr
from nte_gamepad_fisher.settings_loader import (
    FisherConfig,
    Region,
    YuikiSettings,
    region_to_window_local,
)
from nte_gamepad_fisher.vision import (
    compute_auto_layout,
    compute_steering,
    detect_bite,
    detect_catch,
    detect_catch_scaled,
    detect_minigame,
    scaled_bite_threshold,
    scaled_steering_params,
)
from nte_gamepad_fisher.window_capture import (
    FastWindowCapturer,
    WindowInfo,
    get_window_info,
)

VK_F = ord("F")


@dataclass(frozen=True)
class EngineSnapshot:
    state: str
    fish_caught: int
    bite_px: int
    catch_pct: float
    green_span: tuple[int, int] | None
    yellow_x: float | None
    steer: str
    fps: float
    stamina_text: str = "—"
    next_sell_in: int | None = None


def _crop_region(
    frame: np.ndarray,
    region: Region,
    win_left: int,
    win_top: int,
) -> np.ndarray | None:
    h, w = frame.shape[:2]
    local = region_to_window_local(region, win_left, win_top, w, h)
    if local is None:
        return None
    x1, y1, x2, y2 = local
    return frame[y1:y2, x1:x2]


def _slice_box(frame: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray | None:
    h, w = frame.shape[:2]
    x1 = max(0, min(w, int(box[0])))
    y1 = max(0, min(h, int(box[1])))
    x2 = max(0, min(w, int(box[2])))
    y2 = max(0, min(h, int(box[3])))
    if x2 <= x1 or y2 <= y1:
        return None
    return frame[y1:y2, x1:x2]


def safe_click_center(
    region: Region,
    win_left: int,
    win_top: int,
    win_w: int,
    win_h: int,
) -> tuple[int, int]:
    """Return client-area (x, y) center of SafeClickSpot, or fallback to top-left safe area."""
    local = region_to_window_local(region, win_left, win_top, win_w, win_h)
    if local is None:
        return (min(100, max(1, win_w // 10)), min(80, max(1, win_h // 10)))
    x1, y1, x2, y2 = local
    return ((x1 + x2) // 2, (y1 + y2) // 2)


class FishingEngine:
    """Runs the auto-fishing loop against an unfocused NTE window."""

    def __init__(
        self,
        settings: YuikiSettings,
        config: FisherConfig,
        hwnd: int,
        on_log: Callable[[str], None] | None = None,
        on_status: Callable[[EngineSnapshot], None] | None = None,
        capturer=None,
        input_ctrl=None,
        window_info_fn: Callable[[int], WindowInfo | None] | None = None,
        ocr_fn: Callable[[np.ndarray], tuple[bool, str, float]] | None = None,
        sell_fn: Callable[..., SellResult] | None = None,
        peek_fn: Callable[..., StaminaReading | None] | None = None,
        clock_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self.config = config
        self.hwnd = int(hwnd)
        self._on_log = on_log or (lambda _msg: None)
        self._on_status = on_status or (lambda _snap: None)
        self._capturer = capturer
        self._input_ctrl = input_ctrl
        self._window_info_fn = window_info_fn or get_window_info
        self._custom_ocr_fn = ocr_fn is not None
        self._ocr_fn = ocr_fn or detect_catch_ocr
        self._sell_fn = sell_fn or run_auto_sell
        self._peek_fn = peek_fn or peek_city_stamina
        self._clock = clock_fn
        self._sleep = sleep_fn

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._template_gray = self._load_catch_template()

        self.state = "STOPPED"
        self.fish_caught = 0
        self._last_bite_px = 0
        self._last_catch_pct = 0.0
        self._last_green_span: tuple[int, int] | None = None
        self._last_yellow_x: float | None = None
        self._last_steer = "none"
        self._fps = 0.0
        self._stamina_text = "—"
        self._next_sell_in: int | None = None

    def _load_catch_template(self) -> np.ndarray | None:
        if self.settings.catch_template_path:
            path = Path(self.settings.catch_template_path)
            if path.is_file():
                tmpl = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
                if tmpl is not None:
                    return tmpl
        bundled = Path(__file__).resolve().parent / "assets" / "catch_prompt.png"
        if bundled.is_file():
            return cv2.imread(str(bundled), cv2.IMREAD_GRAYSCALE)
        return None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self.run, name="NTEFishingEngine", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        self._thread = None

    def request_stop(self) -> None:
        self._stop_event.set()

    def _log(self, message: str) -> None:
        self._on_log(message)

    def _emit_status(self, force: bool = False, last_emit: float = 0.0) -> float:
        now = self._clock()
        if not force and (now - last_emit) < 0.08:
            return last_emit
        self._on_status(
            EngineSnapshot(
                state=self.state,
                fish_caught=self.fish_caught,
                bite_px=self._last_bite_px,
                catch_pct=self._last_catch_pct,
                green_span=self._last_green_span,
                yellow_x=self._last_yellow_x,
                steer=self._last_steer,
                fps=self._fps,
                stamina_text=self._stamina_text,
                next_sell_in=self._next_sell_in,
            )
        )
        return now

    def _wait_interruptible(self, seconds: float) -> bool:
        """Sleep up to seconds in small steps; return True if stopped early."""
        deadline = self._clock() + max(0.0, seconds)
        while not self._stop_event.is_set():
            remaining = deadline - self._clock()
            if remaining <= 0:
                return False
            self._sleep(min(0.05, remaining))
        return True

    def _check_catch(
        self,
        catch_crop: np.ndarray | None,
        auto_mode: bool,
        height_scale: float = 1.0,
    ) -> tuple[bool, float, str]:
        if catch_crop is None or catch_crop.size == 0:
            return False, 0.0, ""
        if auto_mode:
            if self._custom_ocr_fn:
                matched, text, conf_pct = self._ocr_fn(catch_crop)
                return matched, conf_pct, text
            if self._template_gray is not None:
                score = detect_catch_scaled(
                    catch_crop, self._template_gray, height_scale=height_scale
                )
                return score >= self.config.catch_threshold_pct, score, f"catch match {score:.0f}%"
            matched, text, conf_pct = self._ocr_fn(catch_crop)
            return matched, conf_pct, text
        if self._template_gray is None:
            return False, 0.0, ""
        score = detect_catch(catch_crop, self._template_gray)
        return score >= self.config.catch_threshold_pct, score, f"template {score:.0f}%"

    def run(self) -> None:
        """Main fishing loop (runs on worker thread or directly in tests)."""
        owns_capturer = self._capturer is None
        capturer = self._capturer if self._capturer is not None else FastWindowCapturer()
        input_ctrl = (
            self._input_ctrl
            if self._input_ctrl is not None
            else BackgroundInputController(
                self.hwnd,
                wake_window=self.config.wake_window,
                cursor_assist=self.config.cursor_assist_click,
            )
        )

        self.state = "CASTING"
        wait_bite_started = self._clock()
        last_lingering_check = wait_bite_started
        cast_ignore_bite_until = 0.0
        hooked_started = 0.0
        dismiss_started = 0.0
        catch_first_seen: float | None = None
        dismiss_clicked = False
        dismiss_retries = 0
        last_ocr_check = -999.0
        last_catch_matched = False
        last_catch_label = ""
        missing_green_frames = 0
        last_yellow_x: float | None = None
        last_warn_time = -999.0
        last_status_time = -999.0
        frame_counter = 0
        fish_since_sell = 0
        last_stamina: StaminaReading | None = None
        observed_stamina_per_fish: float | None = None
        fps_window_start = self._clock()

        mode_label = "Auto-Detect + OCR" if self.config.auto_detect_regions else "Manual Yuiki Regions"
        if not self.config.auto_detect_regions and self._template_gray is None:
            self._log("Catch template not found; using fallback timer to dismiss catches.")
        self._log(f"Auto-fisher started ({mode_label}). Press F6 to stop.")
        last_status_time = self._emit_status(force=True)

        try:
            # Optional startup City Stamina peek so we stop immediately if already 0.
            if (
                self.config.auto_sell_enabled
                and self.config.sell_for_city_stamina
                and self.config.peek_stamina_on_start
            ):
                self.state = "CHECKING_STAMINA"
                last_status_time = self._emit_status(force=True)
                stamina = self._peek_fn(
                    hwnd=self.hwnd,
                    capturer=capturer,
                    input_ctrl=input_ctrl,
                    store_open_key=self.config.store_open_key,
                    stop_event=self._stop_event,
                    on_log=self._log,
                    sleep_fn=self._sleep,
                )
                if stamina is not None:
                    last_stamina = stamina
                    self._stamina_text = f"{stamina.current}/{stamina.maximum}"
                    self._log(f"Starting City Stamina: {self._stamina_text}")
                    if stamina.current <= 0:
                        self._log("City Stamina is already 0 — stopping automatically!")
                        return
                self.state = "CASTING"
                last_status_time = self._emit_status(force=True)

            while not self._stop_event.is_set():
                loop_start = self._clock()

                info = self._window_info_fn(self.hwnd)
                if info is None:
                    input_ctrl.release_all()
                    self._last_steer = "none"
                    if loop_start - last_warn_time >= 5.0:
                        self._log("NTE window closed or missing. Stopping.")
                        last_warn_time = loop_start
                    break

                if info.is_minimized:
                    input_ctrl.release_all()
                    self._last_steer = "none"
                    if loop_start - last_warn_time >= 5.0:
                        self._log("NTE window is minimized — restore it (can stay behind other windows).")
                        last_warn_time = loop_start
                    self._wait_interruptible(0.5)
                    continue

                if hasattr(input_ctrl, "wake_window"):
                    input_ctrl.wake_window = bool(self.config.wake_window)
                if hasattr(input_ctrl, "cursor_assist"):
                    input_ctrl.cursor_assist = bool(self.config.cursor_assist_click)

                if self.state == "CASTING":
                    input_ctrl.release_all()
                    self._last_steer = "none"
                    self._last_green_span = None
                    self._last_yellow_x = None
                    last_yellow_x = None
                    input_ctrl.tap_key(VK_F, hold_seconds=0.10)
                    now = self._clock()
                    wait_bite_started = now
                    last_lingering_check = now
                    cast_ignore_bite_until = now + 0.8
                    self.state = "WAITING_BITE"
                    self._log("Cast F")
                    last_status_time = self._emit_status(force=True)
                    if self._wait_interruptible(0.2):
                        break
                    continue

                frame, err = capturer.capture(self.hwnd)
                if frame is None:
                    if loop_start - last_warn_time >= 5.0:
                        if err == 5:
                            self._log("Capture blocked (err=5). Restart as Administrator.")
                        else:
                            self._log(f"Capture returned no frame (err={err}). Retrying...")
                        last_warn_time = loop_start
                    self._wait_interruptible(0.25)
                    continue

                frame_counter += 1
                elapsed_fps = self._clock() - fps_window_start
                if elapsed_fps >= 1.0:
                    self._fps = frame_counter / elapsed_fps
                    frame_counter = 0
                    fps_window_start = self._clock()

                h, w = frame.shape[:2]
                auto_mode = bool(self.config.auto_detect_regions)
                if auto_mode:
                    layout = compute_auto_layout(w, h)
                    height_scale = layout.height_scale
                    mg_crop = _slice_box(frame, layout.minigame)
                    bite_crop = _slice_box(frame, layout.bite)
                    catch_crop = _slice_box(frame, layout.catch)
                    bite_threshold = scaled_bite_threshold(
                        self.settings.bite_sensitivity, height_scale
                    )
                    track_margin, settle_zone = scaled_steering_params(
                        self.settings.tracking_margin, self.settings.settle_zone, height_scale
                    )
                    safe_cx, safe_cy = layout.safe_click
                else:
                    height_scale = 1.0
                    mg_crop = _crop_region(
                        frame, self.settings.minigame, info.client_left, info.client_top
                    )
                    bite_crop = _crop_region(
                        frame, self.settings.bite, info.client_left, info.client_top
                    )
                    catch_crop = _crop_region(
                        frame, self.settings.catch, info.client_left, info.client_top
                    )
                    bite_threshold = self.settings.bite_sensitivity
                    track_margin = self.settings.tracking_margin
                    settle_zone = self.settings.settle_zone
                    safe_cx, safe_cy = safe_click_center(
                        self.settings.safe_click_spot,
                        info.client_left,
                        info.client_top,
                        w,
                        h,
                    )

                mg = detect_minigame(
                    mg_crop,
                    self.settings.yellow_color,
                    self.settings.green_color,
                    self.settings.saturation_floor_pct,
                    height_scale=height_scale,
                )
                now = self._clock()

                if self.state == "WAITING_BITE":
                    bite_px = detect_bite(
                        bite_crop,
                        self.settings.blue_color,
                        self.settings.saturation_floor_pct,
                    )
                    self._last_bite_px = bite_px
                    self._last_catch_pct = 0.0
                    self._last_green_span = (mg.green_left, mg.green_right) if mg.active else None

                    if mg.active:
                        self.state = "MINIGAME"
                        missing_green_frames = 0
                        last_yellow_x = mg.yellow_x
                        self._log(
                            f"Minigame ENTER (green={mg.green_left}-{mg.green_right})"
                        )
                        last_status_time = self._emit_status(force=True)
                    elif now >= cast_ignore_bite_until and bite_px >= bite_threshold:
                        input_ctrl.tap_key(VK_F, hold_seconds=0.10)
                        hooked_started = now
                        self.state = "HOOKED"
                        self._log(f"Bite ({bite_px}/{bite_threshold} px) -> Hook F")
                        last_status_time = self._emit_status(force=True)
                    elif (now - wait_bite_started) >= 5.0 and (now - last_lingering_check) >= 3.5:
                        last_lingering_check = now
                        lingering, l_pct, l_label = self._check_catch(
                            catch_crop, auto_mode, height_scale=height_scale
                        )
                        if lingering:
                            self._last_catch_pct = l_pct
                            self._log(
                                f"Smart retry: detected lingering '{l_label}' while waiting -> "
                                "tap F (no mouse) & re-casting"
                            )
                            input_ctrl.tap_key(VK_F, hold_seconds=0.10)
                            if self._wait_interruptible(0.8,):
                                break
                            dismiss_clicked = True
                            dismiss_retries = 0
                            dismiss_started = self._clock()
                            catch_first_seen = None
                            last_ocr_check = -999.0
                            last_catch_matched = False
                            last_catch_label = ""
                            self.state = "DISMISSING_CATCH"
                            last_status_time = self._emit_status(force=True)
                    elif (now - wait_bite_started) >= max(5, self.settings.stuck_timeout):
                        self._log("Stuck timeout reached -> clicking safe spot & re-casting")
                        input_ctrl.click_client(safe_cx, safe_cy)
                        self._wait_interruptible(0.5)
                        self.state = "CASTING"
                        last_status_time = self._emit_status(force=True)

                elif self.state == "HOOKED":
                    if mg.active:
                        self.state = "MINIGAME"
                        missing_green_frames = 0
                        last_yellow_x = mg.yellow_x
                        self._log(
                            f"Minigame ENTER (green={mg.green_left}-{mg.green_right})"
                        )
                        last_status_time = self._emit_status(force=True)
                    elif (now - hooked_started) >= 3.5:
                        self._log("Minigame bar did not appear after hook; resuming bite watch.")
                        self.state = "WAITING_BITE"
                        wait_bite_started = now
                        last_lingering_check = now
                        last_status_time = self._emit_status(force=True)

                elif self.state == "MINIGAME":
                    if mg.active:
                        missing_green_frames = 0
                        self._last_green_span = (mg.green_left, mg.green_right)
                        steer, new_y = compute_steering(
                            mg,
                            current_steer=input_ctrl.current_steer,
                            last_yellow_x=last_yellow_x,
                            tracking_margin=track_margin,
                            settle_zone=settle_zone,
                        )
                        last_yellow_x = new_y
                        self._last_yellow_x = new_y
                        input_ctrl.set_steer(steer)
                        self._last_steer = steer
                    else:
                        missing_green_frames += 1
                        if missing_green_frames >= 5:
                            input_ctrl.release_all()
                            self._last_steer = "none"
                            self._last_green_span = None
                            self.fish_caught += 1
                            fish_since_sell += 1
                            dismiss_started = now
                            catch_first_seen = None
                            dismiss_clicked = False
                            dismiss_retries = 0
                            last_ocr_check = -999.0
                            last_catch_matched = False
                            last_catch_label = ""
                            self.state = "DISMISSING_CATCH"
                            self._log(
                                f"Minigame EXIT (fish #{self.fish_caught}) -> waiting for catch popup"
                            )
                            last_status_time = self._emit_status(force=True)

                elif self.state == "DISMISSING_CATCH":
                    elapsed = now - dismiss_started
                    check_interval = 0.35 if auto_mode else 0.0
                    if (now - last_ocr_check) >= check_interval:
                        matched, catch_pct, label = self._check_catch(
                            catch_crop, auto_mode, height_scale=height_scale
                        )
                        last_ocr_check = now
                        last_catch_matched = matched
                        last_catch_label = label
                        self._last_catch_pct = catch_pct
                        if last_catch_matched:
                            if catch_first_seen is None:
                                catch_first_seen = now
                        else:
                            catch_first_seen = None

                    upcoming_sell_target = compute_next_sell_target(
                        self.config.sell_every_n_fish,
                        last_stamina.current if last_stamina is not None else None,
                        observed_stamina_per_fish,
                        self.config.double_stamina_week,
                    )
                    will_sell_after = bool(
                        self.config.auto_sell_enabled and fish_since_sell >= upcoming_sell_target
                    )

                    if not dismiss_clicked:
                        is_matched = (
                            last_catch_matched
                            and catch_first_seen is not None
                            and (now - catch_first_seen) >= 0.6
                        )
                        timed_out = elapsed >= self.config.dismiss_fallback_seconds
                        if is_matched:
                            if will_sell_after:
                                self._log(
                                    f"Dismissing catch before sell ({last_catch_label}) -> "
                                    f"click ({safe_cx}, {safe_cy})"
                                )
                                input_ctrl.click_client(safe_cx, safe_cy)
                            else:
                                self._log(
                                    f"Dismissing catch ({last_catch_label}) -> tap F (no mouse)"
                                )
                                input_ctrl.tap_key(VK_F, hold_seconds=0.10)
                            dismiss_clicked = True
                            dismiss_started = now
                            catch_first_seen = None
                            last_ocr_check = -999.0
                            last_status_time = self._emit_status(force=True)
                        elif timed_out:
                            self._log(
                                f"Dismissing catch (fallback timer {elapsed:.1f}s) -> "
                                f"click ({safe_cx}, {safe_cy})"
                            )
                            input_ctrl.click_client(safe_cx, safe_cy)
                            dismiss_clicked = True
                            dismiss_started = now
                            catch_first_seen = None
                            last_ocr_check = -999.0
                            last_status_time = self._emit_status(force=True)
                    else:
                        if dismiss_retries < 5 and elapsed >= 0.9 and last_catch_matched:
                            dismiss_retries += 1
                            if will_sell_after:
                                self._log(
                                    f"Catch still visible before sell ({last_catch_label}) -> "
                                    f"retry click {dismiss_retries}/5 ({safe_cx}, {safe_cy})"
                                )
                                input_ctrl.click_client(safe_cx, safe_cy)
                            else:
                                self._log(
                                    f"Catch still visible ({last_catch_label}) -> retry tap F "
                                    f"{dismiss_retries}/5"
                                )
                                input_ctrl.tap_key(VK_F, hold_seconds=0.10)
                            dismiss_started = now
                            catch_first_seen = None
                            last_ocr_check = -999.0
                        elif (
                            elapsed >= max(0.9, self.settings.action_transition_delay_ms / 1000.0)
                            and not last_catch_matched
                        ):
                            sell_target = compute_next_sell_target(
                                self.config.sell_every_n_fish,
                                last_stamina.current if last_stamina is not None else None,
                                observed_stamina_per_fish,
                                self.config.double_stamina_week,
                            )
                            if self.config.auto_sell_enabled:
                                self._next_sell_in = max(0, sell_target - fish_since_sell)
                            else:
                                self._next_sell_in = None

                            if self.config.auto_sell_enabled and fish_since_sell >= sell_target:
                                self.state = "SELLING"
                                last_status_time = self._emit_status(force=True)
                                self._log("Opening Fish Hold to auto-sell...")
                                result = self._sell_fn(
                                    hwnd=self.hwnd,
                                    capturer=capturer,
                                    input_ctrl=input_ctrl,
                                    use_city_stamina=self.config.sell_for_city_stamina,
                                    double_stamina_week=self.config.double_stamina_week,
                                    store_open_key=self.config.store_open_key,
                                    use_quick_sell=self.config.use_quick_sell,
                                    stop_event=self._stop_event,
                                    on_log=self._log,
                                    sleep_fn=self._sleep,
                                )
                                if result.stamina_spent > 0 and fish_since_sell > 0:
                                    observed_stamina_per_fish = (
                                        float(result.stamina_spent) / float(fish_since_sell)
                                    )
                                fish_since_sell = 0
                                if result.stamina_after is not None:
                                    last_stamina = result.stamina_after
                                    self._stamina_text = (
                                        f"{result.stamina_after.current}/{result.stamina_after.maximum}"
                                    )
                                next_target = compute_next_sell_target(
                                    self.config.sell_every_n_fish,
                                    last_stamina.current if last_stamina is not None else None,
                                    observed_stamina_per_fish,
                                    self.config.double_stamina_week,
                                )
                                self._next_sell_in = next_target
                                self._log(
                                    f"Sell done ({result.reason}) | City Stamina: {self._stamina_text} "
                                    f"| Next sell in ~{next_target} fish"
                                )
                                last_status_time = self._emit_status(force=True)
                                if self.config.sell_for_city_stamina and result.stamina_depleted:
                                    self._log(
                                        "City Stamina reached 0 — stopping auto-fisher automatically!"
                                    )
                                    break
                            self.state = "CASTING"
                            last_status_time = self._emit_status(force=True)

                last_status_time = self._emit_status(last_emit=last_status_time)

                target_hz = (
                    min(max(10, self.settings.update_rate), max(10, self.config.max_fps))
                    if self.state == "MINIGAME"
                    else 8
                )
                frame_budget = 1.0 / float(target_hz)
                sleep_for = frame_budget - (self._clock() - loop_start)
                if sleep_for > 0:
                    self._sleep(sleep_for)
        finally:
            try:
                input_ctrl.release_all()
            except Exception:
                pass
            if owns_capturer:
                try:
                    capturer.close()
                except Exception:
                    pass
            self.state = "STOPPED"
            self._last_steer = "none"
            self._emit_status(force=True)
            self._log("Auto-fisher stopped.")
