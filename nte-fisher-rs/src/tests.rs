//! Unit and real-screenshot integration tests for NTE Auto-Fisher (Rust).

use crate::auto_seller::{
    compute_fish_hold_tab_point, compute_next_sell_target, find_ocr_button, has_fish_selected,
    parse_city_stamina, peek_city_stamina_with, run_auto_sell_with, StaminaReading,
};
use crate::capture::{find_nte_window, FrameBgra, FrameCapturer, WindowInfo};
use crate::engine::{run_fishing_loop, EngineHooks};
use crate::input::{
    make_key_lparam, make_mouse_lparam, wait_for_idle_mouse_with, InputDriver, Steer, VK_ESCAPE,
    VK_F, VK_Q,
};
use crate::ocr::{run_native_ocr, OcrLine};
use crate::settings::{load_yuiki_settings_or_defaults, FisherConfig, Region, region_to_window_local};
use crate::vision::{
    compute_auto_layout, compute_steering, detect_bite, detect_catch_scaled, detect_minigame,
    load_embedded_catch_template, CropBox, MinigameReading,
};
use image::imageops::FilterType;
use std::path::PathBuf;
use std::sync::atomic::AtomicBool;
use std::sync::Arc;

fn load_bgra(path: &std::path::Path) -> FrameBgra {
    let img = image::open(path).expect("failed to open image").to_rgba8();
    let (w, h) = img.dimensions();
    let mut data = img.into_raw();
    for px in data.chunks_exact_mut(4) {
        px.swap(0, 2); // RGBA -> BGRA
    }
    FrameBgra {
        width: w,
        height: h,
        data,
    }
}

fn appdata_yuiki() -> Option<PathBuf> {
    std::env::var_os("APPDATA").map(|p| PathBuf::from(p).join("Yuiki FQOL"))
}

fn catch_template_path() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("assets")
        .join("catch_prompt.png")
}

fn load_rgba_or_synthetic_bite() -> image::RgbaImage {
    if let Some(base) = appdata_yuiki() {
        let p = base.join("captures").join("bite.png");
        if let Ok(img) = image::open(p) {
            return img.to_rgba8();
        }
    }
    let mut img = image::RgbaImage::from_pixel(160, 160, image::Rgba([20, 25, 35, 255]));
    for y in 40..100 {
        for x in 40..100 {
            img.put_pixel(x, y, image::Rgba([32, 123, 251, 255]));
        }
    }
    img
}

fn load_rgba_or_synthetic_minigame() -> image::RgbaImage {
    if let Some(base) = appdata_yuiki() {
        let p = base.join("captures").join("minigame.png");
        if let Ok(img) = image::open(p) {
            return img.to_rgba8();
        }
    }
    let mut img = image::RgbaImage::from_pixel(1067, 40, image::Rgba([20, 25, 35, 255]));
    for y in 8..32 {
        for x in 715..=935 {
            img.put_pixel(x, y, image::Rgba([46, 211, 178, 255]));
        }
        for x in 525..=535 {
            img.put_pixel(x, y, image::Rgba([254, 247, 162, 255]));
        }
    }
    img
}

fn rgba_to_bgra(img: image::RgbaImage) -> FrameBgra {
    let (w, h) = img.dimensions();
    let mut data = img.into_raw();
    for px in data.chunks_exact_mut(4) {
        px.swap(0, 2); // RGBA -> BGRA
    }
    FrameBgra {
        width: w,
        height: h,
        data,
    }
}

fn project_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).parent().unwrap().to_path_buf()
}

fn make_line(text: &str, nx: f32, ny: f32, w: u32, h: u32) -> OcrLine {
    OcrLine {
        text: text.into(),
        center_x: nx * w as f32,
        center_y: ny * h as f32,
    }
}

