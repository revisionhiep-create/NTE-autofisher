use crate::capture::FrameBgra;
use crate::input::Steer;
use crate::settings::ColorCalibration;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CropBox {
    pub x1: u32,
    pub y1: u32,
    pub x2: u32,
    pub y2: u32,
}

#[derive(Debug, Clone, Copy)]
pub struct AutoLayout {
    pub minigame: CropBox,
    pub bite: CropBox,
    pub catch: CropBox,
    pub safe_click: (i32, i32),
    pub height_scale: f32,
}

pub fn compute_auto_layout(win_w: u32, win_h: u32) -> AutoLayout {
    let w = win_w.max(1) as f32;
    let h = win_h.max(1) as f32;
    AutoLayout {
        minigame: CropBox {
            x1: (w * 0.20) as u32,
            y1: (h * 0.02) as u32,
            x2: (w * 0.80) as u32,
            y2: (h * 0.15) as u32,
        },
        bite: CropBox {
            x1: (w * 0.78) as u32,
            y1: (h * 0.72) as u32,
            x2: win_w.max(1),
            y2: win_h.max(1),
        },
        catch: CropBox {
            x1: (w * 0.25) as u32,
            y1: (h * 0.78) as u32,
            x2: (w * 0.75) as u32,
            y2: (h * 0.97) as u32,
        },
        safe_click: (((w * 0.03) as i32).max(4), ((h * 0.05) as i32).max(4)),
        height_scale: (h / 1600.0).max(0.25),
    }
}

pub fn scaled_bite_threshold(base_sensitivity: i32, height_scale: f32) -> usize {
    let scaled = (base_sensitivity as f32 * height_scale * height_scale).round() as i32;
    scaled.max(20) as usize
}

pub fn scaled_steering_params(
    tracking_margin: i32,
    settle_zone: i32,
    height_scale: f32,
) -> (f32, f32) {
    let margin = (tracking_margin as f32 * height_scale).round().max(6.0);
    let settle = (settle_zone as f32 * height_scale).round().max(4.0);
    (margin, settle)
}

#[inline]
fn pixel_matches(
    b: u8,
    g: u8,
    r: u8,
    cal: &ColorCalibration,
    max_d2: i32,
    min_sat: i32,
) -> bool {
    let dr = r as i32 - cal.r;
    let dg = g as i32 - cal.g;
    let db = b as i32 - cal.b;
    if dr * dr + dg * dg + db * db > max_d2 {
        return false;
    }
    let max_c = r.max(g).max(b) as i32;
    if max_c == 0 {
        return min_sat <= 0;
    }
    let min_c = r.min(g).min(b) as i32;
    let sat = (max_c - min_c) * 255 / max_c;
    sat >= min_sat
}

fn color_params(cal: &ColorCalibration, sat_floor_pct: i32) -> (i32, i32) {
    let max_d = (cal.tolerance as f32 * 3.0).max(1.0).round() as i32;
    let min_sat = ((sat_floor_pct as f32 * 2.55).round() as i32).clamp(0, 255);
    (max_d * max_d, min_sat)
}

pub fn detect_bite(
    frame: &FrameBgra,
    crop: CropBox,
    blue_cal: &ColorCalibration,
    sat_floor_pct: i32,
) -> usize {
    if frame.is_empty() {
        return 0;
    }
    let x1 = crop.x1.min(frame.width);
    let y1 = crop.y1.min(frame.height);
    let x2 = crop.x2.min(frame.width);
    let y2 = crop.y2.min(frame.height);
    if x2 <= x1 || y2 <= y1 {
        return 0;
    }
    let (max_d2, min_sat) = color_params(blue_cal, sat_floor_pct);
    let stride = (frame.width as usize) * 4;
    let mut count = 0usize;
    for y in y1 as usize..y2 as usize {
        let row_base = y * stride;
        for x in x1 as usize..x2 as usize {
            let idx = row_base + x * 4;
            if pixel_matches(
                frame.data[idx],
                frame.data[idx + 1],
                frame.data[idx + 2],
                blue_cal,
                max_d2,
                min_sat,
            ) {
                count += 1;
            }
        }
    }
    count
}

