"""Compact dark-themed Tkinter GUI with window picker, OCR scan, sell-screen capture, and F6 hotkey."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import threading
import tkinter as tk
from tkinter import scrolledtext, ttk

import cv2
from pynput import keyboard

from nte_gamepad_fisher.auto_seller import run_auto_sell
from nte_gamepad_fisher.background_input import BackgroundInputController
from nte_gamepad_fisher.fishing_engine import EngineSnapshot, FishingEngine, VK_F, safe_click_center
from nte_gamepad_fisher.ocr_helper import detect_catch_ocr, run_ocr
from nte_gamepad_fisher.settings_loader import (
    FisherConfig,
    YuikiSettings,
    load_fisher_config,
    load_yuiki_settings_or_defaults,
    save_fisher_config,
)
from nte_gamepad_fisher.vision import (
    compute_auto_layout,
    detect_bite,
    detect_minigame,
    scaled_bite_threshold,
)
from nte_gamepad_fisher.window_capture import (
    FastWindowCapturer,
    WindowInfo,
    capture_window_bgr_with_error,
    find_nte_window,
    get_window_info,
    is_running_as_admin,
    list_visible_windows,
)

BG = "#161920"
PANEL = "#1f2430"
TEXT = "#e6e9ef"
MUTED = "#98a2b3"
GREEN = "#22c55e"
RED = "#ef4444"
AMBER = "#f59e0b"
MAX_LOG_LINES = 500
SELL_CAPTURES_DIR = Path(__file__).resolve().parent.parent / "sell_captures"
LOG_FILE_PATH = Path(__file__).resolve().parent.parent / "fisher.log"


class AutoFisherGUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("NTE Background Auto-Fisher")
        self.root.geometry("600x600")
        self.root.minsize(540, 520)
        self.root.configure(bg=BG)

        self.config: FisherConfig = load_fisher_config()
        self.settings: YuikiSettings
        self._settings_loaded_from_file: bool
        self.settings, self._settings_loaded_from_file = load_yuiki_settings_or_defaults()

        self._windows: list[WindowInfo] = []
        self.nte_window: WindowInfo | None = None
        self.engine: FishingEngine | None = None
        self._hotkeys: keyboard.GlobalHotKeys | None = None

        self.var_window = tk.StringVar(value="")
        self.var_auto_ocr = tk.BooleanVar(value=self.config.auto_detect_regions)
        self.var_wake = tk.BooleanVar(value=self.config.wake_window)
        self.var_catch_pct = tk.IntVar(value=self.config.catch_threshold_pct)
        self.var_on_top = tk.BooleanVar(value=self.config.always_on_top)
        self.var_auto_sell = tk.BooleanVar(value=self.config.auto_sell_enabled)
        self.var_sell_every = tk.IntVar(value=self.config.sell_every_n_fish)
        self.var_city_stamina = tk.BooleanVar(value=self.config.sell_for_city_stamina)
        self.var_double_stamina = tk.BooleanVar(value=self.config.double_stamina_week)
        self.var_store_key = tk.StringVar(value=self.config.store_open_key)
        self.var_quick_sell = tk.BooleanVar(value=self.config.use_quick_sell)
        self._stamina_text = "—"
        self._next_sell_in: int | None = None
        self._selling_manual = False
        self._advanced_visible = False

        self._build_ui()
        self._apply_always_on_top()

        if self._settings_loaded_from_file:
            self.append_log(f"Loaded Yuiki FQOL colors (read-only): {self.settings.source_path}")
        else:
            self.append_log("Using built-in NTE color defaults (Yuiki settings.json not found).")

        self.rescan_windows()
        self._start_hotkey_listener()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _build_ui(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Dark.TCombobox",
            fieldbackground=BG,
            background="#2b3242",
            foreground=TEXT,
            arrowcolor=TEXT,
        )

        header = tk.Frame(self.root, bg=PANEL, padx=12, pady=10)
        header.pack(fill="x", padx=12, pady=(12, 6))

        tk.Label(
            header,
            text="NTE Background Auto-Fisher",
            bg=PANEL,
            fg=TEXT,
            font=("Segoe UI", 13, "bold"),
        ).pack(side="left")

        admin_ok = is_running_as_admin()
        tk.Label(
            header,
            text="Admin: OK" if admin_ok else "Admin: Required",
            bg="#143322" if admin_ok else "#3b1d1d",
            fg=GREEN if admin_ok else RED,
            font=("Segoe UI", 9, "bold"),
            padx=8,
            pady=3,
        ).pack(side="right")

        win_row = tk.Frame(self.root, bg=PANEL, padx=12, pady=8)
        win_row.pack(fill="x", padx=12, pady=(0, 6))

        tk.Label(
            win_row,
            text="Window:",
            bg=PANEL,
            fg=MUTED,
            font=("Segoe UI", 9),
        ).pack(side="left", padx=(0, 6))

        self.cmb_window = ttk.Combobox(
            win_row,
            textvariable=self.var_window,
            state="readonly",
            style="Dark.TCombobox",
        )
        self.cmb_window.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.cmb_window.bind("<<ComboboxSelected>>", self._on_window_selected)

        tk.Button(
            win_row,
            text="Rescan",
            command=self.rescan_windows,
            bg="#2b3242",
            fg=TEXT,
            activebackground="#374054",
            activeforeground=TEXT,
            relief="flat",
            padx=10,
            pady=3,
            cursor="hand2",
        ).pack(side="right")

        status_frame = tk.Frame(self.root, bg=PANEL, padx=12, pady=10)
        status_frame.pack(fill="x", padx=12, pady=(0, 6))

        top_status = tk.Frame(status_frame, bg=PANEL)
        top_status.pack(fill="x")

        self.lbl_state = tk.Label(
            top_status,
            text="STOPPED",
            bg="#2b3242",
            fg=TEXT,
            font=("Segoe UI", 10, "bold"),
            padx=10,
            pady=3,
        )
        self.lbl_state.pack(side="left")

        self.lbl_fish = tk.Label(
            top_status,
            text="Fish Caught: 0",
            bg=PANEL,
            fg=TEXT,
            font=("Segoe UI", 10, "bold"),
        )
        self.lbl_fish.pack(side="right")

        self.lbl_telemetry = tk.Label(
            status_frame,
            text="Bite: 0 | Catch: 0% | Bar: — | Steer: — | Stamina: — | FPS: 0",
            bg=PANEL,
            fg=MUTED,
            font=("Consolas", 9),
            anchor="w",
        )
        self.lbl_telemetry.pack(fill="x", pady=(8, 0))

        ctrl_row = tk.Frame(self.root, bg=BG)
        ctrl_row.pack(fill="x", padx=12, pady=(4, 6))

        self.btn_toggle = tk.Button(
            ctrl_row,
            text="Start (F6)",
            command=self.toggle_bot,
            bg=GREEN,
            fg="#0b140e",
            activebackground="#16a34a",
            activeforeground="#0b140e",
            font=("Segoe UI", 10, "bold"),
            relief="flat",
            padx=20,
            pady=7,
            cursor="hand2",
        )
        self.btn_toggle.pack(side="left")

        tk.Button(
            ctrl_row,
            text="Sell Now",
            command=self.sell_now,
            bg="#2c2240",
            fg="#c4b5fd",
            activebackground="#3b2d56",
            activeforeground="#ddd6fe",
            font=("Segoe UI", 9, "bold"),
            relief="flat",
            padx=14,
            pady=7,
            cursor="hand2",
        ).pack(side="left", padx=(8, 0))

        self.btn_advanced = tk.Button(
            ctrl_row,
            text="Advanced ▸",
            command=self._toggle_advanced,
            bg="#2b3242",
            fg=MUTED,
            activebackground="#374054",
            activeforeground=TEXT,
            font=("Segoe UI", 9),
            relief="flat",
            padx=12,
            pady=7,
            cursor="hand2",
        )
        self.btn_advanced.pack(side="right")

        sell_frame = tk.Frame(self.root, bg=PANEL, padx=12, pady=8)
        sell_frame.pack(fill="x", padx=12, pady=(0, 6))

        sell_row1 = tk.Frame(sell_frame, bg=PANEL)
        sell_row1.pack(fill="x")

        tk.Checkbutton(
            sell_row1,
            text="Auto-sell every",
            variable=self.var_auto_sell,
            command=self._sync_config,
            bg=PANEL,
            fg=TEXT,
            selectcolor=BG,
            activebackground=PANEL,
            activeforeground=TEXT,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="left")

        tk.Spinbox(
            sell_row1,
            from_=1,
            to=200,
            width=4,
            textvariable=self.var_sell_every,
            command=self._sync_config,
            bg=BG,
            fg=TEXT,
            buttonbackground="#2b3242",
            relief="flat",
            font=("Segoe UI", 9),
        ).pack(side="left", padx=(4, 4))

        tk.Label(
            sell_row1,
            text="fish",
            bg=PANEL,
            fg=MUTED,
            font=("Segoe UI", 9),
        ).pack(side="left", padx=(0, 14))

        tk.Label(
            sell_row1,
            text="Key:",
            bg=PANEL,
            fg=MUTED,
            font=("Segoe UI", 9),
        ).pack(side="left", padx=(0, 4))

        cmb_key = ttk.Combobox(
            sell_row1,
            textvariable=self.var_store_key,
            values=["Q", "R"],
            state="readonly",
            width=3,
            style="Dark.TCombobox",
        )
        cmb_key.pack(side="left")
        cmb_key.bind("<<ComboboxSelected>>", lambda _e: self._sync_config())

        sell_row2 = tk.Frame(sell_frame, bg=PANEL)
        sell_row2.pack(fill="x", pady=(4, 0))

        tk.Checkbutton(
            sell_row2,
            text="Use Quick Sell (sell all unlocked at once)",
            variable=self.var_quick_sell,
            command=self._sync_config,
            bg=PANEL,
            fg=TEXT,
            selectcolor=BG,
            activebackground=PANEL,
            activeforeground=TEXT,
            font=("Segoe UI", 9),
        ).pack(side="left")

        sell_row3 = tk.Frame(sell_frame, bg=PANEL)
        sell_row3.pack(fill="x", pady=(2, 0))

        tk.Checkbutton(
            sell_row3,
            text="Stop when City Stamina hits 0 (auto-tracks stamina rate)",
            variable=self.var_city_stamina,
            command=self._sync_config,
            bg=PANEL,
            fg=TEXT,
            selectcolor=BG,
            activebackground=PANEL,
            activeforeground=TEXT,
            font=("Segoe UI", 9),
        ).pack(side="left")

        # Collapsible Advanced / Debug section (hidden by default for clutter-free UI)
        self.adv_frame = tk.Frame(self.root, bg=PANEL, padx=12, pady=8)

        adv_btns = tk.Frame(self.adv_frame, bg=PANEL)
        adv_btns.pack(fill="x")

        tk.Button(
            adv_btns,
            text="Test Cast (F)",
            command=self.test_cast,
            bg="#2b3242",
            fg=TEXT,
            activebackground="#374054",
            activeforeground=TEXT,
            font=("Segoe UI", 9),
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side="left")

        tk.Button(
            adv_btns,
            text="Test Click",
            command=self.test_click,
            bg="#2b3242",
            fg=TEXT,
            activebackground="#374054",
            activeforeground=TEXT,
            font=("Segoe UI", 9),
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side="left", padx=(6, 0))

        tk.Button(
            adv_btns,
            text="Test OCR Scan",
            command=self.test_ocr_scan,
            bg="#25324a",
            fg="#93c5fd",
            activebackground="#2f4161",
            activeforeground="#bfdbfe",
            font=("Segoe UI", 9),
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side="left", padx=(6, 0))

        tk.Button(
            adv_btns,
            text="Capture Sell Screen",
            command=self.capture_sell_screen,
            bg="#3b2f13",
            fg="#fcd34d",
            activebackground="#4d3d19",
            activeforeground="#fde68a",
            font=("Segoe UI", 9),
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side="left", padx=(6, 0))

        adv_top = tk.Frame(self.adv_frame, bg=PANEL)
        adv_top.pack(fill="x", pady=(6, 0))

        tk.Checkbutton(
            adv_top,
            text="Auto-detect + OCR (Any Screen Size)",
            variable=self.var_auto_ocr,
            command=self._sync_config,
            bg=PANEL,
            fg=TEXT,
            selectcolor=BG,
            activebackground=PANEL,
            activeforeground=TEXT,
            font=("Segoe UI", 9),
        ).pack(side="left")

        tk.Checkbutton(
            adv_top,
            text="Always on top",
            variable=self.var_on_top,
            command=self._on_top_changed,
            bg=PANEL,
            fg=TEXT,
            selectcolor=BG,
            activebackground=PANEL,
            activeforeground=TEXT,
            font=("Segoe UI", 9),
        ).pack(side="right")

        adv_bot = tk.Frame(self.adv_frame, bg=PANEL)
        adv_bot.pack(fill="x", pady=(4, 0))

        tk.Checkbutton(
            adv_bot,
            text="Wake NTE (WM_ACTIVATE)",
            variable=self.var_wake,
            command=self._sync_config,
            bg=PANEL,
            fg=TEXT,
            selectcolor=BG,
            activebackground=PANEL,
            activeforeground=TEXT,
            font=("Segoe UI", 9),
        ).pack(side="left")

        tk.Label(
            adv_bot,
            text="Template Catch %:",
            bg=PANEL,
            fg=MUTED,
            font=("Segoe UI", 9),
        ).pack(side="left", padx=(14, 4))

        tk.Spinbox(
            adv_bot,
            from_=20,
            to=95,
            width=4,
            textvariable=self.var_catch_pct,
            command=self._sync_config,
            bg=BG,
            fg=TEXT,
            buttonbackground="#2b3242",
            relief="flat",
            font=("Segoe UI", 9),
        ).pack(side="left")

        self.log_frame = tk.Frame(self.root, bg=PANEL, padx=8, pady=8)
        self.log_frame.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        self.txt_log = scrolledtext.ScrolledText(
            self.log_frame,
            wrap="word",
            bg="#0f1218",
            fg="#d0d7e2",
            insertbackground=TEXT,
            font=("Consolas", 9),
            relief="flat",
            state="disabled",
            height=12,
        )
        self.txt_log.pack(fill="both", expand=True)

    @staticmethod
    def _format_window(win: WindowInfo) -> str:
        size = "MINIMIZED" if win.is_minimized else f"{win.client_width}×{win.client_height}"
        title = win.title.strip() or "(untitled)"
        if len(title) > 36:
            title = title[:33] + "..."
        return f"{win.process_name or '?'} | {title} ({size})"

    def rescan_windows(self) -> None:
        all_windows = [
            w for w in list_visible_windows() if w.is_minimized or (w.client_width >= 200 and w.client_height >= 200)
        ]
        all_windows.sort(key=lambda w: (w.is_minimized, -(w.client_width * w.client_height)))
        self._windows = all_windows
        labels = [self._format_window(w) for w in self._windows]
        self.cmb_window["values"] = labels

        detected = find_nte_window(self._windows)
        if detected is not None:
            idx = next((i for i, w in enumerate(self._windows) if w.hwnd == detected.hwnd), 0)
            self.cmb_window.current(idx)
            self.nte_window = self._windows[idx]
        elif self.nte_window is not None:
            idx = next((i for i, w in enumerate(self._windows) if w.hwnd == self.nte_window.hwnd), -1)
            if idx >= 0:
                self.cmb_window.current(idx)
                self.nte_window = self._windows[idx]
            else:
                self.nte_window = None
                self.var_window.set("")
        elif self._windows:
            self.cmb_window.current(0)
            self.nte_window = self._windows[0]
        else:
            self.nte_window = None
            self.var_window.set("")

    def _on_window_selected(self, _event=None) -> None:
        idx = self.cmb_window.current()
        if 0 <= idx < len(self._windows):
            self.nte_window = self._windows[idx]
            self.append_log(f"Selected window: {self._format_window(self.nte_window)}")

    def _toggle_advanced(self) -> None:
        self._advanced_visible = not self._advanced_visible
        if self._advanced_visible:
            self.adv_frame.pack(fill="x", padx=12, pady=(0, 6), before=self.log_frame)
            self.btn_advanced.configure(text="Advanced ▾")
        else:
            self.adv_frame.pack_forget()
            self.btn_advanced.configure(text="Advanced ▸")

    def _sync_config(self) -> None:
        try:
            catch_pct = int(self.var_catch_pct.get())
        except Exception:
            catch_pct = 55
        try:
            sell_every = int(self.var_sell_every.get())
        except Exception:
            sell_every = 50
        raw_key = str(self.var_store_key.get()).strip().upper()
        self.config.auto_detect_regions = bool(self.var_auto_ocr.get())
        self.config.wake_window = bool(self.var_wake.get())
        self.config.catch_threshold_pct = max(20, min(95, catch_pct))
        self.config.always_on_top = bool(self.var_on_top.get())
        self.config.auto_sell_enabled = bool(self.var_auto_sell.get())
        self.config.sell_every_n_fish = max(1, min(200, sell_every))
        self.config.sell_for_city_stamina = bool(self.var_city_stamina.get())
        self.config.double_stamina_week = bool(self.var_double_stamina.get())
        self.config.store_open_key = raw_key if raw_key in ("Q", "R") else "Q"
        self.config.use_quick_sell = bool(self.var_quick_sell.get())
        save_fisher_config(self.config)

    def _apply_always_on_top(self) -> None:
        self.root.attributes("-topmost", bool(self.var_on_top.get()))

    def _on_top_changed(self) -> None:
        self._apply_always_on_top()
        self._sync_config()

    def append_log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}\n"
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", line)
        line_count = int(self.txt_log.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            self.txt_log.delete("1.0", f"{line_count - MAX_LOG_LINES + 1}.0")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")
        try:
            with LOG_FILE_PATH.open("a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass

    def _update_snapshot(self, snap: EngineSnapshot) -> None:
        state_colors = {
            "STOPPED": ("#2b3242", TEXT),
            "CHECKING_STAMINA": ("#25324a", "#93c5fd"),
            "CASTING": ("#1d3557", "#93c5fd"),
            "WAITING_BITE": ("#1d3557", "#93c5fd"),
            "HOOKED": ("#3b2f13", AMBER),
            "MINIGAME": ("#143322", GREEN),
            "DISMISSING_CATCH": ("#2c2240", "#c4b5fd"),
            "SELLING": ("#3b2f13", "#fcd34d"),
        }
        bg, fg = state_colors.get(snap.state, ("#2b3242", TEXT))
        self.lbl_state.configure(text=snap.state.replace("_", " "), bg=bg, fg=fg)
        self.lbl_fish.configure(text=f"Fish Caught: {snap.fish_caught}")
        if snap.stamina_text and snap.stamina_text != "—":
            self._stamina_text = snap.stamina_text
        if snap.next_sell_in is not None:
            self._next_sell_in = snap.next_sell_in

        bar_str = f"{snap.green_span[0]}-{snap.green_span[1]}" if snap.green_span else "—"
        next_str = f" | Next: {self._next_sell_in}" if self._next_sell_in is not None else ""
        self.lbl_telemetry.configure(
            text=(
                f"Bite: {snap.bite_px} | "
                f"Bar: {bar_str} | "
                f"Stamina: {self._stamina_text}{next_str} | "
                f"FPS: {snap.fps:.0f}"
            )
        )

        if snap.state == "STOPPED":
            self.btn_toggle.configure(text="Start (F6)", bg=GREEN, fg="#0b140e", activebackground="#16a34a")
        else:
            self.btn_toggle.configure(text="Stop (F6)", bg=RED, fg="#ffffff", activebackground="#dc2626")

    def _on_engine_log(self, msg: str) -> None:
        self.root.after(0, self.append_log, msg)

    def _on_engine_status(self, snap: EngineSnapshot) -> None:
        self.root.after(0, self._update_snapshot, snap)

    def _get_live_window(self) -> WindowInfo | None:
        if self.nte_window is None:
            self.rescan_windows()
        if self.nte_window is None:
            return None
        info = get_window_info(self.nte_window.hwnd)
        if info is None:
            self.rescan_windows()
            return self.nte_window
        return info

    def toggle_bot(self) -> None:
        if self.engine is not None and self.engine.is_running:
            self.append_log("Stopping auto-fisher...")
            self.engine.request_stop()
            return

        self._sync_config()
        info = self._get_live_window()
        if info is None:
            self.append_log("Cannot start: NTE window not found. Click Rescan.")
            return
        if not is_running_as_admin():
            self.append_log("WARNING: Not running as Admin — capture may fail. Use run_auto_fisher.bat.")

        self.engine = FishingEngine(
            settings=self.settings,
            config=self.config,
            hwnd=info.hwnd,
            on_log=self._on_engine_log,
            on_status=self._on_engine_status,
        )
        self.engine.start()
        self.btn_toggle.configure(text="Stop (F6)", bg=RED, fg="#ffffff", activebackground="#dc2626")

    def test_cast(self) -> None:
        self._sync_config()
        info = self._get_live_window()
        if info is None:
            self.append_log("Test Cast skipped: no window selected.")
            return
        ctrl = BackgroundInputController(info.hwnd, wake_window=self.config.wake_window)
        ok = ctrl.tap_key(VK_F, hold_seconds=0.10)
        self.append_log(f"Test Cast (F) sent to {info.process_name} (ok={ok}, wake={self.config.wake_window}).")

    def test_click(self) -> None:
        self._sync_config()
        info = self._get_live_window()
        if info is None:
            self.append_log("Test Click skipped: no window selected.")
            return
        if self.config.auto_detect_regions:
            cx, cy = compute_auto_layout(info.client_width, info.client_height).safe_click
        else:
            cx, cy = safe_click_center(
                self.settings.safe_click_spot,
                info.client_left,
                info.client_top,
                info.client_width,
                info.client_height,
            )
        ctrl = BackgroundInputController(
            info.hwnd,
            wake_window=self.config.wake_window,
            cursor_assist=self.config.cursor_assist_click,
        )
        ok = ctrl.click_client(cx, cy)
        self.append_log(f"Test Click sent at client ({cx}, {cy}) (ok={ok}).")

    def test_ocr_scan(self) -> None:
        info = self._get_live_window()
        if info is None:
            self.append_log("OCR Scan skipped: no window selected.")
            return
        self.append_log("Running background OCR scan...")

        def _worker() -> None:
            frame, err = capture_window_bgr_with_error(info.hwnd)
            if frame is None:
                msg = f"OCR Scan failed: no frame (err={err})."
                if err == 5:
                    msg += " Run via run_auto_fisher.bat (Admin)."
                self._on_engine_log(msg)
                return

            h, w = frame.shape[:2]
            layout = compute_auto_layout(w, h)
            x1, y1, x2, y2 = layout.minigame
            bx1, by1, bx2, by2 = layout.bite
            cx1, cy1, cx2, cy2 = layout.catch

            mg = detect_minigame(
                frame[y1:y2, x1:x2],
                self.settings.yellow_color,
                self.settings.green_color,
                self.settings.saturation_floor_pct,
                height_scale=layout.height_scale,
            )
            bite_px = detect_bite(
                frame[by1:by2, bx1:bx2],
                self.settings.blue_color,
                self.settings.saturation_floor_pct,
            )
            bite_thr = scaled_bite_threshold(self.settings.bite_sensitivity, layout.height_scale)
            matched, ocr_text, conf = detect_catch_ocr(frame[cy1:cy2, cx1:cx2])
            self._on_engine_log(
                f"Scan {w}×{h} | Bite: {bite_px}/{bite_thr} px | "
                f"Minigame: {'ACTIVE ' + str(mg.green_left) + '-' + str(mg.green_right) if mg.active else 'off'} | "
                f"Catch OCR: {'MATCH ' + f'{conf:.0f}%' if matched else 'none'} ({ocr_text or 'empty'})"
            )

        threading.Thread(target=_worker, daemon=True).start()

    def capture_sell_screen(self) -> None:
        info = self._get_live_window()
        if info is None:
            self.append_log("Capture Sell Screen skipped: no window selected.")
            return
        self.append_log("Capturing screen + running OCR for Auto-Sell mapping...")

        def _worker() -> None:
            frame, err = capture_window_bgr_with_error(info.hwnd)
            if frame is None:
                msg = f"Sell Screen capture failed: no frame (err={err})."
                if err == 5:
                    msg += " Run via run_auto_fisher.bat (Admin)."
                self._on_engine_log(msg)
                return

            SELL_CAPTURES_DIR.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            png_path = SELL_CAPTURES_DIR / f"sell_screen_{stamp}.png"
            json_path = SELL_CAPTURES_DIR / f"sell_screen_{stamp}.json"
            h, w = frame.shape[:2]
            cv2.imwrite(str(png_path), frame)

            lines = run_ocr(frame, max_width=1600)
            payload = {
                "timestamp": stamp,
                "process_name": info.process_name,
                "window_title": info.title,
                "width": w,
                "height": h,
                "ocr_lines": [
                    {
                        "text": ln.text,
                        "confidence": round(ln.confidence, 4),
                        "center_norm": [round(ln.center_x / w, 4), round(ln.center_y / h, 4)],
                        "box_norm": [
                            [round(px / w, 4), round(py / h, 4)] for px, py in ln.box
                        ],
                    }
                    for ln in lines
                ],
            }
            with json_path.open("w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)

            self._on_engine_log(
                f"Saved sell capture ({w}×{h}, {len(lines)} OCR lines): {png_path.name}"
            )

        threading.Thread(target=_worker, daemon=True).start()

    def sell_now(self) -> None:
        if self.engine is not None and self.engine.is_running:
            self.append_log("Stop auto-fishing before clicking Sell Now.")
            return
        if self._selling_manual:
            self.append_log("Sell Now is already running...")
            return
        self._sync_config()
        info = self._get_live_window()
        if info is None:
            self.append_log("Sell Now skipped: no window selected.")
            return
        if not is_running_as_admin():
            self.append_log("WARNING: Not running as Admin — capture may fail. Use run_auto_fisher.bat.")

        self._selling_manual = True
        self.append_log("Starting manual Sell Now...")

        def _worker() -> None:
            capturer = FastWindowCapturer()
            ctrl = BackgroundInputController(
                info.hwnd,
                wake_window=self.config.wake_window,
                cursor_assist=self.config.cursor_assist_click,
            )
            try:
                result = run_auto_sell(
                    hwnd=info.hwnd,
                    capturer=capturer,
                    input_ctrl=ctrl,
                    use_city_stamina=self.config.sell_for_city_stamina,
                    double_stamina_week=self.config.double_stamina_week,
                    store_open_key=self.config.store_open_key,
                    use_quick_sell=self.config.use_quick_sell,
                    on_log=self._on_engine_log,
                )
                if result.stamina_after is not None:
                    self._stamina_text = (
                        f"{result.stamina_after.current}/{result.stamina_after.maximum}"
                    )
                self._on_engine_log(
                    f"Sell Now done: sold {result.fish_sold} fish ({result.reason}) | "
                    f"City Stamina: {self._stamina_text}"
                )
                snap = EngineSnapshot(
                    state="STOPPED",
                    fish_caught=self.engine.fish_caught if self.engine else 0,
                    bite_px=0,
                    catch_pct=0.0,
                    green_span=None,
                    yellow_x=None,
                    steer="none",
                    fps=0.0,
                    stamina_text=self._stamina_text,
                )
                self._on_engine_status(snap)
            finally:
                capturer.close()
                ctrl.release_all()
                self._selling_manual = False

        threading.Thread(target=_worker, daemon=True).start()

    def _start_hotkey_listener(self) -> None:
        try:
            self._hotkeys = keyboard.GlobalHotKeys({"<f6>": lambda: self.root.after(0, self.toggle_bot)})
            self._hotkeys.start()
            self.append_log("Global hotkey ready: press F6 anytime to Start/Stop.")
        except Exception as exc:
            self.append_log(f"WARNING: Could not register global F6 hotkey ({exc}).")

    def on_close(self) -> None:
        self._sync_config()
        if self.engine is not None and self.engine.is_running:
            self.engine.stop(timeout=2.0)
        if self._hotkeys is not None:
            try:
                self._hotkeys.stop()
            except Exception:
                pass
            self._hotkeys = None
        self.root.destroy()


def run_gui() -> None:
    root = tk.Tk()
    AutoFisherGUI(root)
    root.mainloop()
