use crate::capture::{FrameBgra, FrameCapturer};
use crate::input::{InputDriver, VK_ESCAPE, VK_Q, VK_R};
use crate::ocr::{is_catch_dismiss_text, normalize_ocr_text, run_native_ocr, OcrLine};
use crate::vision::{compute_auto_layout, detect_catch_scaled, GrayPlane};
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::Duration;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct StaminaReading {
    pub current: u32,
    pub maximum: u32,
}

#[derive(Debug, Clone)]
pub struct SellResult {
    pub fish_sold: u32,
    pub stamina_before: Option<StaminaReading>,
    pub stamina_after: Option<StaminaReading>,
    pub stamina_depleted: bool,
    pub reason: String,
    pub stamina_spent: u32,
}

pub fn game_content_rect_16_9(win_w: u32, win_h: u32) -> (i32, i32, u32, u32) {
    let w = win_w.max(1);
    let h = win_h.max(1);
    let base_aspect = 16.0f64 / 9.0;
    if (w as f64 / h as f64) >= base_aspect {
        let ch = h;
        let cw = ((ch as f64 * base_aspect).round() as u32).min(w);
        let left = ((w - cw) / 2) as i32;
        (left, 0, cw, ch)
    } else {
        let cw = w;
        let ch = ((cw as f64 / base_aspect).round() as u32).min(h);
        let top = ((h - ch) / 2) as i32;
        (0, top, cw, ch)
    }
}

pub fn compute_fish_hold_tab_point(win_w: u32, win_h: u32) -> (i32, i32) {
    let (left, top, cw, ch) = game_content_rect_16_9(win_w, win_h);
    (
        left + (cw as f32 * 0.072).round() as i32,
        top + (ch as f32 * 0.382).round() as i32,
    )
}

pub fn compute_close_menu_point(win_w: u32, win_h: u32) -> (i32, i32) {
    (
        (win_w.max(1) as f32 * 0.955).round() as i32,
        (win_h.max(1) as f32 * 0.058).round() as i32,
    )
}

pub fn compute_next_sell_target(
    sell_every_n_fish: u32,
    remaining_stamina: Option<u32>,
    observed_stamina_per_fish: Option<f32>,
) -> u32 {
    let base = sell_every_n_fish.max(1);
    let Some(rem) = remaining_stamina else {
        return base;
    };
    if rem == 0 {
        return base;
    }
    if let Some(rate) = observed_stamina_per_fish {
        if rate > 0.0 {
            let needed = (rem as f32 / rate).ceil() as u32;
            return needed.clamp(1, base);
        }
    }
    base
}

fn parse_pair_slash(text: &str) -> Option<(u32, u32)> {
    let bytes = text.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'/' {
            let mut l = i;
            while l > 0 && bytes[l - 1].is_ascii_whitespace() {
                l -= 1;
            }
            let l_end = l;
            while l > 0 && bytes[l - 1].is_ascii_digit() {
                l -= 1;
            }
            let mut r = i + 1;
            while r < bytes.len() && bytes[r].is_ascii_whitespace() {
                r += 1;
            }
            let r_start = r;
            while r < bytes.len() && bytes[r].is_ascii_digit() {
                r += 1;
            }
            if l < l_end && r_start < r {
                if let (Ok(cur), Ok(mut max)) = (
                    text[l..l_end].parse::<u32>(),
                    text[r_start..r].parse::<u32>(),
                ) {
                    // Windows OCR sometimes merges the circular '+' icon beside the stamina cap as a trailing '0' (e.g. "700+ -> 7000").
                    if max >= 2000 && max % 10 == 0 && (max / 10) >= 50 && cur <= (max / 10) * 2 {
                        max /= 10;
                    }
                    if max >= 50 && cur <= max * 2 {
                        return Some((cur, max));
                    }
                }
            }
        }
        i += 1;
    }
    None
}

pub fn parse_city_stamina(lines: &[OcrLine], img_w: u32, img_h: u32) -> Option<StaminaReading> {
    if img_w == 0 || img_h == 0 {
        return None;
    }
    for line in lines {
        if line.center_x < img_w as f32 * 0.70 || line.center_y > img_h as f32 * 0.14 {
            continue;
        }
        if let Some((cur, max)) = parse_pair_slash(&line.text) {
            return Some(StaminaReading {
                current: cur,
                maximum: max,
            });
        }
    }
    None
}

