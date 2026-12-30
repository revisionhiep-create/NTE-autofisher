"""Vision detectors and minigame steering solver using Yuiki FQOL calibrations."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from nte_gamepad_fisher.settings_loader import ColorCalibration


@dataclass(frozen=True)
class MinigameReading:
    active: bool
    green_left: int
    green_right: int
    yellow_x: float | None
    green_px: int
    yellow_px: int


@dataclass(frozen=True)
class AutoLayout:
    minigame: tuple[int, int, int, int]
    bite: tuple[int, int, int, int]
    catch: tuple[int, int, int, int]
    safe_click: tuple[int, int]
    height_scale: float


def compute_auto_layout(win_w: int, win_h: int) -> AutoLayout:
    """Compute resolution-independent search bands and safe click point for any window size."""
    w = max(1, int(win_w))
    h = max(1, int(win_h))
    return AutoLayout(
        minigame=(int(w * 0.20), int(h * 0.02), int(w * 0.80), int(h * 0.15)),
        bite=(int(w * 0.78), int(h * 0.72), w, h),
        catch=(int(w * 0.25), int(h * 0.78), int(w * 0.75), int(h * 0.97)),
        safe_click=(max(4, int(w * 0.03)), max(4, int(h * 0.05))),
        height_scale=max(0.25, float(h) / 1600.0),
    )


def scaled_bite_threshold(base_sensitivity: int, height_scale: float) -> int:
    """Scale bite pixel threshold by window height squared."""
    return max(20, int(round(float(base_sensitivity) * (float(height_scale) ** 2))))


def scaled_steering_params(
    tracking_margin: int,
    settle_zone: int,
    height_scale: float,
) -> tuple[int, int]:
    """Scale minigame tracking margin and settle zone proportionally to window height."""
    hs = float(height_scale)
    return (
        max(6, int(round(float(tracking_margin) * hs))),
        max(4, int(round(float(settle_zone) * hs))),
    )


def color_mask_bgr(
    bgr: np.ndarray,
    cal: ColorCalibration,
    sat_floor_pct: int,
    tol_scale: float = 3.0,
) -> np.ndarray:
    """Return boolean mask of pixels matching cal within Euclidean RGB distance and saturation floor."""
    if bgr is None or bgr.size == 0:
        return np.zeros((0, 0), dtype=bool)

    rgb = bgr[:, :, ::-1].astype(np.int32)
    dr = rgb[:, :, 0] - int(cal.r)
    dg = rgb[:, :, 1] - int(cal.g)
    db = rgb[:, :, 2] - int(cal.b)
    dist2 = dr * dr + dg * dg + db * db
    max_d = max(1.0, float(cal.tolerance) * float(tol_scale))
    max_d2 = max_d * max_d

    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    min_sat = int(max(0, min(255, round(sat_floor_pct * 2.55))))
    sat_ok = hsv[:, :, 1] >= min_sat
    return (dist2 <= max_d2) & sat_ok


def detect_bite(bite_crop: np.ndarray, blue_cal: ColorCalibration, sat_floor_pct: int) -> int:
    """Count blue bite-ring pixels inside the Bite crop."""
    if bite_crop is None or bite_crop.size == 0:
        return 0
    return int(color_mask_bgr(bite_crop, blue_cal, sat_floor_pct).sum())


def _largest_horizontal_run(cols: np.ndarray, max_gap: int = 4) -> tuple[int, int] | None:
    if cols.size == 0:
        return None
    best_start = int(cols[0])
    best_end = int(cols[0])
    cur_start = int(cols[0])
    cur_end = int(cols[0])

    for col_val in cols[1:]:
        col = int(col_val)
        if col - cur_end <= max_gap + 1:
            cur_end = col
        else:
            if (cur_end - cur_start) > (best_end - best_start):
                best_start, best_end = cur_start, cur_end
            cur_start = col
            cur_end = col

    if (cur_end - cur_start) > (best_end - best_start):
        best_start, best_end = cur_start, cur_end
    return best_start, best_end


def detect_minigame(
    mg_crop: np.ndarray,
    yellow_cal: ColorCalibration,
    green_cal: ColorCalibration,
    sat_floor_pct: int,
    height_scale: float = 1.0,
) -> MinigameReading:
    """Locate the green target zone and yellow marker inside the Minigame crop."""
    if mg_crop is None or mg_crop.size == 0:
        return MinigameReading(False, 0, 0, None, 0, 0)

    hs = max(0.25, float(height_scale))
    min_green_px = max(8, int(round(20.0 * (hs ** 2))))
    min_green_span = max(4, int(round(6.0 * hs)))
    min_yellow_px = max(4, int(round(8.0 * (hs ** 2))))
    min_col_hits = 1 if hs < 0.65 else 2
    max_gap = max(2, int(round(4.0 * hs)))

    green_mask = color_mask_bgr(mg_crop, green_cal, sat_floor_pct)
    yellow_mask = color_mask_bgr(mg_crop, yellow_cal, sat_floor_pct)

    green_px = int(green_mask.sum())
    yellow_px = int(yellow_mask.sum())

    green_cols = np.where(green_mask.sum(axis=0) >= min_col_hits)[0]
    run = _largest_horizontal_run(green_cols, max_gap=max_gap)
    if run is None or green_px < min_green_px or (run[1] - run[0]) < min_green_span:
        return MinigameReading(False, 0, 0, None, green_px, yellow_px)

    green_left, green_right = run
    yellow_x: float | None = None
    if yellow_px >= min_yellow_px:
        yellow_xs = np.where(yellow_mask)[1]
        if yellow_xs.size > 0:
            yellow_x = float(np.median(yellow_xs))

    return MinigameReading(True, green_left, green_right, yellow_x, green_px, yellow_px)


def detect_catch(catch_crop: np.ndarray, template_gray: np.ndarray | None) -> float:
    """Match catch_crop against the grayscale catch template and return 0..100 score."""
    if template_gray is None or catch_crop is None or catch_crop.size == 0:
        return 0.0

    if catch_crop.ndim == 3:
        crop_gray = cv2.cvtColor(catch_crop, cv2.COLOR_BGR2GRAY)
    else:
        crop_gray = catch_crop

    th, tw = template_gray.shape[:2]
    if crop_gray.shape[0] != th or crop_gray.shape[1] != tw:
        crop_gray = cv2.resize(crop_gray, (tw, th))

    if float(crop_gray.std()) < 1.0 or float(template_gray.std()) < 1.0:
        return 0.0

    res = cv2.matchTemplate(crop_gray, template_gray, cv2.TM_CCOEFF_NORMED)
    score = float(res.max())
    if not np.isfinite(score):
        return 0.0
    return max(0.0, min(100.0, score * 100.0))


def detect_catch_scaled(
    catch_crop: np.ndarray,
    template_gray: np.ndarray | None,
    height_scale: float = 1.0,
) -> float:
    """Fast scale-invariant template match for the catch-dismiss prompt (~2-5 ms, <1% CPU)."""
    if template_gray is None or catch_crop is None or catch_crop.size == 0:
        return 0.0

    if catch_crop.ndim == 3:
        crop_gray = cv2.cvtColor(catch_crop, cv2.COLOR_BGR2GRAY)
    else:
        crop_gray = catch_crop

    if float(crop_gray.std()) < 1.0 or float(template_gray.std()) < 1.0:
        return 0.0

    ch, cw = crop_gray.shape[:2]
    crop_downscale = 1.0
    if cw > 640:
        crop_downscale = 640.0 / float(cw)
        crop_gray = cv2.resize(
            crop_gray,
            (640, max(1, int(round(ch * crop_downscale)))),
            interpolation=cv2.INTER_AREA,
        )
        ch, cw = crop_gray.shape[:2]

    th0, tw0 = template_gray.shape[:2]
    base_scale = max(0.15, float(height_scale) * crop_downscale)
    best = 0.0
    for mult in (0.90, 1.00, 1.10):
        scale = base_scale * mult
        tw = max(8, int(round(tw0 * scale)))
        th = max(8, int(round(th0 * scale)))
        if tw >= cw or th >= ch:
            continue
        interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
        t_scaled = cv2.resize(template_gray, (tw, th), interpolation=interp)
        if float(t_scaled.std()) < 1.0:
            continue
        res = cv2.matchTemplate(crop_gray, t_scaled, cv2.TM_CCOEFF_NORMED)
        score = float(res.max())
        if np.isfinite(score) and score > best:
            best = score

    return max(0.0, min(100.0, best * 100.0))


def compute_steering(
    reading: MinigameReading,
    current_steer: str,
    last_yellow_x: float | None,
    tracking_margin: int,
    settle_zone: int,
) -> tuple[str, float]:
    """Compute desired steering ('left', 'right', or 'none') with hysteresis."""
    g_center = (reading.green_left + reading.green_right) / 2.0
    if reading.yellow_x is not None:
        y = float(reading.yellow_x)
    elif last_yellow_x is not None:
        y = float(last_yellow_x)
    else:
        y = g_center

    trig_left = min(g_center, reading.green_left + tracking_margin)
    trig_right = max(g_center, reading.green_right - tracking_margin)
    half_settle = max(0.0, settle_zone / 2.0)
    inner_left = max(trig_left, g_center - half_settle)
    inner_right = min(trig_right, g_center + half_settle)

    if y < trig_left:
        return "right", y
    if y > trig_right:
        return "left", y
    if current_steer == "right" and y < inner_left:
        return "right", y
    if current_steer == "left" and y > inner_right:
        return "left", y
    return "none", y