fn fish_hold_lines(cur: u32, name: &str) -> Vec<OcrLine> {
    vec![
        make_line("Fish Hold", 0.18, 0.25, 1280, 720),
        make_line(&format!("{cur}/700"), 0.84, 0.05, 1280, 720),
        make_line(name, 0.72, 0.26, 1280, 720),
        make_line("Selling Price: 10", 0.82, 0.74, 1280, 720),
        make_line("Sell", 0.82, 0.89, 1280, 720),
    ]
}

struct DummyCap {
    frame: FrameBgra,
}

impl FrameCapturer for DummyCap {
    fn capture(&mut self, _hwnd: isize) -> (Option<FrameBgra>, u32) {
        (Some(self.frame.clone()), 0)
    }
}

#[derive(Default)]
struct DummyInput {
    steer: Option<Steer>,
    taps: Vec<u32>,
    clicks: Vec<(i32, i32)>,
}

impl InputDriver for DummyInput {
    fn current_steer(&self) -> Steer {
        self.steer.unwrap_or(Steer::None)
    }
    fn set_options(&mut self, _w: bool, _c: bool) {}
    fn tap_key(&mut self, vk: u32, _ms: u64) -> bool {
        self.taps.push(vk);
        true
    }
    fn set_steer(&mut self, dir: Steer) {
        self.steer = Some(dir);
    }
    fn click_client(&mut self, x: i32, y: i32) -> bool {
        self.clicks.push((x, y));
        true
    }
    fn release_all(&mut self) {
        self.steer = Some(Steer::None);
    }
}

#[test]
fn test_find_nte_window_ignores_chrome_and_fisher() {
    let wins = vec![
        WindowInfo {
            hwnd: 1,
            pid: 10,
            process_name: "chrome.exe".into(),
            title: "NTE-Drive-Calculator Neverness to Everness - Google Chrome".into(),
            client_left: 0,
            client_top: 0,
            client_width: 1920,
            client_height: 1080,
            is_minimized: false,
        },
        WindowInfo {
            hwnd: 2,
            pid: 20,
            process_name: "NTE Auto-Fisher.exe".into(),
            title: "NTE Auto-Fisher".into(),
            client_left: 0,
            client_top: 0,
            client_width: 560,
            client_height: 560,
            is_minimized: false,
        },
        WindowInfo {
            hwnd: 3,
            pid: 30,
            process_name: "HTGame.exe".into(),
            title: "NTE  ".into(),
            client_left: 0,
            client_top: 0,
            client_width: 1280,
            client_height: 720,
            is_minimized: false,
        },
    ];
    let found = find_nte_window(&wins).expect("should find HTGame.exe");
    assert_eq!(found.hwnd, 3);
}

#[test]
fn test_lparam_helpers() {
    assert_eq!(make_key_lparam(b'A' as u32, false, Some(0x1E)), (1 | (0x1E << 16)) as isize);
    let up = make_key_lparam(b'A' as u32, true, Some(0x1E)) as u32;
    assert_eq!(up, 1 | (0x1E << 16) | (1 << 30) | (1 << 31));
    assert_eq!(make_mouse_lparam(123, 456), ((456 << 16) | 123) as isize);
}

#[test]
fn test_region_to_window_local() {
    assert_eq!(
        region_to_window_local(Region { x: 500, y: 300, w: 200, h: 100 }, 400, 250, 1920, 1080),
        Some((100, 50, 300, 150))
    );
    assert_eq!(
        region_to_window_local(Region { x: 0, y: 0, w: 0, h: 0 }, 0, 0, 1280, 720),
        None
    );
}