pub fn find_ocr_button<'a>(
    lines: &'a [OcrLine],
    targets: &[&str],
    img_w: u32,
    img_h: u32,
    region_norm: Option<(f32, f32, f32, f32)>,
    exact: bool,
) -> Option<&'a OcrLine> {
    if img_w == 0 || img_h == 0 {
        return None;
    }
    let norm_targets: Vec<String> = targets
        .iter()
        .map(|t| normalize_ocr_text(t))
        .filter(|s| !s.is_empty())
        .collect();

    for line in lines {
        let nx = line.center_x / img_w as f32;
        let ny = line.center_y / img_h as f32;
        if let Some((x1, y1, x2, y2)) = region_norm {
            if nx < x1 || nx > x2 || ny < y1 || ny > y2 {
                continue;
            }
        }
        let norm = normalize_ocr_text(&line.text);
        if norm.is_empty() {
            continue;
        }
        let matched = if exact {
            norm_targets.iter().any(|t| norm == *t)
        } else {
            norm_targets.iter().any(|t| norm.contains(t.as_str()))
        };
        if matched {
            return Some(line);
        }
    }
    None
}

pub fn has_fish_selected(lines: &[OcrLine], img_w: u32, img_h: u32) -> bool {
    find_ocr_button(
        lines,
        &["selling price", "survives for"],
        img_w,
        img_h,
        Some((0.60, 0.18, 0.98, 0.85)),
        false,
    )
    .is_some()
}

fn is_fish_hold_open(lines: &[OcrLine], img_w: u32, img_h: u32) -> bool {
    find_ocr_button(
        lines,
        &["fish hold"],
        img_w,
        img_h,
        Some((0.08, 0.16, 0.45, 0.34)),
        false,
    )
    .is_some()
}

fn is_fish_market_open(lines: &[OcrLine], img_w: u32, img_h: u32) -> bool {
    find_ocr_button(
        lines,
        &["fish market"],
        img_w,
        img_h,
        Some((0.08, 0.16, 0.50, 0.34)),
        false,
    )
    .is_some()
}

fn has_dismiss_overlay(
    frame: Option<&FrameBgra>,
    lines: &[OcrLine],
    w: u32,
    h: u32,
    catch_template: Option<&GrayPlane>,
) -> bool {
    if lines.iter().any(|ln| is_catch_dismiss_text(&ln.text)) {
        return true;
    }
    if let (Some(f), Some(tpl)) = (frame, catch_template) {
        let layout = compute_auto_layout(w, h);
        if detect_catch_scaled(f, layout.catch, tpl, layout.height_scale) >= 55.0 {
            return true;
        }
    }
    false
}

fn right_pane_signature(lines: &[OcrLine], img_w: u32) -> String {
    let mut parts = Vec::new();
    for ln in lines {
        if ln.center_x >= img_w as f32 * 0.60 {
            let n = normalize_ocr_text(&ln.text);
            if !n.is_empty() {
                parts.push(n);
            }
        }
    }
    parts.join("|")
}

fn open_key_vk(key: &str) -> (u32, &'static str) {
    if key.trim().eq_ignore_ascii_case("R") {
        (VK_R, "R")
    } else {
        (VK_Q, "Q")
    }
}

fn sleep_interruptible(ms: u64, stop_flag: Option<&AtomicBool>, sleep_fn: &dyn Fn(u64)) -> bool {
    let mut rem = ms;
    while rem > 0 {
        if stop_flag.is_some_and(|f| f.load(Ordering::Relaxed)) {
            return true;
        }
        let step = rem.min(50);
        sleep_fn(step);
        rem -= step;
    }
    stop_flag.is_some_and(|f| f.load(Ordering::Relaxed))
}

