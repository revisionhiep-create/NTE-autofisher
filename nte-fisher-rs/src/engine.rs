use crate::auto_seller::{
    compute_next_sell_target, peek_city_stamina, run_auto_sell, SellResult, StaminaReading,
};
use crate::capture::{FrameCapturer, WindowInfo};
use crate::input::{InputDriver, Steer, VK_F};
use crate::ocr::run_native_ocr;
use crate::settings::{region_to_window_local, FisherConfig, YuikiSettings};
use crate::vision::{
    compute_auto_layout, compute_steering, detect_bite, detect_catch_scaled, detect_minigame,
    scaled_bite_threshold, scaled_steering_params, CropBox, GrayPlane,
};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

#[derive(Debug, Clone)]
pub struct EngineSnapshot {
    pub state: String,
    pub fish_caught: u32,
    pub bite_px: usize,
    pub catch_pct: f32,
    pub green_span: Option<(u32, u32)>,
    pub steer: Steer,
    pub fps: f32,
    pub stamina_text: String,
    pub next_sell_in: Option<u32>,
}

impl Default for EngineSnapshot {
    fn default() -> Self {
        Self {
            state: "STOPPED".into(),
            fish_caught: 0,
            bite_px: 0,
            catch_pct: 0.0,
            green_span: None,
            steer: Steer::None,
            fps: 0.0,
            stamina_text: "—".into(),
            next_sell_in: None,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum State {
    CheckingStamina,
    Casting,
    WaitingBite,
    Hooked,
    Minigame,
    DismissingCatch,
    Selling,
    Stopped,
}

impl State {
    fn as_str(&self) -> &'static str {
        match self {
            State::CheckingStamina => "CHECKING STAMINA",
            State::Casting => "CASTING",
            State::WaitingBite => "WAITING BITE",
            State::Hooked => "HOOKED",
            State::Minigame => "MINIGAME",
            State::DismissingCatch => "DISMISSING CATCH",
            State::Selling => "SELLING",
            State::Stopped => "STOPPED",
        }
    }
}

pub struct EngineHooks<'a> {
    pub window_info: &'a dyn Fn(isize) -> Option<WindowInfo>,
    pub peek_fn: &'a mut dyn FnMut(isize, &mut dyn FrameCapturer, &mut dyn InputDriver, &str, Option<&GrayPlane>, &AtomicBool, &dyn Fn(&str)) -> Option<StaminaReading>,
    pub sell_fn: &'a mut dyn FnMut(isize, &mut dyn FrameCapturer, &mut dyn InputDriver, bool, &str, bool, Option<&GrayPlane>, &AtomicBool, &dyn Fn(&str)) -> SellResult,
    pub on_log: &'a dyn Fn(&str),
    pub on_status: &'a dyn Fn(EngineSnapshot),
}

pub fn run_fishing_loop(
    hwnd: isize,
    settings: &YuikiSettings,
    config: &FisherConfig,
    catch_template: Option<&GrayPlane>,
    stop_flag: Arc<AtomicBool>,
    capturer: &mut dyn FrameCapturer,
    input: &mut dyn InputDriver,
    hooks: &mut EngineHooks<'_>,
) {
    let mut state = State::Casting;
    let mut fish_caught = 0u32;
    let mut fish_since_sell = 0u32;
    let mut last_stamina: Option<StaminaReading> = None;
    let mut observed_rate: Option<f32> = None;
    let mut stamina_text = "—".to_string();
    let mut next_sell_in: Option<u32> = None;

    let mut wait_bite_started = Instant::now();
    let mut last_lingering_check = Instant::now();
    let mut cast_ignore_bite_until = Instant::now();
    let mut hooked_started = Instant::now();
    let mut dismiss_started = Instant::now();
    let mut catch_first_seen: Option<Instant> = None;
    let mut dismiss_clicked = false;
    let mut dismiss_retries = 0u32;
    let mut last_catch_check = Instant::now() - Duration::from_secs(10);
    let mut last_catch_matched = false;
    let mut last_catch_pct = 0.0f32;
    let mut last_bite_px = 0usize;
    let mut last_green_span: Option<(u32, u32)> = None;
    let mut last_yellow_x: Option<f32> = None;
    let mut missing_green_frames = 0u32;
    let mut last_warn = Instant::now() - Duration::from_secs(10);
    let mut last_emit = Instant::now() - Duration::from_secs(10);
    let mut frame_counter = 0u32;
    let mut fps_start = Instant::now();
    let mut fps = 0.0f32;

    let emit = |force: bool,
                state: State,
                fish_caught: u32,
                bite_px: usize,
                catch_pct: f32,
                green_span: Option<(u32, u32)>,
                steer: Steer,
                fps: f32,
                stamina_text: &str,
                next_sell_in: Option<u32>,
                last_emit: &mut Instant,
                on_status: &dyn Fn(EngineSnapshot)| {
        let now = Instant::now();
        if !force && now.duration_since(*last_emit) < Duration::from_millis(80) {
            return;
        }
        *last_emit = now;
        on_status(EngineSnapshot {
            state: state.as_str().into(),
            fish_caught,
            bite_px,
            catch_pct,
            green_span,
            steer,
            fps,
            stamina_text: stamina_text.to_string(),
            next_sell_in,
        });
    };

    let wait_interruptible = |ms: u64| -> bool {
        let mut rem = ms;
        while rem > 0 {
            if stop_flag.load(Ordering::Relaxed) {
                return true;
            }
            let step = rem.min(50);
            thread::sleep(Duration::from_millis(step));
            rem -= step;
        }
        stop_flag.load(Ordering::Relaxed)
    };

    (hooks.on_log)(if config.auto_detect_regions {
        "Auto-fisher started (Native Rust + Windows OCR). Press F6 to stop."
    } else {
        "Auto-fisher started (Manual Yuiki Regions). Press F6 to stop."
    });

    // Startup City Stamina peek so we stop immediately if already 0.
    if config.auto_sell_enabled && config.sell_for_city_stamina && config.peek_stamina_on_start {
        state = State::CheckingStamina;
        emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, input.current_steer(), fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
        if let Some(st) = (hooks.peek_fn)(
            hwnd,
            capturer,
            input,
            &config.store_open_key,
            catch_template,
            &stop_flag,
            hooks.on_log,
        ) {
            last_stamina = Some(st);
            stamina_text = format!("{}/{}", st.current, st.maximum);
            (hooks.on_log)(&format!("Starting City Stamina: {stamina_text}"));
            if st.current == 0 {
                (hooks.on_log)("City Stamina is already 0 — stopping automatically!");
                input.release_all();
                emit(true, State::Stopped, fish_caught, 0, 0.0, None, Steer::None, 0.0, &stamina_text, Some(0), &mut last_emit, hooks.on_status);
                return;
            }
        }
        state = State::Casting;
    }

    emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, input.current_steer(), fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);