#[test]
fn test_real_bite_and_minigame_detection() {
    let (settings, _) = load_yuiki_settings_or_defaults();
    let bite_pos = rgba_to_bgra(load_rgba_or_synthetic_bite());
    let bite_crop = CropBox { x1: 0, y1: 0, x2: bite_pos.width, y2: bite_pos.height };
    assert!(detect_bite(&bite_pos, bite_crop, &settings.blue_color, settings.saturation_floor_pct) >= 1500);

    let bite_neg = load_bgra(&project_root().join("test_output").join("bite.png"));
    let neg_crop = CropBox { x1: 0, y1: 0, x2: bite_neg.width, y2: bite_neg.height };
    assert!(detect_bite(&bite_neg, neg_crop, &settings.blue_color, settings.saturation_floor_pct) < 50);

    let mg_img = rgba_to_bgra(load_rgba_or_synthetic_minigame());
    let mg_crop = CropBox { x1: 0, y1: 0, x2: mg_img.width, y2: mg_img.height };
    let r = detect_minigame(
        &mg_img,
        mg_crop,
        &settings.yellow_color,
        &settings.green_color,
        settings.saturation_floor_pct,
        1.0,
    );
    assert!(r.active);
    assert!((710..=725).contains(&r.green_left), "green_left={}", r.green_left);
    assert!((925..=940).contains(&r.green_right), "green_right={}", r.green_right);
    let yx = r.yellow_x.expect("yellow marker should be found");
    assert!((520.0..=540.0).contains(&yx), "yellow_x={yx}");
}

#[test]
fn test_real_catch_template_scaled_across_resolutions() {
    let tpl = load_embedded_catch_template().expect("embedded catch_prompt.png");
    let tpl_img = image::open(catch_template_path()).unwrap().to_rgba8();

    for (w, h) in [(1280u32, 720u32), (1920, 1080), (3840, 1600)] {
        let layout = compute_auto_layout(w, h);
        let hs = layout.height_scale;
        let tw = ((tpl_img.width() as f32 * hs).round() as u32).max(8);
        let th = ((tpl_img.height() as f32 * hs).round() as u32).max(6);
        let scaled = image::imageops::resize(&tpl_img, tw, th, FilterType::Triangle);

        let bw = layout.catch.x2 - layout.catch.x1;
        let bh = layout.catch.y2 - layout.catch.y1;
        let mut frame = FrameBgra {
            width: w,
            height: h,
            data: vec![40u8; (w as usize) * (h as usize) * 4],
        };
        let ox = layout.catch.x1 + (bw - tw) / 2;
        let oy = layout.catch.y1 + (bh - th) / 2;
        for y in 0..th {
            for x in 0..tw {
                let p = scaled.get_pixel(x, y);
                let idx = (((oy + y) * w + (ox + x)) as usize) * 4;
                frame.data[idx] = p[2];
                frame.data[idx + 1] = p[1];
                frame.data[idx + 2] = p[0];
                frame.data[idx + 3] = 255;
            }
        }
        let score = detect_catch_scaled(&frame, layout.catch, &tpl, hs);
        assert!(score >= 80.0, "Low score at {w}x{h}: {score:.1}");
    }

    let neg = load_bgra(&project_root().join("test_output").join("nte_preview.png"));
    let layout_neg = compute_auto_layout(neg.width, neg.height);
    let neg_score = detect_catch_scaled(&neg, layout_neg.catch, &tpl, layout_neg.height_scale);
    assert!(neg_score < 35.0, "False positive score={neg_score:.1}");
}