fn close_menu(
    hwnd: isize,
    capturer: &mut dyn FrameCapturer,
    input: &mut dyn InputDriver,
    last_frame: Option<&FrameBgra>,
    last_lines: &[OcrLine],
    last_w: u32,
    last_h: u32,
    catch_template: Option<&GrayPlane>,
    ocr_fn: &dyn Fn(&FrameBgra) -> Vec<OcrLine>,
    log: &dyn Fn(&str),
    sleep_fn: &dyn Fn(u64),
) {
    if !last_lines.is_empty() && has_dismiss_overlay(last_frame, last_lines, last_w, last_h, catch_template) {
        let sx = (last_w as f32 * 0.03).round() as i32;
        let sy = (last_h as f32 * 0.05).round() as i32;
        log(&format!("Dismissing overlay before closing menu -> click ({sx}, {sy})"));
        input.click_client(sx, sy);
        sleep_fn(600);
    }

    input.tap_key(VK_ESCAPE, 100);
    sleep_fn(600);

    for _ in 0..2 {
        let (Some(frame), _) = capturer.capture(hwnd) else {
            return;
        };
        let (cw, ch) = (frame.width, frame.height);
        let clines = ocr_fn(&frame);
        if has_dismiss_overlay(Some(&frame), &clines, cw, ch, catch_template) {
            let sx = (cw as f32 * 0.03).round() as i32;
            let sy = (ch as f32 * 0.05).round() as i32;
            log(&format!("Dismissing overlay before closing menu -> click ({sx}, {sy})"));
            input.click_client(sx, sy);
            sleep_fn(600);
            continue;
        }
        if is_fish_hold_open(&clines, cw, ch) || is_fish_market_open(&clines, cw, ch) {
            let (cx, cy) = compute_close_menu_point(cw, ch);
            log(&format!("Menu still open -> clicking X ({cx}, {cy})"));
            input.click_client(cx, cy);
            sleep_fn(600);
            continue;
        }
        break;
    }
}

pub fn peek_city_stamina(
    hwnd: isize,
    capturer: &mut dyn FrameCapturer,
    input: &mut dyn InputDriver,
    store_open_key: &str,
    catch_template: Option<&GrayPlane>,
    stop_flag: Option<&AtomicBool>,
    log: &dyn Fn(&str),
) -> Option<StaminaReading> {
    peek_city_stamina_with(
        hwnd,
        capturer,
        input,
        store_open_key,
        catch_template,
        stop_flag,
        log,
        &|f| run_native_ocr(f, 1400).unwrap_or_default(),
        &|ms| thread::sleep(Duration::from_millis(ms)),
    )
}

#[allow(clippy::too_many_arguments)]
pub fn peek_city_stamina_with(
    hwnd: isize,
    capturer: &mut dyn FrameCapturer,
    input: &mut dyn InputDriver,
    store_open_key: &str,
    catch_template: Option<&GrayPlane>,
    stop_flag: Option<&AtomicBool>,
    log: &dyn Fn(&str),
    ocr_fn: &dyn Fn(&FrameBgra) -> Vec<OcrLine>,
    sleep_fn: &dyn Fn(u64),
) -> Option<StaminaReading> {
    let (vk, label) = open_key_vk(store_open_key);
    let (Some(mut frame), _) = capturer.capture(hwnd) else {
        return None;
    };
    let mut lines = ocr_fn(&frame);
    let mut opened = false;

    if !is_fish_hold_open(&lines, frame.width, frame.height)
        && !is_fish_market_open(&lines, frame.width, frame.height)
    {
        log(&format!("Checking City Stamina ({label})..."));
        input.tap_key(vk, 100);
        if sleep_interruptible(850, stop_flag, sleep_fn) {
            if let (Some(nf), _) = capturer.capture(hwnd) {
                let nl = ocr_fn(&nf);
                if is_fish_hold_open(&nl, nf.width, nf.height)
                    || is_fish_market_open(&nl, nf.width, nf.height)
                {
                    close_menu(hwnd, capturer, input, Some(&nf), &nl, nf.width, nf.height, catch_template, ocr_fn, log, sleep_fn);
                }
            }
            return None;
        }
        let (Some(new_frame), _) = capturer.capture(hwnd) else {
            return None;
        };
        frame = new_frame;
        lines = ocr_fn(&frame);
        if is_fish_hold_open(&lines, frame.width, frame.height)
            || is_fish_market_open(&lines, frame.width, frame.height)
        {
            opened = true;
        } else {
            return None;
        }
    }

    let stamina = parse_city_stamina(&lines, frame.width, frame.height);
    if opened {
        close_menu(hwnd, capturer, input, Some(&frame), &lines, frame.width, frame.height, catch_template, ocr_fn, log, sleep_fn);
    }
    stamina
}