#[derive(Debug, Clone, Copy)]
pub struct MinigameReading {
    pub active: bool,
    pub green_left: u32,
    pub green_right: u32,
    pub yellow_x: Option<f32>,
    pub green_px: usize,
    pub yellow_px: usize,
}

pub fn detect_minigame(
    frame: &FrameBgra,
    crop: CropBox,
    yellow_cal: &ColorCalibration,
    green_cal: &ColorCalibration,
    sat_floor_pct: i32,
    height_scale: f32,
) -> MinigameReading {
    let empty = MinigameReading {
        active: false,
        green_left: 0,
        green_right: 0,
        yellow_x: None,
        green_px: 0,
        yellow_px: 0,
    };
    if frame.is_empty() {
        return empty;
    }
    let x1 = crop.x1.min(frame.width);
    let y1 = crop.y1.min(frame.height);
    let x2 = crop.x2.min(frame.width);
    let y2 = crop.y2.min(frame.height);
    if x2 <= x1 || y2 <= y1 {
        return empty;
    }
    let cw = (x2 - x1) as usize;
    let hs = height_scale.max(0.25);
    let min_green_px = ((20.0 * hs * hs).round() as usize).max(8);
    let min_green_span = ((6.0 * hs).round() as u32).max(4);
    let min_yellow_px = ((8.0 * hs * hs).round() as usize).max(4);
    let min_col_hits = if hs < 0.65 { 1usize } else { 2usize };
    let max_gap = ((4.0 * hs).round() as u32).max(2);

    let (g_d2, g_sat) = color_params(green_cal, sat_floor_pct);
    let (y_d2, y_sat) = color_params(yellow_cal, sat_floor_pct);
    let stride = (frame.width as usize) * 4;

    let mut green_col_hits = vec![0usize; cw];
    let mut yellow_xs: Vec<u32> = Vec::new();
    let mut green_px = 0usize;

    for y in y1 as usize..y2 as usize {
        let row_base = y * stride;
        for lx in 0..cw {
            let idx = row_base + (x1 as usize + lx) * 4;
            let b = frame.data[idx];
            let g = frame.data[idx + 1];
            let r = frame.data[idx + 2];
            if pixel_matches(b, g, r, green_cal, g_d2, g_sat) {
                green_col_hits[lx] += 1;
                green_px += 1;
            }
            if pixel_matches(b, g, r, yellow_cal, y_d2, y_sat) {
                yellow_xs.push(lx as u32);
            }
        }
    }

    let yellow_px = yellow_xs.len();
    if green_px < min_green_px {
        return MinigameReading {
            active: false,
            green_left: 0,
            green_right: 0,
            yellow_x: None,
            green_px,
            yellow_px,
        };
    }

    // Find largest contiguous horizontal run of green columns (allowing small gaps).
    let mut best: Option<(u32, u32)> = None;
    let mut cur: Option<(u32, u32)> = None;
    for (lx, &hits) in green_col_hits.iter().enumerate() {
        if hits < min_col_hits {
            continue;
        }
        let col = lx as u32;
        match cur {
            None => cur = Some((col, col)),
            Some((s, e)) if col - e <= max_gap + 1 => cur = Some((s, col)),
            Some((s, e)) => {
                if best.map(|(bs, be)| e - s > be - bs).unwrap_or(true) {
                    best = Some((s, e));
                }
                cur = Some((col, col));
            }
        }
    }
    if let Some((s, e)) = cur {
        if best.map(|(bs, be)| e - s > be - bs).unwrap_or(true) {
            best = Some((s, e));
        }
    }

    let Some((green_left, green_right)) = best else {
        return empty;
    };
    if green_right - green_left < min_green_span {
        return empty;
    }

    let yellow_x = if yellow_px >= min_yellow_px {
        yellow_xs.sort_unstable();
        Some(yellow_xs[yellow_xs.len() / 2] as f32)
    } else {
        None
    };

    MinigameReading {
        active: true,
        green_left,
        green_right,
        yellow_x,
        green_px,
        yellow_px,
    }
}

