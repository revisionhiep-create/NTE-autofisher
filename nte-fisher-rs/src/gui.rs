use crate::auto_seller::run_auto_sell;
use crate::capture::{
    find_nte_window, get_window_info, is_running_as_admin, list_visible_windows,
    FastWindowCapturer, WindowInfo,
};
use crate::engine::{
    default_peek_stamina, default_run_auto_sell, run_fishing_loop, run_ocr_diagnostic, EngineHooks,
    EngineSnapshot,
};
use crate::hotkey::GlobalF6Hotkey;
use crate::input::{BackgroundInputController, InputDriver, VK_F};
use crate::settings::{
    default_config_path, default_log_path, load_fisher_config, load_yuiki_settings_or_defaults,
    save_fisher_config, FisherConfig, YuikiSettings,
};
use crate::vision::{compute_auto_layout, load_embedded_catch_template, GrayPlane};
use eframe::egui;
use std::collections::VecDeque;
use std::fs::OpenOptions;
use std::io::Write;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc};
use std::thread;
use std::time::{SystemTime, UNIX_EPOCH};

const MAX_LOG_LINES: usize = 400;

enum UiMsg {
    Log(String),
    Snapshot(EngineSnapshot),
    WorkerExited,
    ToggleHotkey,
    SellDone,
}

pub(crate) fn can_start_worker(has_stop_flag: bool, selling_manual: bool) -> bool {
    !has_stop_flag && !selling_manual
}

struct NotifyOnDrop {
    tx: mpsc::Sender<UiMsg>,
    ctx: egui::Context,
    msg: Option<UiMsg>,
}

impl NotifyOnDrop {
    fn new(tx: mpsc::Sender<UiMsg>, ctx: egui::Context, msg: UiMsg) -> Self {
        Self {
            tx,
            ctx,
            msg: Some(msg),
        }
    }
}

impl Drop for NotifyOnDrop {
    fn drop(&mut self) {
        if let Some(msg) = self.msg.take() {
            let _ = self.tx.send(msg);
            self.ctx.request_repaint();
        }
    }
}

fn timestamp_hms() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let day = secs % 86400;
    format!("{:02}:{:02}:{:02}", day / 3600, (day % 3600) / 60, day % 60)
}

pub struct AutoFisherApp {
    config: FisherConfig,
    config_path: PathBuf,
    log_path: PathBuf,
    settings: YuikiSettings,
    catch_template: Option<Arc<GrayPlane>>,
    windows: Vec<WindowInfo>,
    selected_idx: usize,
    snapshot: EngineSnapshot,
    logs: VecDeque<String>,
    admin_ok: bool,
    show_advanced: bool,
    selling_manual: bool,
    applied_always_on_top: Option<bool>,
    stop_flag: Option<Arc<AtomicBool>>,
    rx: mpsc::Receiver<UiMsg>,
    tx: mpsc::Sender<UiMsg>,
    _hotkey: GlobalF6Hotkey,
}

impl AutoFisherApp {
    pub fn new(cc: &eframe::CreationContext<'_>) -> Self {
        let config_path = default_config_path();
        let log_path = default_log_path();
        let config = load_fisher_config(&config_path);
        let (settings, loaded_file) = load_yuiki_settings_or_defaults();
        let catch_template = load_embedded_catch_template().map(Arc::new);
        let admin_ok = is_running_as_admin();

        let mut visuals = egui::Visuals::dark();
        visuals.panel_fill = egui::Color32::from_rgb(22, 25, 32);
        visuals.window_fill = egui::Color32::from_rgb(22, 25, 32);
        cc.egui_ctx.set_visuals(visuals);

        let (tx, rx) = mpsc::channel::<UiMsg>();
        let hk_tx = tx.clone();
        let hk_ctx = cc.egui_ctx.clone();
        let hotkey = GlobalF6Hotkey::start(move || {
            let _ = hk_tx.send(UiMsg::ToggleHotkey);
            hk_ctx.request_repaint();
        });

        let mut app = Self {
            config,
            config_path,
            log_path,
            settings,
            catch_template,
            windows: Vec::new(),
            selected_idx: 0,
            snapshot: EngineSnapshot::default(),
            logs: VecDeque::new(),
            admin_ok,
            show_advanced: false,
            selling_manual: false,
            applied_always_on_top: None,
            stop_flag: None,
            rx,
            tx,
            _hotkey: hotkey,
        };

        if loaded_file {
            app.push_log("Loaded Yuiki FQOL colors (read-only).");
        } else {
            app.push_log("Using built-in NTE color defaults (zero setup needed).");
        }
        if !admin_ok {
            app.push_log("WARNING: Not running as Admin — background capture may fail.");
        }
        app.push_log("Global hotkey ready: press F6 anytime to Start/Stop.");
        app.rescan_windows();
        app
    }