#[test]
fn test_windows_native_ocr_on_real_sell_captures() {
    let is_ci = std::env::var_os("CI").is_some();
    for fname in ["sell_screen_20261229_104654.png", "sell_screen_20261229_105552.png"] {
        let frame = load_bgra(&project_root().join("sell_captures").join(fname));
        let lines = match run_native_ocr(&frame, 1400) {
            Ok(l) => l,
            Err(e) if is_ci && e.starts_with("OcrEngine:") => {
                println!("Skipping Windows OCR assertion on CI runner without OCR language pack: {e}");
                return;
            }
            Err(e) => panic!("Windows native OCR failed: {e}"),
        };
        println!("{fname} lines: {:?}", lines.iter().map(|l| (&l.text, l.center_x / frame.width as f32, l.center_y / frame.height as f32)).collect::<Vec<_>>());
    }
    for fname in ["sell_screen_20261229_104654.png", "sell_screen_20261229_105552.png"] {
        let frame = load_bgra(&project_root().join("sell_captures").join(fname));
        let lines = run_native_ocr(&frame, 1400).expect("Windows native OCR failed");
        let stamina = parse_city_stamina(&lines, frame.width, frame.height);
        assert_eq!(
            stamina,
            Some(StaminaReading {
                current: 670,
                maximum: 700
            }),
            "{fname} OCR lines: {:?}",
            lines.iter().map(|l| &l.text).collect::<Vec<_>>()
        );
    }

    let hold = load_bgra(&project_root().join("sell_captures").join("sell_screen_20261229_105552.png"));
    let lines = run_native_ocr(&hold, 1400).expect("Windows native OCR failed");
    assert!(find_ocr_button(&lines, &["fish hold"], hold.width, hold.height, Some((0.08, 0.16, 0.45, 0.34)), false).is_some());
    assert!(has_fish_selected(&lines, hold.width, hold.height));
    assert!(find_ocr_button(&lines, &["quick sell", "quicksell"], hold.width, hold.height, Some((0.42, 0.80, 0.70, 0.96)), false).is_some());
    // Single Sell button may be low-contrast; cropped 2x upscale OCR reads it cleanly!
    let sell_crop = CropBox {
        x1: (hold.width as f32 * 0.72) as u32,
        y1: (hold.height as f32 * 0.84) as u32,
        x2: (hold.width as f32 * 0.92) as u32,
        y2: (hold.height as f32 * 0.94) as u32,
    };
    let sell_lines = crate::ocr::run_native_ocr_crop(&hold, sell_crop, 2).expect("crop OCR failed");
    assert!(
        find_ocr_button(&sell_lines, &["sell"], hold.width, hold.height, Some((0.65, 0.80, 0.96, 0.96)), true).is_some(),
        "sell_lines={sell_lines:?}"
    );
}

#[test]
fn test_compute_steering_and_next_sell_target() {
    let r_left = MinigameReading { active: true, green_left: 400, green_right: 600, yellow_x: Some(440.0), green_px: 2000, yellow_px: 100 };
    assert_eq!(compute_steering(&r_left, Steer::None, None, 60.0, 40.0).0, Steer::Right);
    let r_right = MinigameReading { active: true, green_left: 400, green_right: 600, yellow_x: Some(560.0), green_px: 2000, yellow_px: 100 };
    assert_eq!(compute_steering(&r_right, Steer::None, None, 60.0, 40.0).0, Steer::Left);
    let r_hold = MinigameReading { active: true, green_left: 400, green_right: 600, yellow_x: Some(470.0), green_px: 2000, yellow_px: 100 };
    assert_eq!(compute_steering(&r_hold, Steer::Right, Some(440.0), 60.0, 40.0).0, Steer::Right);
    assert_eq!(compute_steering(&r_hold, Steer::None, Some(440.0), 60.0, 40.0).0, Steer::None);

    assert_eq!(compute_next_sell_target(50, Some(634), Some(6.0)), 50);
    assert_eq!(compute_next_sell_target(50, Some(34), Some(6.0)), 6);
    assert_eq!(compute_next_sell_target(50, Some(34), None), 50);
}