pub fn compute_steering(
    reading: &MinigameReading,
    current_steer: Steer,
    last_yellow_x: Option<f32>,
    tracking_margin: f32,
    settle_zone: f32,
) -> (Steer, f32) {
    let g_center = (reading.green_left as f32 + reading.green_right as f32) * 0.5;
    let y = reading.yellow_x.or(last_yellow_x).unwrap_or(g_center);

    let trig_left = g_center.min(reading.green_left as f32 + tracking_margin);
    let trig_right = g_center.max(reading.green_right as f32 - tracking_margin);
    let half_settle = (settle_zone * 0.5).max(0.0);
    let inner_left = trig_left.max(g_center - half_settle);
    let inner_right = trig_right.min(g_center + half_settle);

    let steer = if y < trig_left {
        Steer::Right
    } else if y > trig_right {
        Steer::Left
    } else if current_steer == Steer::Right && y < inner_left {
        Steer::Right
    } else if current_steer == Steer::Left && y > inner_right {
        Steer::Left
    } else {
        Steer::None
    };
    (steer, y)
}

#[derive(Debug, Clone)]
pub struct GrayPlane {
    pub width: u32,
    pub height: u32,
    pub data: Vec<f32>,
}

impl GrayPlane {
    pub fn resize(&self, dst_w: u32, dst_h: u32) -> GrayPlane {
        let dw = dst_w.max(1);
        let dh = dst_h.max(1);
        let mut out = vec![0.0f32; (dw as usize) * (dh as usize)];
        let sx = self.width as f32 / dw as f32;
        let sy = self.height as f32 / dh as f32;
        for y in 0..dh {
            let y0 = (y as f32 * sy) as usize;
            let y1 = (((y + 1) as f32 * sy).ceil() as usize).clamp(y0 + 1, self.height as usize);
            for x in 0..dw {
                let x0 = (x as f32 * sx) as usize;
                let x1 = (((x + 1) as f32 * sx).ceil() as usize).clamp(x0 + 1, self.width as usize);
                let mut sum = 0.0f32;
                let mut cnt = 0.0f32;
                for yy in y0..y1 {
                    let row = yy * self.width as usize;
                    for xx in x0..x1 {
                        sum += self.data[row + xx];
                        cnt += 1.0;
                    }
                }
                out[(y * dw + x) as usize] = sum / cnt.max(1.0);
            }
        }
        GrayPlane {
            width: dw,
            height: dh,
            data: out,
        }
    }

    fn std_dev(&self) -> f32 {
        if self.data.is_empty() {
            return 0.0;
        }
        let n = self.data.len() as f32;
        let mean = self.data.iter().sum::<f32>() / n;
        let var = self.data.iter().map(|v| (v - mean) * (v - mean)).sum::<f32>() / n;
        var.sqrt()
    }
}

pub fn load_embedded_catch_template() -> Option<GrayPlane> {
    const BYTES: &[u8] = include_bytes!("../assets/catch_prompt.png");
    let img = image::load_from_memory(BYTES).ok()?.to_luma8();
    let (w, h) = img.dimensions();
    let data = img.into_raw().into_iter().map(|v| v as f32).collect();
    Some(GrayPlane {
        width: w,
        height: h,
        data,
    })
}

fn extract_gray_crop(frame: &FrameBgra, crop: CropBox) -> Option<GrayPlane> {
    if frame.is_empty() {
        return None;
    }
    let x1 = crop.x1.min(frame.width);
    let y1 = crop.y1.min(frame.height);
    let x2 = crop.x2.min(frame.width);
    let y2 = crop.y2.min(frame.height);
    if x2 <= x1 || y2 <= y1 {
        return None;
    }
    let cw = x2 - x1;
    let ch = y2 - y1;
    let mut data = Vec::with_capacity((cw as usize) * (ch as usize));
    let stride = (frame.width as usize) * 4;
    for y in y1 as usize..y2 as usize {
        let row = y * stride;
        for x in x1 as usize..x2 as usize {
            let idx = row + x * 4;
            let b = frame.data[idx] as f32;
            let g = frame.data[idx + 1] as f32;
            let r = frame.data[idx + 2] as f32;
            data.push(0.114 * b + 0.587 * g + 0.299 * r);
        }
    }
    Some(GrayPlane {
        width: cw,
        height: ch,
        data,
    })
}