    fn push_log(&mut self, msg: impl Into<String>) {
        let line = format!("[{}] {}", timestamp_hms(), msg.into());
        if let Ok(mut f) = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.log_path)
        {
            let _ = writeln!(f, "{line}");
        }
        self.logs.push_back(line);
        while self.logs.len() > MAX_LOG_LINES {
            self.logs.pop_front();
        }
    }

    fn rescan_windows(&mut self) {
        self.windows = list_visible_windows();
        if let Some(nte) = find_nte_window(&self.windows) {
            if let Some(idx) = self.windows.iter().position(|w| w.hwnd == nte.hwnd) {
                self.selected_idx = idx;
                return;
            }
        }
        if self.selected_idx >= self.windows.len() {
            self.selected_idx = 0;
        }
    }

    fn selected_window(&self) -> Option<WindowInfo> {
        self.windows.get(self.selected_idx).cloned()
    }

    fn is_running(&self) -> bool {
        self.stop_flag.is_some()
    }

    fn save_cfg(&mut self) {
        self.config.sanitize();
        save_fisher_config(&self.config, &self.config_path);
    }

    fn toggle_bot(&mut self, ctx: &egui::Context) {
        if let Some(ref flag) = self.stop_flag {
            flag.store(true, Ordering::Relaxed);
            self.push_log("Stopping auto-fisher...");
            return;
        }
        if !can_start_worker(self.stop_flag.is_some(), self.selling_manual) {
            self.push_log("Wait for Sell Now to finish before starting.");
            return;
        }
        self.save_cfg();
        self.rescan_windows();
        let Some(win) = self.selected_window() else {
            self.push_log("Cannot start: NTE window not found. Click Rescan.");
            return;
        };

        let flag = Arc::new(AtomicBool::new(false));
        self.stop_flag = Some(flag.clone());
        self.snapshot.state = "STARTING".into();
        let tx = self.tx.clone();
        let ctx_bg = ctx.clone();
        let settings = self.settings.clone();
        let config = self.config.clone();
        let tpl = self.catch_template.clone();

        thread::spawn(move || {
            let _done_guard = NotifyOnDrop::new(tx.clone(), ctx_bg.clone(), UiMsg::WorkerExited);
            let mut capturer = FastWindowCapturer::new();
            let mut input =
                BackgroundInputController::new(win.hwnd, config.wake_window, config.cursor_assist_click);
            let on_log = |m: &str| {
                let _ = tx.send(UiMsg::Log(m.to_string()));
                ctx_bg.request_repaint();
            };
            let on_status = |s: EngineSnapshot| {
                let _ = tx.send(UiMsg::Snapshot(s));
                ctx_bg.request_repaint();
            };
            let mut peek_fn = default_peek_stamina;
            let mut sell_fn = default_run_auto_sell;
            let mut hooks = EngineHooks {
                window_info: &get_window_info,
                peek_fn: &mut peek_fn,
                sell_fn: &mut sell_fn,
                on_log: &on_log,
                on_status: &on_status,
            };
            run_fishing_loop(
                win.hwnd,
                &settings,
                &config,
                tpl.as_deref(),
                flag,
                &mut capturer,
                &mut input,
                &mut hooks,
            );
        });
    }

    fn sell_now(&mut self, ctx: &egui::Context) {
        if self.is_running() {
            self.push_log("Stop auto-fishing before clicking Sell Now.");
            return;
        }
        if self.selling_manual {
            self.push_log("Sell Now is already running...");
            return;
        }
        self.save_cfg();
        let Some(win) = self.selected_window() else {
            self.push_log("Sell Now skipped: no window selected.");
            return;
        };
        self.selling_manual = true;
        self.push_log("Starting manual Sell Now...");

        let tx = self.tx.clone();
        let ctx_bg = ctx.clone();
        let cfg = self.config.clone();
        let tpl = self.catch_template.clone();

        thread::spawn(move || {
            let _done_guard = NotifyOnDrop::new(tx.clone(), ctx_bg.clone(), UiMsg::SellDone);
            let mut capturer = FastWindowCapturer::new();
            let mut input =
                BackgroundInputController::new(win.hwnd, cfg.wake_window, cfg.cursor_assist_click);
            let on_log = |m: &str| {
                let _ = tx.send(UiMsg::Log(m.to_string()));
                ctx_bg.request_repaint();
            };
            let res = run_auto_sell(
                win.hwnd,
                &mut capturer,
                &mut input,
                cfg.sell_for_city_stamina,
                &cfg.store_open_key,
                cfg.use_quick_sell,
                100,
                tpl.as_deref(),
                None,
                &on_log,
            );
            let st_text = res
                .stamina_after
                .map(|s| format!("{}/{}", s.current, s.maximum))
                .unwrap_or_else(|| "—".into());
            on_log(&format!(
                "Sell Now done: sold ~{} ({}) | City Stamina: {st_text}",
                res.fish_sold, res.reason
            ));
        });
    }
}