#[test]
fn test_quick_sell_delayed_reward_popup_and_close() {
    let mut seq = vec![
        vec![], // closed -> press Q
        vec![make_line("Fish Market", 0.22, 0.25, 1280, 720), make_line("628/700", 0.84, 0.05, 1280, 720)],
        {
            let mut v = fish_hold_lines(628, "Fish A");
            v.push(make_line("QUICKSELL", 0.553, 0.896, 1280, 720));
            v
        },
        vec![make_line("Confirm", 0.61, 0.67, 1280, 720)],
        vec![], // transient animation
        vec![make_line("Click an empty area to dismiss", 0.50, 0.90, 1280, 720)],
        vec![make_line("Fish Hold", 0.18, 0.25, 1280, 720), make_line("610/700", 0.84, 0.05, 1280, 720)],
        vec![], // closed after Esc
    ];
    let idx = std::cell::Cell::new(0usize);
    let ocr_fn = |_: &FrameBgra| -> Vec<OcrLine> {
        let i = idx.get();
        idx.set(i + 1);
        seq[i.min(seq.len() - 1)].clone()
    };
    let mut cap = DummyCap {
        frame: FrameBgra {
            width: 1280,
            height: 720,
            data: vec![0; 1280 * 720 * 4],
        },
    };
    let mut inp = DummyInput::default();
    let logs = std::cell::RefCell::new(Vec::new());
    let res = run_auto_sell_with(
        1,
        &mut cap,
        &mut inp,
        true,
        "Q",
        true,
        100,
        None,
        None,
        &|m| logs.borrow_mut().push(m.to_string()),
        &ocr_fn,
        &|_| {},
    );
    assert_eq!(res.reason, "quick_sell_complete");
    assert_eq!(res.stamina_before, Some(StaminaReading { current: 628, maximum: 700 }));
    assert_eq!(res.stamina_after, Some(StaminaReading { current: 610, maximum: 700 }));
    assert_eq!(res.stamina_spent, 18);
    assert!(inp.taps.contains(&VK_Q));
    assert!(inp.clicks.contains(&compute_fish_hold_tab_point(1280, 720)));
    assert!(inp.clicks.contains(&(38, 36)));
    assert!(inp.taps.contains(&VK_ESCAPE));
    seq.clear();
}

#[test]
fn test_peek_stamina_and_engine_zero_stop() {
    let (settings, _) = load_yuiki_settings_or_defaults();
    let config = FisherConfig::default();
    let mut cap = DummyCap {
        frame: FrameBgra {
            width: 1280,
            height: 720,
            data: vec![0; 1280 * 720 * 4],
        },
    };
    let mut inp = DummyInput::default();
    let states = [
        vec![],
        vec![make_line("Fish Market", 0.22, 0.25, 1280, 720), make_line("0/700", 0.84, 0.05, 1280, 720)],
        vec![],
    ];
    let idx = std::cell::Cell::new(0usize);
    let ocr_fn = |_: &FrameBgra| -> Vec<OcrLine> {
        let i = idx.get();
        idx.set(i + 1);
        states[i.min(states.len() - 1)].clone()
    };
    let st = peek_city_stamina_with(1, &mut cap, &mut inp, "Q", None, None, &|_| {}, &ocr_fn, &|_| {});
    assert_eq!(st, Some(StaminaReading { current: 0, maximum: 700 }));

    let mut inp2 = DummyInput::default();
    let mut peek_fn = |_h: isize, _c: &mut dyn FrameCapturer, _i: &mut dyn InputDriver, _k: &str, _t: Option<&crate::vision::GrayPlane>, _s: &AtomicBool, _l: &dyn Fn(&str)| {
        Some(StaminaReading { current: 0, maximum: 700 })
    };
    let mut sell_fn = |_h: isize, _c: &mut dyn FrameCapturer, _i: &mut dyn InputDriver, _u: bool, _k: &str, _q: bool, _t: Option<&crate::vision::GrayPlane>, _s: &AtomicBool, _l: &dyn Fn(&str)| {
        panic!("should not sell when starting stamina is 0");
    };
    let win = WindowInfo {
        hwnd: 1,
        pid: 1,
        process_name: "HTGame.exe".into(),
        title: "NTE".into(),
        client_left: 0,
        client_top: 0,
        client_width: 1280,
        client_height: 720,
        is_minimized: false,
    };
    let mut hooks = EngineHooks {
        window_info: &|_| Some(win.clone()),
        peek_fn: &mut peek_fn,
        sell_fn: &mut sell_fn,
        on_log: &|_| {},
        on_status: &|_| {},
    };
    run_fishing_loop(
        1,
        &settings,
        &config,
        None,
        Arc::new(AtomicBool::new(false)),
        &mut cap,
        &mut inp2,
        &mut hooks,
    );
    assert!(!inp2.taps.contains(&VK_F));
}