    while !stop_flag.load(Ordering::Relaxed) {
        let loop_start = Instant::now();
        let Some(info) = (hooks.window_info)(hwnd) else {
            input.release_all();
            (hooks.on_log)("NTE window closed or missing. Stopping.");
            break;
        };
        if info.is_minimized {
            input.release_all();
            if loop_start.duration_since(last_warn) >= Duration::from_secs(5) {
                (hooks.on_log)("NTE window is minimized — restore it (can stay behind other windows).");
                last_warn = loop_start;
            }
            wait_interruptible(500);
            continue;
        }
        input.set_options(config.wake_window, config.cursor_assist_click);

        if state == State::Casting {
            input.release_all();
            last_green_span = None;
            last_yellow_x = None;
            input.tap_key(VK_F, 100);
            let now = Instant::now();
            wait_bite_started = now;
            last_lingering_check = now;
            cast_ignore_bite_until = now + Duration::from_millis(800);
            state = State::WaitingBite;
            (hooks.on_log)("Cast F");
            emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, Steer::None, fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
            if wait_interruptible(200) {
                break;
            }
            continue;
        }

        let frame = match capturer.capture(hwnd) {
            (Some(f), _) => f,
            (None, err) => {
                if loop_start.duration_since(last_warn) >= Duration::from_secs(5) {
                    if err == 5 {
                        (hooks.on_log)("Capture blocked (err=5). Run NTE Auto-Fisher.exe as Administrator.");
                    } else {
                        (hooks.on_log)(&format!("Capture returned no frame (err={err}). Retrying..."));
                    }
                    last_warn = loop_start;
                }
                wait_interruptible(250);
                continue;
            }
        };

        frame_counter += 1;
        let fps_dt = fps_start.elapsed().as_secs_f32();
        if fps_dt >= 1.0 {
            fps = frame_counter as f32 / fps_dt;
            frame_counter = 0;
            fps_start = Instant::now();
        }

        let (w, h) = (frame.width, frame.height);
        let (mg_box, bite_box, catch_box, height_scale, bite_thr, track_margin, settle_zone, safe_click) =
            if config.auto_detect_regions {
                let layout = compute_auto_layout(w, h);
                let (tm, sz) = scaled_steering_params(settings.tracking_margin, settings.settle_zone, layout.height_scale);
                (
                    layout.minigame,
                    layout.bite,
                    layout.catch,
                    layout.height_scale,
                    scaled_bite_threshold(settings.bite_sensitivity, layout.height_scale),
                    tm,
                    sz,
                    layout.safe_click,
                )
            } else {
                let to_box = |r| -> CropBox {
                    if let Some((x1, y1, x2, y2)) =
                        region_to_window_local(r, info.client_left, info.client_top, w as i32, h as i32)
                    {
                        CropBox { x1, y1, x2, y2 }
                    } else {
                        CropBox { x1: 0, y1: 0, x2: 0, y2: 0 }
                    }
                };
                let sc = if let Some((x1, y1, x2, y2)) = region_to_window_local(
                    settings.safe_click_spot,
                    info.client_left,
                    info.client_top,
                    w as i32,
                    h as i32,
                ) {
                    (((x1 + x2) / 2) as i32, ((y1 + y2) / 2) as i32)
                } else {
                    (((w as f32 * 0.03) as i32).max(4), ((h as f32 * 0.05) as i32).max(4))
                };
                (
                    to_box(settings.minigame),
                    to_box(settings.bite),
                    to_box(settings.catch),
                    1.0,
                    settings.bite_sensitivity.max(10) as usize,
                    settings.tracking_margin as f32,
                    settings.settle_zone as f32,
                    sc,
                )
            };

        let mg = detect_minigame(
            &frame,
            mg_box,
            &settings.yellow_color,
            &settings.green_color,
            settings.saturation_floor_pct,
            height_scale,
        );
        let now = Instant::now();

        match state {
            State::WaitingBite => {
                let bite_px = detect_bite(&frame, bite_box, &settings.blue_color, settings.saturation_floor_pct);
                last_bite_px = bite_px;
                last_catch_pct = 0.0;
                last_green_span = if mg.active { Some((mg.green_left, mg.green_right)) } else { None };

                if mg.active {
                    state = State::Minigame;
                    missing_green_frames = 0;
                    last_yellow_x = mg.yellow_x;
                    (hooks.on_log)(&format!("Minigame ENTER (green={}-{})", mg.green_left, mg.green_right));
                    emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, input.current_steer(), fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
                } else if now >= cast_ignore_bite_until && bite_px >= bite_thr {
                    input.tap_key(VK_F, 100);
                    hooked_started = now;
                    state = State::Hooked;
                    (hooks.on_log)(&format!("Bite ({bite_px}/{bite_thr} px) -> Hook F"));
                    emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, input.current_steer(), fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
                } else if now.duration_since(wait_bite_started) >= Duration::from_secs(5)
                    && now.duration_since(last_lingering_check) >= Duration::from_millis(3500)
                {
                    last_lingering_check = now;
                    if let Some(tpl) = catch_template {
                        let score = detect_catch_scaled(&frame, catch_box, tpl, height_scale);
                        if score >= config.catch_threshold_pct {
                            last_catch_pct = score;
                            (hooks.on_log)(&format!(
                                "Smart retry: detected lingering catch ({score:.0}%) while waiting -> tap F (no mouse) & re-cast"
                            ));
                            input.tap_key(VK_F, 100);
                            if wait_interruptible(800) {
                                break;
                            }
                            dismiss_clicked = true;
                            dismiss_retries = 0;
                            dismiss_started = Instant::now();
                            catch_first_seen = None;
                            last_catch_check = Instant::now() - Duration::from_secs(10);
                            last_catch_matched = false;
                            state = State::DismissingCatch;
                            emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, input.current_steer(), fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
                        }
                    }
                } else if now.duration_since(wait_bite_started) >= Duration::from_secs(settings.stuck_timeout.max(5) as u64) {
                    (hooks.on_log)("Stuck timeout reached -> clicking safe spot & re-casting");
                    input.click_client(safe_click.0, safe_click.1);
                    wait_interruptible(500);
                    state = State::Casting;
                    emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, input.current_steer(), fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
                }
            }
            State::Hooked => {
                if mg.active {
                    state = State::Minigame;
                    missing_green_frames = 0;
                    last_yellow_x = mg.yellow_x;
                    (hooks.on_log)(&format!("Minigame ENTER (green={}-{})", mg.green_left, mg.green_right));
                    emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, input.current_steer(), fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
                } else if now.duration_since(hooked_started) >= Duration::from_millis(3500) {
                    (hooks.on_log)("Minigame bar did not appear after hook; resuming bite watch.");
                    state = State::WaitingBite;
                    wait_bite_started = now;
                    last_lingering_check = now;
                    emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, input.current_steer(), fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
                }
            }
            State::Minigame => {
                if mg.active {
                    missing_green_frames = 0;
                    last_green_span = Some((mg.green_left, mg.green_right));
                    let (steer, ny) = compute_steering(&mg, input.current_steer(), last_yellow_x, track_margin, settle_zone);
                    last_yellow_x = Some(ny);
                    input.set_steer(steer);
                } else {
                    missing_green_frames += 1;
                    if missing_green_frames >= 5 {
                        input.release_all();
                        last_green_span = None;
                        fish_caught += 1;
                        fish_since_sell += 1;
                        dismiss_started = now;
                        catch_first_seen = None;
                        dismiss_clicked = false;
                        dismiss_retries = 0;
                        last_catch_check = now - Duration::from_secs(10);
                        last_catch_matched = false;
                        state = State::DismissingCatch;
                        (hooks.on_log)(&format!("Minigame EXIT (fish #{fish_caught}) -> waiting for catch popup"));
                        emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, Steer::None, fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
                    }
                }
            }
            State::DismissingCatch => {
                let elapsed = now.duration_since(dismiss_started).as_secs_f64();
                if now.duration_since(last_catch_check) >= Duration::from_millis(350) {
                    last_catch_check = now;
                    if let Some(tpl) = catch_template {
                        let score = detect_catch_scaled(&frame, catch_box, tpl, height_scale);
                        last_catch_pct = score;
                        last_catch_matched = score >= config.catch_threshold_pct;
                    } else {
                        last_catch_pct = 0.0;
                        last_catch_matched = false;
                    }
                    if last_catch_matched {
                        if catch_first_seen.is_none() {
                            catch_first_seen = Some(now);
                        }
                    } else {
                        catch_first_seen = None;
                    }
                }

                let upcoming_sell_target = compute_next_sell_target(
                    config.sell_every_n_fish,
                    last_stamina.map(|s| s.current),
                    observed_rate,
                );
                let will_sell_after =
                    config.auto_sell_enabled && fish_since_sell >= upcoming_sell_target;

                if !dismiss_clicked {
                    let is_matched = last_catch_matched
                        && catch_first_seen
                            .is_some_and(|t| now.duration_since(t).as_secs_f64() >= 0.6);
                    let timed_out = elapsed >= config.dismiss_fallback_seconds;
                    if is_matched {
                        if will_sell_after {
                            (hooks.on_log)(&format!(
                                "Dismissing catch before sell (catch match {:.0}%) -> click ({}, {})",
                                last_catch_pct, safe_click.0, safe_click.1
                            ));
                            input.click_client(safe_click.0, safe_click.1);
                        } else {
                            (hooks.on_log)(&format!(
                                "Dismissing catch (catch match {:.0}%) -> tap F (no mouse)",
                                last_catch_pct
                            ));
                            input.tap_key(VK_F, 100);
                        }
                        dismiss_clicked = true;
                        dismiss_started = now;
                        catch_first_seen = None;
                        last_catch_check = now - Duration::from_secs(10);
                        emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, Steer::None, fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
                    } else if timed_out {
                        (hooks.on_log)(&format!(
                            "Dismissing catch (fallback timer {elapsed:.1}s) -> click ({}, {})",
                            safe_click.0, safe_click.1
                        ));
                        input.click_client(safe_click.0, safe_click.1);
                        dismiss_clicked = true;
                        dismiss_started = now;
                        catch_first_seen = None;
                        last_catch_check = now - Duration::from_secs(10);
                        emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, Steer::None, fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
                    }
                } else if dismiss_retries < 5 && elapsed >= 0.9 && last_catch_matched {
                    dismiss_retries += 1;
                    if will_sell_after {
                        (hooks.on_log)(&format!(
                            "Catch still visible before sell ({:.0}%) -> retry click {dismiss_retries}/5 ({}, {})",
                            last_catch_pct, safe_click.0, safe_click.1
                        ));
                        input.click_client(safe_click.0, safe_click.1);
                    } else {
                        (hooks.on_log)(&format!(
                            "Catch still visible ({:.0}%) -> retry tap F {dismiss_retries}/5",
                            last_catch_pct
                        ));
                        input.tap_key(VK_F, 100);
                    }
                    dismiss_started = now;
                    catch_first_seen = None;
                    last_catch_check = now - Duration::from_secs(10);
                } else if elapsed >= (settings.action_transition_delay_ms as f64 / 1000.0).max(0.9)
                    && !last_catch_matched
                {
                    let sell_target = compute_next_sell_target(
                        config.sell_every_n_fish,
                        last_stamina.map(|s| s.current),
                        observed_rate,
                    );
                    next_sell_in = if config.auto_sell_enabled {
                        Some(sell_target.saturating_sub(fish_since_sell))
                    } else {
                        None
                    };

                    if config.auto_sell_enabled && fish_since_sell >= sell_target {
                        state = State::Selling;
                        emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, Steer::None, fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
                        (hooks.on_log)("Opening Fish Hold to auto-sell...");
                        let res = (hooks.sell_fn)(
                            hwnd,
                            capturer,
                            input,
                            config.sell_for_city_stamina,
                            &config.store_open_key,
                            config.use_quick_sell,
                            catch_template,
                            &stop_flag,
                            hooks.on_log,
                        );
                        if res.stamina_spent > 0 && fish_since_sell > 0 {
                            observed_rate = Some(res.stamina_spent as f32 / fish_since_sell as f32);
                        }
                        fish_since_sell = 0;
                        if let Some(sn) = res.stamina_after {
                            last_stamina = Some(sn);
                            stamina_text = format!("{}/{}", sn.current, sn.maximum);
                        }
                        let next_t = compute_next_sell_target(
                            config.sell_every_n_fish,
                            last_stamina.map(|s| s.current),
                            observed_rate,
                        );
                        next_sell_in = Some(next_t);
                        (hooks.on_log)(&format!(
                            "Sell done ({}) | City Stamina: {stamina_text} | Next sell in ~{next_t} fish",
                            res.reason
                        ));
                        emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, Steer::None, fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
                        if config.sell_for_city_stamina && res.stamina_depleted {
                            (hooks.on_log)("City Stamina reached 0 — stopping auto-fisher automatically!");
                            break;
                        }
                    }
                    state = State::Casting;
                    emit(true, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, Steer::None, fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
                }
            }
            _ => {}
        }

        emit(false, state, fish_caught, last_bite_px, last_catch_pct, last_green_span, input.current_steer(), fps, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);

        let target_hz = if state == State::Minigame {
            settings.update_rate.max(10).min(config.max_fps.max(10))
        } else {
            8
        };
        let budget = Duration::from_secs_f64(1.0 / target_hz as f64);
        let used = loop_start.elapsed();
        if used < budget {
            thread::sleep(budget - used);
        }
    }

    input.release_all();
    emit(true, State::Stopped, fish_caught, last_bite_px, last_catch_pct, None, Steer::None, 0.0, &stamina_text, next_sell_in, &mut last_emit, hooks.on_status);
    (hooks.on_log)("Auto-fisher stopped.");
}

pub fn default_run_auto_sell(
    hwnd: isize,
    capturer: &mut dyn FrameCapturer,
    input: &mut dyn InputDriver,
    use_city_stamina: bool,
    store_open_key: &str,
    use_quick_sell: bool,
    catch_template: Option<&GrayPlane>,
    stop_flag: &AtomicBool,
    log: &dyn Fn(&str),
) -> SellResult {
    run_auto_sell(
        hwnd,
        capturer,
        input,
        use_city_stamina,
        store_open_key,
        use_quick_sell,
        100,
        catch_template,
        Some(stop_flag),
        log,
    )
}

pub fn default_peek_stamina(
    hwnd: isize,
    capturer: &mut dyn FrameCapturer,
    input: &mut dyn InputDriver,
    store_open_key: &str,
    catch_template: Option<&GrayPlane>,
    stop_flag: &AtomicBool,
    log: &dyn Fn(&str),
) -> Option<StaminaReading> {
    peek_city_stamina(
        hwnd,
        capturer,
        input,
        store_open_key,
        catch_template,
        Some(stop_flag),
        log,
    )
}

pub fn run_ocr_diagnostic(
    hwnd: isize,
    settings: &YuikiSettings,
    catch_template: Option<&GrayPlane>,
) -> String {
    let mut cap = crate::capture::FastWindowCapturer::new();
    let frame = match cap.capture(hwnd) {
        (Some(f), _) => f,
        (None, err) => {
            return if err == 5 {
                "OCR Scan failed: Access Denied (err=5). Run as Administrator.".into()
            } else {
                format!("OCR Scan failed: no frame (err={err}).")
            };
        }
    };
    let layout = compute_auto_layout(frame.width, frame.height);
    let mg = detect_minigame(
        &frame,
        layout.minigame,
        &settings.yellow_color,
        &settings.green_color,
        settings.saturation_floor_pct,
        layout.height_scale,
    );
    let bite_px = detect_bite(
        &frame,
        layout.bite,
        &settings.blue_color,
        settings.saturation_floor_pct,
    );
    let bite_thr = scaled_bite_threshold(settings.bite_sensitivity, layout.height_scale);
    let catch_pct = catch_template
        .map(|tpl| detect_catch_scaled(&frame, layout.catch, tpl, layout.height_scale))
        .unwrap_or(0.0);
    let ocr_count = run_native_ocr(&frame, 1280).map(|v| v.len()).unwrap_or(0);
    format!(
        "Scan {}×{} | Bite: {bite_px}/{bite_thr} px | Minigame: {} | Catch tpl: {catch_pct:.0}% | Native OCR lines: {ocr_count}",
        frame.width,
        frame.height,
        if mg.active {
            format!("ACTIVE {}-{}", mg.green_left, mg.green_right)
        } else {
            "off".into()
        }
    )
}