impl eframe::App for AutoFisherApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        let mut toggle_requested = false;
        while let Ok(msg) = self.rx.try_recv() {
            match msg {
                UiMsg::Log(s) => self.push_log(s),
                UiMsg::Snapshot(snap) => {
                    if snap.state == "STOPPED" {
                        self.stop_flag = None;
                    }
                    self.snapshot = snap;
                }
                UiMsg::WorkerExited => {
                    self.stop_flag = None;
                    if self.snapshot.state != "STOPPED" {
                        self.snapshot.state = "STOPPED".into();
                    }
                }
                UiMsg::ToggleHotkey => toggle_requested = true,
                UiMsg::SellDone => self.selling_manual = false,
            }
        }
        if toggle_requested {
            self.toggle_bot(ctx);
        }

        if self.applied_always_on_top != Some(self.config.always_on_top) {
            ctx.send_viewport_cmd(egui::ViewportCommand::WindowLevel(if self.config.always_on_top {
                egui::WindowLevel::AlwaysOnTop
            } else {
                egui::WindowLevel::Normal
            }));
            self.applied_always_on_top = Some(self.config.always_on_top);
        }

        let panel_bg = egui::Color32::from_rgb(31, 36, 48);
        egui::CentralPanel::default().show(ctx, |ui| {
            // Header
            egui::Frame::new()
                .fill(panel_bg)
                .corner_radius(6.0)
                .inner_margin(10.0)
                .show(ui, |ui| {
                    ui.horizontal(|ui| {
                        ui.heading(
                            egui::RichText::new("NTE Auto-Fisher")
                                .color(egui::Color32::from_rgb(230, 233, 239))
                                .strong(),
                        );
                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            let (txt, fg, bg) = if self.admin_ok {
                                ("Admin: OK", egui::Color32::from_rgb(34, 197, 94), egui::Color32::from_rgb(20, 51, 34))
                            } else {
                                ("Admin: Required", egui::Color32::from_rgb(239, 68, 68), egui::Color32::from_rgb(59, 29, 29))
                            };
                            egui::Frame::new()
                                .fill(bg)
                                .corner_radius(4.0)
                                .inner_margin(egui::Margin::symmetric(8, 3))
                                .show(ui, |ui| {
                                    ui.label(egui::RichText::new(txt).color(fg).strong().size(12.0));
                                });
                        });
                    });
                });

            ui.add_space(6.0);

            // Window picker
            egui::Frame::new()
                .fill(panel_bg)
                .corner_radius(6.0)
                .inner_margin(8.0)
                .show(ui, |ui| {
                    ui.horizontal(|ui| {
                        ui.label("Window:");
                        let current_label = self
                            .selected_window()
                            .map(|w| w.display_label())
                            .unwrap_or_else(|| "(No window found)".into());
                        egui::ComboBox::from_id_salt("window_picker")
                            .width(365.0)
                            .selected_text(current_label)
                            .show_ui(ui, |ui| {
                                for (i, win) in self.windows.iter().enumerate() {
                                    ui.selectable_value(&mut self.selected_idx, i, win.display_label());
                                }
                            });
                        if ui.button("Rescan").clicked() {
                            self.rescan_windows();
                        }
                    });
                });

            ui.add_space(6.0);

            // Live status card
            egui::Frame::new()
                .fill(panel_bg)
                .corner_radius(6.0)
                .inner_margin(10.0)
                .show(ui, |ui| {
                    ui.horizontal(|ui| {
                        let color = match self.snapshot.state.as_str() {
                            "MINIGAME" => egui::Color32::from_rgb(34, 197, 94),
                            "HOOKED" | "SELLING" => egui::Color32::from_rgb(245, 158, 11),
                            "DISMISSING CATCH" => egui::Color32::from_rgb(196, 181, 253),
                            "WAITING BITE" | "CASTING" | "CHECKING STAMINA" => egui::Color32::from_rgb(147, 197, 253),
                            _ => egui::Color32::from_rgb(200, 205, 215),
                        };
                        ui.label(egui::RichText::new(&self.snapshot.state).color(color).strong().size(14.0));
                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            ui.label(
                                egui::RichText::new(format!("Fish Caught: {}", self.snapshot.fish_caught))
                                    .strong()
                                    .size(14.0),
                            );
                        });
                    });
                    ui.add_space(4.0);
                    let bar = self
                        .snapshot
                        .green_span
                        .map(|(l, r)| format!("{l}-{r}"))
                        .unwrap_or_else(|| "—".into());
                    let next = self
                        .snapshot
                        .next_sell_in
                        .map(|n| format!(" | Next: {n}"))
                        .unwrap_or_default();
                    ui.label(
                        egui::RichText::new(format!(
                            "Bite: {} | Bar: {bar} | Stamina: {}{next} | FPS: {:.0}",
                            self.snapshot.bite_px, self.snapshot.stamina_text, self.snapshot.fps
                        ))
                        .monospace()
                        .color(egui::Color32::from_rgb(152, 162, 179))
                        .size(11.5),
                    );
                });

            ui.add_space(6.0);

            // Primary action bar
            ui.horizontal(|ui| {
                let running = self.is_running();
                let btn = egui::Button::new(
                    egui::RichText::new(if running { "Stop (F6)" } else { "Start (F6)" })
                        .strong()
                        .size(14.0)
                        .color(if running { egui::Color32::WHITE } else { egui::Color32::from_rgb(11, 20, 14) }),
                )
                .fill(if running {
                    egui::Color32::from_rgb(239, 68, 68)
                } else {
                    egui::Color32::from_rgb(34, 197, 94)
                })
                .min_size(egui::vec2(120.0, 32.0));
                if ui.add(btn).clicked() {
                    self.toggle_bot(ctx);
                }
                if ui
                    .add(
                        egui::Button::new(egui::RichText::new("Sell Now").strong())
                            .fill(egui::Color32::from_rgb(44, 34, 64))
                            .min_size(egui::vec2(92.0, 32.0)),
                    )
                    .clicked()
                {
                    self.sell_now(ctx);
                }
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    let adv_label = if self.show_advanced { "Advanced ▾" } else { "Advanced ▸" };
                    if ui.button(adv_label).clicked() {
                        self.show_advanced = !self.show_advanced;
                    }
                });
            });

            ui.add_space(6.0);

            // Auto-Sell & City Stamina panel (no Double Stamina checkbox needed!)
            let mut changed = false;
            egui::Frame::new()
                .fill(panel_bg)
                .corner_radius(6.0)
                .inner_margin(8.0)
                .show(ui, |ui| {
                    ui.horizontal(|ui| {
                        changed |= ui.checkbox(&mut self.config.auto_sell_enabled, "Auto-sell every").changed();
                        changed |= ui
                            .add(egui::DragValue::new(&mut self.config.sell_every_n_fish).range(1..=200))
                            .changed();
                        ui.label("fish");
                        ui.add_space(12.0);
                        ui.label("Key:");
                        egui::ComboBox::from_id_salt("store_key")
                            .width(42.0)
                            .selected_text(&self.config.store_open_key)
                            .show_ui(ui, |ui| {
                                changed |= ui.selectable_value(&mut self.config.store_open_key, "Q".into(), "Q").changed();
                                changed |= ui.selectable_value(&mut self.config.store_open_key, "R".into(), "R").changed();
                            });
                    });
                    changed |= ui
                        .checkbox(&mut self.config.use_quick_sell, "Use Quick Sell (sell all unlocked at once)")
                        .changed();
                    changed |= ui
                        .checkbox(
                            &mut self.config.sell_for_city_stamina,
                            "Stop when City Stamina hits 0 (auto-tracks stamina rate)",
                        )
                        .changed();
                });

            if self.show_advanced {
                ui.add_space(6.0);
                egui::Frame::new()
                    .fill(panel_bg)
                    .corner_radius(6.0)
                    .inner_margin(8.0)
                    .show(ui, |ui| {
                        ui.horizontal(|ui| {
                            if ui.button("Test Cast (F)").clicked() {
                                if let Some(win) = self.selected_window() {
                                    let mut inp = BackgroundInputController::new(win.hwnd, self.config.wake_window, self.config.cursor_assist_click);
                                    let ok = inp.tap_key(VK_F, 100);
                                    self.push_log(format!("Test Cast (F) sent (ok={ok})."));
                                }
                            }
                            if ui.button("Test Click").clicked() {
                                if let Some(win) = self.selected_window() {
                                    let (cx, cy) = compute_auto_layout(win.client_width, win.client_height).safe_click;
                                    let mut inp = BackgroundInputController::new(win.hwnd, self.config.wake_window, self.config.cursor_assist_click);
                                    let ok = inp.click_client(cx, cy);
                                    self.push_log(format!("Test Click ({cx}, {cy}) sent (ok={ok})."));
                                }
                            }
                            if ui.button("Test OCR Scan").clicked() {
                                if let Some(win) = self.selected_window() {
                                    let tx = self.tx.clone();
                                    let ctx_bg = ctx.clone();
                                    let settings = self.settings.clone();
                                    let tpl = self.catch_template.clone();
                                    thread::spawn(move || {
                                        let msg = run_ocr_diagnostic(win.hwnd, &settings, tpl.as_deref());
                                        let _ = tx.send(UiMsg::Log(msg));
                                        ctx_bg.request_repaint();
                                    });
                                }
                            }
                        });
                        ui.horizontal(|ui| {
                            changed |= ui.checkbox(&mut self.config.auto_detect_regions, "Auto-detect (Any Screen Size)").changed();
                            changed |= ui.checkbox(&mut self.config.wake_window, "Wake NTE").changed();
                            changed |= ui.checkbox(&mut self.config.always_on_top, "Always on top").changed();
                        });
                    });
            }

            if changed {
                self.save_cfg();
            }

            ui.add_space(6.0);

            // Scrollable log box
            egui::Frame::new()
                .fill(egui::Color32::from_rgb(15, 18, 24))
                .corner_radius(6.0)
                .inner_margin(8.0)
                .show(ui, |ui| {
                    egui::ScrollArea::vertical()
                        .auto_shrink([false, false])
                        .stick_to_bottom(true)
                        .show(ui, |ui| {
                            for line in &self.logs {
                                ui.label(
                                    egui::RichText::new(line)
                                        .monospace()
                                        .size(11.0)
                                        .color(egui::Color32::from_rgb(208, 215, 226)),
                                );
                            }
                        });
                });
        });
    }

    fn on_exit(&mut self, _gl: Option<&eframe::glow::Context>) {
        if let Some(ref flag) = self.stop_flag {
            flag.store(true, Ordering::Relaxed);
        }
        self.save_cfg();
    }
}