#[test]
fn test_wait_for_idle_mouse_behavior() {
    // Case A: mouse moves for first 2 polls, then holds still -> exits shortly after quiet_ms.
    let positions = [(0, 0), (10, 0), (25, 0), (25, 0), (25, 0), (25, 0), (25, 0), (25, 0), (25, 0), (25, 0), (25, 0), (25, 0)];
    let mut idx = 0usize;
    let waited_a = wait_for_idle_mouse_with(
        1500,
        100,
        30,
        || {
            let p = positions[idx.min(positions.len() - 1)];
            idx += 1;
            Some(p)
        },
        || false,
        |_| {},
    );
    assert!(waited_a >= 120 && waited_a < 1500, "waited_a={waited_a}");

    // Case B: mouse button held for 3 polls, then released -> waits until release + quiet_ms.
    let mut btn_poll = 0usize;
    let waited_b = wait_for_idle_mouse_with(
        1500,
        100,
        30,
        || Some((100, 100)),
        || {
            btn_poll += 1;
            btn_poll <= 3
        },
        |_| {},
    );
    assert!(waited_b >= 180 && waited_b < 1500, "waited_b={waited_b}");

    // Case C: mouse keeps moving continuously -> capped at max_wait_ms.
    let mut move_x = 0i32;
    let waited_c = wait_for_idle_mouse_with(
        200,
        100,
        30,
        || {
            move_x += 20;
            Some((move_x, 0))
        },
        || false,
        |_| {},
    );
    assert_eq!(waited_c, 200);
}