#[allow(clippy::too_many_arguments)]
pub fn run_auto_sell(
    hwnd: isize,
    capturer: &mut dyn FrameCapturer,
    input: &mut dyn InputDriver,
    use_city_stamina: bool,
    store_open_key: &str,
    use_quick_sell: bool,
    max_fish_per_trip: u32,
    catch_template: Option<&GrayPlane>,
    stop_flag: Option<&AtomicBool>,
    log: &dyn Fn(&str),
) -> SellResult {
    run_auto_sell_with(
        hwnd,
        capturer,
        input,
        use_city_stamina,
        store_open_key,
        use_quick_sell,
        max_fish_per_trip,
        catch_template,
        stop_flag,
        log,
        &|f| run_native_ocr(f, 1400).unwrap_or_default(),
        &|ms| thread::sleep(Duration::from_millis(ms)),
    )
}

#[allow(clippy::too_many_arguments)]
pub fn run_auto_sell_with(
    hwnd: isize,
    capturer: &mut dyn FrameCapturer,
    input: &mut dyn InputDriver,
    use_city_stamina: bool,
    store_open_key: &str,
    use_quick_sell: bool,
    max_fish_per_trip: u32,
    catch_template: Option<&GrayPlane>,
    stop_flag: Option<&AtomicBool>,
    log: &dyn Fn(&str),
    ocr_fn: &dyn Fn(&FrameBgra) -> Vec<OcrLine>,
    sleep_fn: &dyn Fn(u64),
) -> SellResult {
    let (vk, label) = open_key_vk(store_open_key);
    let (Some(mut frame), _) = capturer.capture(hwnd) else {
        log("Auto-sell failed: could not capture NTE window.");
        return SellResult {
            fish_sold: 0,
            stamina_before: None,
            stamina_after: None,
            stamina_depleted: false,
            reason: "capture_failed".into(),
            stamina_spent: 0,
        };
    };
    let mut lines = ocr_fn(&frame);
    let mut opened_menu = false;

    if !is_fish_hold_open(&lines, frame.width, frame.height)
        && !is_fish_market_open(&lines, frame.width, frame.height)
    {
        for attempt in 0..2 {
            if attempt == 0 {
                log(&format!("Opening fishing menu ({label})..."));
            } else {
                log(&format!("Retrying fishing menu ({label})..."));
            }
            input.tap_key(vk, 100);
            if sleep_interruptible(900, stop_flag, sleep_fn) {
                return SellResult {
                    fish_sold: 0,
                    stamina_before: None,
                    stamina_after: None,
                    stamina_depleted: false,
                    reason: "stopped".into(),
                    stamina_spent: 0,
                };
            }
            let (Some(nf), _) = capturer.capture(hwnd) else {
                return SellResult {
                    fish_sold: 0,
                    stamina_before: None,
                    stamina_after: None,
                    stamina_depleted: false,
                    reason: "capture_failed".into(),
                    stamina_spent: 0,
                };
            };
            frame = nf;
            lines = ocr_fn(&frame);
            if is_fish_hold_open(&lines, frame.width, frame.height)
                || is_fish_market_open(&lines, frame.width, frame.height)
            {
                opened_menu = true;
                break;
            }
            if attempt == 0 && sleep_interruptible(500, stop_flag, sleep_fn) {
                return SellResult {
                    fish_sold: 0,
                    stamina_before: None,
                    stamina_after: None,
                    stamina_depleted: false,
                    reason: "stopped".into(),
                    stamina_spent: 0,
                };
            }
        }
    }

    if is_fish_market_open(&lines, frame.width, frame.height)
        && !is_fish_hold_open(&lines, frame.width, frame.height)
    {
        let (tx, ty) = compute_fish_hold_tab_point(frame.width, frame.height);
        log(&format!("Switching from Fish Market to Fish Hold tab ({tx}, {ty})..."));
        input.click_client(tx, ty);
        opened_menu = true;
        if sleep_interruptible(700, stop_flag, sleep_fn) {
            close_menu(hwnd, capturer, input, Some(&frame), &lines, frame.width, frame.height, catch_template, ocr_fn, log, sleep_fn);
            return SellResult {
                fish_sold: 0,
                stamina_before: None,
                stamina_after: None,
                stamina_depleted: false,
                reason: "stopped".into(),
                stamina_spent: 0,
            };
        }
        let (Some(nf), _) = capturer.capture(hwnd) else {
            close_menu(hwnd, capturer, input, None, &[], frame.width, frame.height, catch_template, ocr_fn, log, sleep_fn);
            return SellResult {
                fish_sold: 0,
                stamina_before: None,
                stamina_after: None,
                stamina_depleted: false,
                reason: "capture_failed".into(),
                stamina_spent: 0,
            };
        };
        frame = nf;
        lines = ocr_fn(&frame);
    }

    if !is_fish_hold_open(&lines, frame.width, frame.height) {
        log("Could not open Fish Hold screen. Make sure you are in the fishing pose.");
        // Never press Esc when no menu is open — Esc exits NTE's fishing pose!
        if opened_menu && is_fish_market_open(&lines, frame.width, frame.height) {
            close_menu(hwnd, capturer, input, Some(&frame), &lines, frame.width, frame.height, catch_template, ocr_fn, log, sleep_fn);
        }
        return SellResult {
            fish_sold: 0,
            stamina_before: None,
            stamina_after: None,
            stamina_depleted: false,
            reason: "fish_hold_not_found".into(),
            stamina_spent: 0,
        };
    }

    let stamina_before = parse_city_stamina(&lines, frame.width, frame.height);
    let mut stamina_now = stamina_before;
    if let Some(sb) = stamina_before {
        log(&format!("City Stamina: {}/{}", sb.current, sb.maximum));
    } else {
        log("City Stamina readout not detected; selling available unlocked fish.");
    }

    let result = (|| -> SellResult {
        if use_city_stamina && stamina_before.is_some_and(|s| s.current == 0) {
            return SellResult {
                fish_sold: 0,
                stamina_before,
                stamina_after: stamina_before,
                stamina_depleted: true,
                reason: "city_stamina_already_zero".into(),
                stamina_spent: 0,
            };
        }

        // Fast bulk path: QUICK SELL with delayed reward overlay dismissal.
        if use_quick_sell && has_fish_selected(&lines, frame.width, frame.height) {
            let qs_xy = find_ocr_button(
                &lines,
                &["quick sell", "quicksell"],
                frame.width,
                frame.height,
                Some((0.42, 0.80, 0.70, 0.96)),
                false,
            )
            .map(|b| (b.center_x.round() as i32, b.center_y.round() as i32));

            if let Some((qx, qy)) = qs_xy {
                let prev_sig = right_pane_signature(&lines, frame.width);
                log("Clicking QUICK SELL...");
                input.click_client(qx, qy);
                if sleep_interruptible(600, stop_flag, sleep_fn) {
                    return SellResult {
                        fish_sold: 0,
                        stamina_before,
                        stamina_after: stamina_now,
                        stamina_depleted: false,
                        reason: "stopped".into(),
                        stamina_spent: 0,
                    };
                }

                let mut confirmed = false;
                if let (Some(nf), _) = capturer.capture(hwnd) {
                    frame = nf;
                    lines = ocr_fn(&frame);
                    let confirm_btn = find_ocr_button(
                        &lines,
                        &["confirm", "ok", "yes", "sell all"],
                        frame.width,
                        frame.height,
                        Some((0.25, 0.30, 0.88, 0.92)),
                        true,
                    )
                    .map(|b| (b.text.clone(), b.center_x.round() as i32, b.center_y.round() as i32));

                    if let Some((txt, cx, cy)) = confirm_btn {
                        confirmed = true;
                        log(&format!("Confirming Quick Sell ({txt})..."));
                        input.click_client(cx, cy);
                        if sleep_interruptible(650, stop_flag, sleep_fn) {
                            return SellResult {
                                fish_sold: 0,
                                stamina_before,
                                stamina_after: stamina_now,
                                stamina_depleted: false,
                                reason: "stopped".into(),
                                stamina_spent: 0,
                            };
                        }
                    }

                    // Poll up to 6 times until reward overlay is dismissed and Fish Hold returns.
                    for _ in 0..6 {
                        let (Some(pf), _) = capturer.capture(hwnd) else {
                            break;
                        };
                        frame = pf;
                        lines = ocr_fn(&frame);
                        if has_dismiss_overlay(Some(&frame), &lines, frame.width, frame.height, catch_template) {
                            let sx = (frame.width as f32 * 0.03).round() as i32;
                            let sy = (frame.height as f32 * 0.05).round() as i32;
                            log(&format!("Dismissing Quick Sell reward popup -> click ({sx}, {sy})"));
                            input.click_client(sx, sy);
                            if sleep_interruptible(650, stop_flag, sleep_fn) {
                                return SellResult {
                                    fish_sold: 0,
                                    stamina_before,
                                    stamina_after: stamina_now,
                                    stamina_depleted: false,
                                    reason: "stopped".into(),
                                    stamina_spent: 0,
                                };
                            }
                            continue;
                        }
                        let modal_xy = find_ocr_button(
                            &lines,
                            &["confirm", "ok", "yes", "sell all"],
                            frame.width,
                            frame.height,
                            Some((0.25, 0.30, 0.88, 0.92)),
                            true,
                        )
                        .map(|b| (b.text.clone(), b.center_x.round() as i32, b.center_y.round() as i32));
                        if let Some((txt, cx, cy)) = modal_xy {
                            confirmed = true;
                            log(&format!("Confirming Quick Sell ({txt})..."));
                            input.click_client(cx, cy);
                            if sleep_interruptible(600, stop_flag, sleep_fn) {
                                return SellResult {
                                    fish_sold: 0,
                                    stamina_before,
                                    stamina_after: stamina_now,
                                    stamina_depleted: false,
                                    reason: "stopped".into(),
                                    stamina_spent: 0,
                                };
                            }
                            continue;
                        }
                        if is_fish_hold_open(&lines, frame.width, frame.height) {
                            break;
                        }
                        if sleep_interruptible(600, stop_flag, sleep_fn) {
                            return SellResult {
                                fish_sold: 0,
                                stamina_before,
                                stamina_after: stamina_now,
                                stamina_depleted: false,
                                reason: "stopped".into(),
                                stamina_spent: 0,
                            };
                        }
                    }

                    stamina_now = parse_city_stamina(&lines, frame.width, frame.height);
                    let new_sig = right_pane_signature(&lines, frame.width);
                    let fish_gone = !has_fish_selected(&lines, frame.width, frame.height);
                    let delta = match (stamina_before, stamina_now) {
                        (Some(b), Some(a)) => b.current.saturating_sub(a.current),
                        _ => 0,
                    };
                    if confirmed || delta > 0 || fish_gone || new_sig != prev_sig {
                        let depleted = use_city_stamina && stamina_now.is_some_and(|s| s.current == 0);
                        let est_sold = if delta > 0 { (delta / 6).max(1) } else { 1 };
                        if let Some(sn) = stamina_now {
                            log(&format!(
                                "Quick Sell complete | City Stamina: {}/{} (-{delta})",
                                sn.current, sn.maximum
                            ));
                        } else {
                            log("Quick Sell complete (Fish Hold cleared).");
                        }
                        return SellResult {
                            fish_sold: est_sold,
                            stamina_before,
                            stamina_after: stamina_now,
                            stamina_depleted: depleted,
                            reason: if depleted {
                                "city_stamina_depleted".into()
                            } else {
                                "quick_sell_complete".into()
                            },
                            stamina_spent: delta,
                        };
                    }
                    log("Quick Sell did not trigger a sale; falling back to single Sell...");
                }
            }
        }

        // Single-fish Sell fallback loop.
        let mut fish_sold = 0u32;
        let mut no_change = 0u32;
        let mut empty_retry = false;
        let mut stamina_depleted = false;
        let mut reason = "limit_reached".to_string();

        while fish_sold < max_fish_per_trip {
            if stop_flag.is_some_and(|f| f.load(Ordering::Relaxed)) {
                reason = "stopped".into();
                break;
            }
            let mut sell_xy = find_ocr_button(
                &lines,
                &["sell"],
                frame.width,
                frame.height,
                Some((0.65, 0.80, 0.96, 0.96)),
                true,
            )
            .map(|b| (b.center_x.round() as i32, b.center_y.round() as i32));

            if sell_xy.is_none() && has_fish_selected(&lines, frame.width, frame.height) {
                // Retry with a 2x upscaled crop on the Sell button pill for sharper Windows OCR.
                let crop = crate::vision::CropBox {
                    x1: (frame.width as f32 * 0.72) as u32,
                    y1: (frame.height as f32 * 0.84) as u32,
                    x2: (frame.width as f32 * 0.92) as u32,
                    y2: (frame.height as f32 * 0.94) as u32,
                };
                if let Ok(sub) = crate::ocr::run_native_ocr_crop(&frame, crop, 2) {
                    sell_xy = find_ocr_button(
                        &sub,
                        &["sell"],
                        frame.width,
                        frame.height,
                        Some((0.65, 0.80, 0.96, 0.96)),
                        true,
                    )
                    .map(|b| (b.center_x.round() as i32, b.center_y.round() as i32));
                }
            }

            if sell_xy.is_none() || !has_fish_selected(&lines, frame.width, frame.height) {
                if fish_sold >= 1 && !empty_retry {
                    empty_retry = true;
                    if sleep_interruptible(600, stop_flag, sleep_fn) {
                        reason = "stopped".into();
                        break;
                    }
                    if let (Some(nf), _) = capturer.capture(hwnd) {
                        frame = nf;
                        lines = ocr_fn(&frame);
                        stamina_now = parse_city_stamina(&lines, frame.width, frame.height);
                        continue;
                    }
                }
                reason = "fish_hold_empty".into();
                log("No unlocked sellable fish left in Fish Hold.");
                break;
            }
            empty_retry = false;

            let (sx, sy) = sell_xy.unwrap();
            let prev_stamina = stamina_now;
            let prev_sig = right_pane_signature(&lines, frame.width);

            input.click_client(sx, sy);
            if sleep_interruptible(450, stop_flag, sleep_fn) {
                reason = "stopped".into();
                break;
            }
            let (Some(nf), _) = capturer.capture(hwnd) else {
                reason = "capture_failed".into();
                break;
            };
            frame = nf;
            lines = ocr_fn(&frame);

            if let Some((cx, cy)) = find_ocr_button(
                &lines,
                &["confirm", "ok", "yes"],
                frame.width,
                frame.height,
                Some((0.25, 0.30, 0.75, 0.80)),
                false,
            )
            .map(|b| (b.center_x.round() as i32, b.center_y.round() as i32))
            {
                input.click_client(cx, cy);
                if sleep_interruptible(450, stop_flag, sleep_fn) {
                    reason = "stopped".into();
                    break;
                }
                if let (Some(nf2), _) = capturer.capture(hwnd) {
                    frame = nf2;
                    lines = ocr_fn(&frame);
                }
            }

            if has_dismiss_overlay(Some(&frame), &lines, frame.width, frame.height, catch_template) {
                let dx = (frame.width as f32 * 0.03).round() as i32;
                let dy = (frame.height as f32 * 0.05).round() as i32;
                input.click_client(dx, dy);
                if sleep_interruptible(450, stop_flag, sleep_fn) {
                    reason = "stopped".into();
                    break;
                }
                if let (Some(nf2), _) = capturer.capture(hwnd) {
                    frame = nf2;
                    lines = ocr_fn(&frame);
                }
            }

            stamina_now = parse_city_stamina(&lines, frame.width, frame.height);
            let new_sig = right_pane_signature(&lines, frame.width);
            let fish_gone = !has_fish_selected(&lines, frame.width, frame.height);
            let dropped = match (prev_stamina, stamina_now) {
                (Some(p), Some(n)) if n.current < p.current => Some(p.current - n.current),
                _ => None,
            };

            if let Some(delta) = dropped {
                fish_sold += 1;
                no_change = 0;
                let sn = stamina_now.unwrap();
                log(&format!(
                    "Sold fish #{fish_sold} | City Stamina: {}/{} (-{delta})",
                    sn.current, sn.maximum
                ));
            } else if new_sig != prev_sig || fish_gone {
                fish_sold += 1;
                no_change = 0;
                log(&format!("Sold fish #{fish_sold}"));
            } else {
                no_change += 1;
                log(&format!("Sell click did not register ({no_change}/3); retrying..."));
                if no_change >= 3 {
                    reason = "no_change_detected".into();
                    break;
                }
            }

            if use_city_stamina && stamina_now.is_some_and(|s| s.current == 0) {
                stamina_depleted = true;
                reason = "city_stamina_depleted".into();
                log("City Stamina reached 0!");
                break;
            }
        }

        let spent = match (stamina_before, stamina_now) {
            (Some(b), Some(a)) => b.current.saturating_sub(a.current),
            _ => 0,
        };
        SellResult {
            fish_sold,
            stamina_before,
            stamina_after: stamina_now,
            stamina_depleted,
            reason,
            stamina_spent: spent,
        }
    })();

    close_menu(
        hwnd,
        capturer,
        input,
        Some(&frame),
        &lines,
        frame.width,
        frame.height,
        catch_template,
        ocr_fn,
        log,
        sleep_fn,
    );
    result
}