#[inline]
fn ncc_at(img: &GrayPlane, tpl: &GrayPlane, tpl_mean: f32, tpl_norm: f32, ox: usize, oy: usize) -> f32 {
    let iw = img.width as usize;
    let tw = tpl.width as usize;
    let th = tpl.height as usize;
    let n = (tw * th) as f32;

    let mut sum = 0.0f32;
    let mut sum_sq = 0.0f32;
    let mut dot = 0.0f32;
    for ty in 0..th {
        let i_row = (oy + ty) * iw + ox;
        let t_row = ty * tw;
        for tx in 0..tw {
            let iv = img.data[i_row + tx];
            let tv = tpl.data[t_row + tx] - tpl_mean;
            sum += iv;
            sum_sq += iv * iv;
            dot += iv * tv;
        }
    }
    let img_var = (sum_sq - (sum * sum) / n).max(0.0);
    let denom = img_var.sqrt() * tpl_norm;
    if denom < 1e-3 {
        return 0.0;
    }
    dot / denom
}

/// Pure-Rust multi-scale normalized cross-correlation (~1-2 ms, <0.5% CPU).
pub fn detect_catch_scaled(
    frame: &FrameBgra,
    crop: CropBox,
    template: &GrayPlane,
    height_scale: f32,
) -> f32 {
    let Some(mut img) = extract_gray_crop(frame, crop) else {
        return 0.0;
    };
    if img.std_dev() < 1.0 || template.std_dev() < 1.0 {
        return 0.0;
    }

    let mut downscale = 1.0f32;
    if img.width > 520 {
        downscale = 520.0 / img.width as f32;
        let nw = 520u32;
        let nh = ((img.height as f32 * downscale).round() as u32).max(1);
        img = img.resize(nw, nh);
    }

    let base_scale = (height_scale * downscale).max(0.12);
    let mut best = 0.0f32;

    for mult in [0.90f32, 1.00f32, 1.10f32] {
        let scale = base_scale * mult;
        let tw = ((template.width as f32 * scale).round() as u32).max(8);
        let th = ((template.height as f32 * scale).round() as u32).max(6);
        if tw >= img.width || th >= img.height {
            continue;
        }
        let tpl = template.resize(tw, th);
        let n = tpl.data.len() as f32;
        let tpl_mean = tpl.data.iter().sum::<f32>() / n;
        let tpl_norm = tpl
            .data
            .iter()
            .map(|v| (v - tpl_mean) * (v - tpl_mean))
            .sum::<f32>()
            .sqrt();
        if tpl_norm < 1e-3 {
            continue;
        }

        let max_x = (img.width - tw) as usize;
        let max_y = (img.height - th) as usize;

        // Coarse stride-2 sweep, then refine locally around top candidate.
        let mut top_score = -1.0f32;
        let mut top_xy = (0usize, 0usize);
        let mut oy = 0usize;
        while oy <= max_y {
            let mut ox = 0usize;
            while ox <= max_x {
                let s = ncc_at(&img, &tpl, tpl_mean, tpl_norm, ox, oy);
                if s > top_score {
                    top_score = s;
                    top_xy = (ox, oy);
                }
                ox += 2;
            }
            oy += 2;
        }

        let ry_start = top_xy.1.saturating_sub(2);
        let ry_end = (top_xy.1 + 2).min(max_y);
        let rx_start = top_xy.0.saturating_sub(2);
        let rx_end = (top_xy.0 + 2).min(max_x);
        for ry in ry_start..=ry_end {
            for rx in rx_start..=rx_end {
                let s = ncc_at(&img, &tpl, tpl_mean, tpl_norm, rx, ry);
                if s.is_finite() && s > best {
                    best = s;
                }
            }
        }
    }

    (best * 100.0).clamp(0.0, 100.0)
}