#[test]
fn test_fishing_dismisses_catch_with_f_and_zero_clicks() {
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::time::{Duration, Instant};

    let (mut settings, _) = load_yuiki_settings_or_defaults();
    settings.action_transition_delay_ms = 100;
    settings.update_rate = 60;

    let mut config = FisherConfig::default();
    config.auto_sell_enabled = false;
    config.auto_detect_regions = true;
    config.dismiss_fallback_seconds = 10.0;

    let w = 1280u32;
    let h = 720u32;
    let layout = compute_auto_layout(w, h);
    let hs = layout.height_scale;

    let f_idle = FrameBgra {
        width: w,
        height: h,
        data: vec![30u8; (w as usize) * (h as usize) * 4],
    };

    let paste_rgba = |canvas: &mut FrameBgra, src: &image::RgbaImage, ox: u32, oy: u32| {
        for y in 0..src.height() {
            for x in 0..src.width() {
                if ox + x < canvas.width && oy + y < canvas.height {
                    let p = src.get_pixel(x, y);
                    let idx = (((oy + y) * canvas.width + (ox + x)) as usize) * 4;
                    canvas.data[idx] = p[2];
                    canvas.data[idx + 1] = p[1];
                    canvas.data[idx + 2] = p[0];
                    canvas.data[idx + 3] = 255;
                }
            }
        }
    };

    let bite_raw = load_rgba_or_synthetic_bite();
    let bite_s = image::imageops::resize(
        &bite_raw,
        ((bite_raw.width() as f32 * hs).round() as u32).max(1),
        ((bite_raw.height() as f32 * hs).round() as u32).max(1),
        FilterType::Triangle,
    );
    let mut f_bite = f_idle.clone();
    paste_rgba(&mut f_bite, &bite_s, layout.bite.x1 + 20, layout.bite.y1 + 20);

    let mg_raw = load_rgba_or_synthetic_minigame();
    let mg_s = image::imageops::resize(
        &mg_raw,
        ((mg_raw.width() as f32 * hs).round() as u32).max(1),
        ((mg_raw.height() as f32 * hs).round() as u32).max(1),
        FilterType::Triangle,
    );
    let mg_flip = image::imageops::flip_horizontal(&mg_s);
    let mut f_mg_left = f_idle.clone();
    paste_rgba(&mut f_mg_left, &mg_s, (w - mg_s.width()) / 2, layout.minigame.y1 + 20);
    let mut f_mg_right = f_idle.clone();
    paste_rgba(&mut f_mg_right, &mg_flip, (w - mg_flip.width()) / 2, layout.minigame.y1 + 20);

    let tpl = load_embedded_catch_template().expect("embedded catch_prompt.png");
    let tpl_raw = image::open(catch_template_path()).unwrap().to_rgba8();
    let tpl_s = image::imageops::resize(
        &tpl_raw,
        ((tpl_raw.width() as f32 * hs).round() as u32).max(8),
        ((tpl_raw.height() as f32 * hs).round() as u32).max(6),
        FilterType::Triangle,
    );
    let mut f_catch = f_idle.clone();
    paste_rgba(
        &mut f_catch,
        &tpl_s,
        layout.catch.x1 + (layout.catch.x2 - layout.catch.x1 - tpl_s.width()) / 2,
        layout.catch.y1 + (layout.catch.y2 - layout.catch.y1 - tpl_s.height()) / 2,
    );

    let stage = Arc::new(AtomicUsize::new(0));
    let cast_count = Arc::new(AtomicUsize::new(0));
    let stop_flag = Arc::new(AtomicBool::new(false));
    let start = Instant::now();

    struct StageCap {
        stage: Arc<AtomicUsize>,
        stop_flag: Arc<AtomicBool>,
        start: Instant,
        mg_frames: usize,
        f_idle: FrameBgra,
        f_bite: FrameBgra,
        f_mg_left: FrameBgra,
        f_mg_right: FrameBgra,
        f_catch: FrameBgra,
    }

    impl FrameCapturer for StageCap {
        fn capture(&mut self, _hwnd: isize) -> (Option<FrameBgra>, u32) {
            if self.start.elapsed() >= Duration::from_secs(15) {
                self.stop_flag.store(true, Ordering::Relaxed);
                return (Some(self.f_idle.clone()), 0);
            }
            let frame = match self.stage.load(Ordering::Relaxed) {
                0 => {
                    if self.start.elapsed() >= Duration::from_millis(950) {
                        self.f_bite.clone()
                    } else {
                        self.f_idle.clone()
                    }
                }
                1 => {
                    self.mg_frames += 1;
                    match self.mg_frames {
                        1 | 2 => self.f_mg_left.clone(),
                        3 => self.f_mg_right.clone(),
                        _ => {
                            self.stage.store(2, Ordering::Relaxed);
                            self.f_idle.clone()
                        }
                    }
                }
                2 => self.f_idle.clone(),
                3 => self.f_catch.clone(),
                _ => self.f_idle.clone(),
            };
            (Some(frame), 0)
        }
    }

    let mut cap = StageCap {
        stage: stage.clone(),
        stop_flag: stop_flag.clone(),
        start,
        mg_frames: 0,
        f_idle,
        f_bite,
        f_mg_left,
        f_mg_right,
        f_catch,
    };
    let mut inp = DummyInput::default();
    let logs = std::cell::RefCell::new(Vec::<String>::new());
    let win = WindowInfo {
        hwnd: 1,
        pid: 1,
        process_name: "HTGame.exe".into(),
        title: "NTE".into(),
        client_left: 0,
        client_top: 0,
        client_width: w,
        client_height: h,
        is_minimized: false,
    };

    let stage_log = stage.clone();
    let cast_log = cast_count.clone();
    let stop_log = stop_flag.clone();
    let on_log = |m: &str| {
        logs.borrow_mut().push(m.to_string());
        if m == "Cast F" {
            let n = cast_log.fetch_add(1, Ordering::Relaxed) + 1;
            if n >= 2 {
                stop_log.store(true, Ordering::Relaxed);
            }
        } else if m.starts_with("Bite (") {
            stage_log.store(1, Ordering::Relaxed);
        } else if m.starts_with("Minigame EXIT") {
            stage_log.store(3, Ordering::Relaxed);
        } else if m.starts_with("Dismissing catch") {
            stage_log.store(4, Ordering::Relaxed);
        }
    };

    let mut peek_fn = |_h: isize, _c: &mut dyn FrameCapturer, _i: &mut dyn InputDriver, _k: &str, _t: Option<&crate::vision::GrayPlane>, _s: &AtomicBool, _l: &dyn Fn(&str)| None;
    let mut sell_fn = |_h: isize, _c: &mut dyn FrameCapturer, _i: &mut dyn InputDriver, _u: bool, _k: &str, _q: bool, _t: Option<&crate::vision::GrayPlane>, _s: &AtomicBool, _l: &dyn Fn(&str)| {
        panic!("auto-sell disabled in this test");
    };
    let mut hooks = EngineHooks {
        window_info: &|_| Some(win.clone()),
        peek_fn: &mut peek_fn,
        sell_fn: &mut sell_fn,
        on_log: &on_log,
        on_status: &|_| {},
    };

    run_fishing_loop(
        1,
        &settings,
        &config,
        Some(&tpl),
        stop_flag,
        &mut cap,
        &mut inp,
        &mut hooks,
    );

    let f_taps = inp.taps.iter().filter(|&&k| k == VK_F).count();
    assert!(f_taps >= 4, "Expected >=4 F taps (cast+hook+dismiss+recast), got {f_taps}. Logs: {:?}", logs.borrow());
    assert!(inp.clicks.is_empty(), "Expected ZERO mouse clicks during fishing, got {:?}", inp.clicks);
    assert!(
        logs.borrow().iter().any(|l| l.contains("tap F (no mouse)")),
        "Expected 'tap F (no mouse)' log, got {:?}",
        logs.borrow()
    );
}

#[test]
fn test_auto_sell_never_presses_escape_when_menu_fails_to_open() {
    let mut cap = DummyCap {
        frame: FrameBgra {
            width: 1280,
            height: 720,
            data: vec![0; 1280 * 720 * 4],
        },
    };
    let empty_ocr = |_: &FrameBgra| -> Vec<OcrLine> { Vec::new() };

    let mut inp_sell = DummyInput::default();
    let res = run_auto_sell_with(
        1,
        &mut cap,
        &mut inp_sell,
        true,
        "Q",
        true,
        100,
        None,
        None,
        &|_| {},
        &empty_ocr,
        &|_| {},
    );
    assert_eq!(res.reason, "fish_hold_not_found");
    assert_eq!(inp_sell.taps.iter().filter(|&&k| k == VK_Q).count(), 2);
    assert!(!inp_sell.taps.contains(&VK_ESCAPE), "Must NEVER press Esc when menu failed to open!");
    assert!(inp_sell.clicks.is_empty());

    let mut inp_peek = DummyInput::default();
    let st = peek_city_stamina_with(1, &mut cap, &mut inp_peek, "Q", None, None, &|_| {}, &empty_ocr, &|_| {});
    assert_eq!(st, None);
    assert!(!inp_peek.taps.contains(&VK_ESCAPE), "Peek must NEVER press Esc when menu failed to open!");
    assert!(inp_peek.clicks.is_empty());
}

#[test]
fn test_can_start_worker_guard() {
    assert!(crate::gui::can_start_worker(false, false));
    assert!(!crate::gui::can_start_worker(true, false));
    assert!(!crate::gui::can_start_worker(false, true));
    assert!(!crate::gui::can_start_worker(true, true));
}

#[test]
fn test_default_log_path_matches_config_dir() {
    let cfg = crate::settings::default_config_path();
    let log = crate::settings::default_log_path();
    assert_eq!(log.file_name().and_then(|n| n.to_str()), Some("fisher_rs.log"));
    assert_eq!(log.parent(), cfg.parent());
}
