# Architecture & Technical Notes

Reference guide for maintaining **NTE Auto-Fisher** and giving future AI chats full context without re-discovering NTE/UE5 quirks.

---

## 1. Module Map (Rust vs Python Parity)

The native Rust app (`nte-fisher-rs/`) is the primary executable (`NTE Auto-Fisher.exe`). The Python package (`nte_gamepad_fisher/`) mirrors the same design and serves as a backup and rapid-prototyping suite.

| Responsibility | Rust (`nte-fisher-rs/src/`) | Python (`nte_gamepad_fisher/`) |
| --- | --- | --- |
| Entry point | `main.rs` | `nte_background_fisher.py` |
| Desktop UI | `gui.rs` (`eframe` 0.31 dark UI) | `gui.py` (dark Tkinter UI) |
| Fishing state machine | `engine.rs` | `fishing_engine.py` |
| Auto-sell & City Stamina | `auto_seller.rs` | `auto_seller.py` |
| Bite / minigame / catch vision | `vision.rs` | `vision.py` |
| OCR engine | `ocr.rs` (`Windows.Media.Ocr`) | `ocr_helper.py` (`RapidOCR`, 2 threads) |
| Background window capture | `capture.rs` (`PrintWindow`) | `window_capture.py` (`PrintWindow`) |
| Background input | `input.rs` (`PostMessageW` + idle-mouse wait) | `background_input.py` (`PostMessageW` + idle-mouse wait) |
| Settings & config | `settings.rs` | `settings_loader.py` |
| Global `F6` hotkey | `hotkey.rs` (Win32 `RegisterHotKey`) | `gui.py` (`pynput.keyboard.GlobalHotKeys`) |
| Unit & integration tests | `tests.rs` (12 tests) | `tests/test_*.py` (40 tests) |

Saved configs/logs:
- Rust: `fisher_rs_config.json`, `fisher_rs.log`
- Python: `fisher_config.json`, `fisher.log`
- Bundled template: `assets/catch_prompt.png` (copied from `%APPDATA%\Yuiki FQOL\templates\catch.png`)

---

## 2. Fishing State Machine

```text
  [Start (F6)]
       │
       ▼
CheckingStamina (optional peek via Q/R -> if 0, stop immediately)
       │
       ▼
    Casting ──(tap F, ignore bites 800 ms)──► WaitingBite ◄──(5 s smart retry on lingering catch)
                                                │     │        (60 s stuck timeout -> safe-corner click)
                       (bite >= threshold)      │     │ (minigame bar detected directly)
                                                ▼     ▼
                                             Hooked ──► Minigame (30–60 Hz steering with A/D hysteresis)
                                                │          │
                              (3.5 s timeout)───┘          │ (5 frames without green bar)
                                                           ▼
                                                    DismissingCatch
                                                     • wait 0.6 s after catch_first_seen
                                                     • normal catch: tap F (zero mouse)
                                                     • catch right before sell: click safe corner
                                                     • fallback timer (no popup): click safe corner
                                                     • up to 5 retries if still visible
                                                           │
                                        ┌──────────────────┴──────────────────┐
                                        │ (fish_since_sell >= sell_target)    │ (otherwise)
                                        ▼                                     ▼
                                     Selling                               Casting
                                      • Q/R (up to 2 tries)
                                      • Fish Market -> Fish Hold tab
                                      • QUICK SELL -> Confirm
                                      • dismiss delayed reward popup
                                      • read updated stamina, close menu
                                      • adapt next sell target near 0
                                        │
                       (stamina == 0)   │   (stamina > 0)
                           ┌────────────┴────────────┐
                           ▼                         ▼
                        Stopped                   Casting
```

### Adaptive Sell Batching (`compute_next_sell_target`)
- Uses `sell_every_n_fish` until a real stamina drop (`stamina_spent > 0`) is observed.
- Calculates `observed_rate = stamina_spent / fish_since_sell`, then clamps the next batch to `clamp(ceil(remaining_stamina / observed_rate), 1, sell_every_n_fish)`.
- Works identically during normal and double-stamina weeks — no separate checkbox needed.

### Loop Cadence
- **Idle / Waiting (`WaitingBite`, `Hooked`, `DismissingCatch`):** `8 Hz`
- **Active minigame (`Minigame`):** up to `min(update_rate, max_fps)` (30–60 Hz)

---

## 3. Proven NTE (UE5) Background Rules (Do Not Repeat Past Mistakes)

1. **Elevation & Window Matching**
   - NTE runs as `HTGame.exe` (window title `"NTE  "` with two trailing spaces) **elevated as Administrator**.
   - Non-elevated `PrintWindow` fails with Win32 `ERROR_ACCESS_DENIED (err=5)`.
   - `find_nte_window` excludes browsers/terminals/fisher processes (a Chrome tab titled `"NTE-tools/NTE-Drive-Calculator ..."` previously caused a false match) and boosts `htgame.exe` / `ht-win64`.

2. **Virtual Gamepad (`ViGEmBus`) Does Not Work Unfocused**
   - Proved via `test_unfocused_gamepad.py`: NTE pauses XInput whenever the game window is unfocused.
   - Standard Win32 `PostMessageW` (`WM_KEYDOWN` / `WM_KEYUP` with hardware scan code + `WM_ACTIVATE(WA_ACTIVE)` / `WM_SETFOCUS`) **does** work unfocused for `F`, `A`, `D`, `Q`, `R`, and `Esc`.

3. **Fishing Catch Dismissal Uses `F` (Zero Mouse Movement)**
   - Pressing `F` dismisses the `"Press empty area to close"` fishing catch banner without touching the OS mouse cursor.
   - **Reveal-lockout timing fix:** Tapping `F` the instant the catch banner appears gets ignored during fade-in and causes an extra `retry tap F 1/5` on every fish. Both engines now track `catch_first_seen` and wait **0.6 s** after the banner first matches before sending `F`.
   - **Pre-sell safety fix:** Right before a scheduled sell trip (`will_sell_after == true`), the catch banner is dismissed with a safe-corner click instead of `F`, so an extra `F` can never cast the rod into the water (where `Q` is blocked).
   - **Fallback timer safety:** If the catch banner never matches before `dismiss_fallback_seconds`, a safe-corner click is used so we don't accidentally double-tap `F` into a cast/cancel.

4. **UE5 Slate Mouse Clicks & Wait-for-Idle-Mouse**
   - Plain `PostMessage(WM_LBUTTONDOWN)` is ignored by UE5 Slate unless the real OS cursor is over the button (UE5 reads `GetCursorPos()`).
   - Snapping the cursor back immediately after async `WM_LBUTTONUP` causes buttons to flash pink hover without registering a click. Verified reliable sequence (in `input.rs` / `background_input.py`):
     1. **Wait-for-Idle-Mouse:** poll `GetCursorPos` and `GetAsyncKeyState(VK_LBUTTON / VK_RBUTTON)` every **30 ms** until no button is held and cursor moves `<= 3 px` for **250 ms**, capped at **1500 ms**.
     2. Record original cursor position, `SetCursorPos` to `ClientToScreen(target)`, post `WM_MOUSEMOVE`.
     3. Wait **60 ms** (hover) → `WM_LBUTTONDOWN` → wait **80 ms** (hold) → `WM_LBUTTONUP` → wait **80 ms** (release settle).
     4. Always restore cursor position (RAII `CursorRestoreGuard` in Rust, `try/finally` in Python).

5. **Post-Quick-Sell Reward Overlay Does Not Dismiss With `F`**
   - After `QUICK SELL` → `Confirm`, a delayed reward overlay (`"Click an empty area to dismiss"` / `"Press empty area to close"`) covers Fish Hold during a ~0.6 s transition.
   - `run_auto_sell` polls up to **6 times** until the reward overlay is dismissed via safe-corner click **and** `Fish Hold` is visible again, then reads updated City Stamina and closes the menu cleanly.

6. **Critical `Esc` Safety Rule**
   - Pressing `Esc` while in NTE's fishing pose (when no Fish Market / Fish Hold menu is open) **kicks the player out to `Fishing Preparations / Start Fishing`**.
   - **Never call `close_menu()` / tap `Esc` unless OCR confirmed `Fish Market` or `Fish Hold` is actually open.**
   - `run_auto_sell` retries opening the menu (`Q`/`R`) up to **2 times** (900 ms wait, 500 ms gap before retry). If neither tab is open afterward, it returns `fish_hold_not_found` **without pressing `Esc`**.
   - `peek_city_stamina` likewise only sets `opened = true` after confirming `Fish Market` or `Fish Hold` is open.

---

## 4. Vision, Auto-Layout & OCR Details

### Calibrated NTE Colors (read-only from Yuiki `settings.json`, with built-in defaults)
- **Yellow marker:** RGB `(254, 247, 162)`, `tol = 9`
- **Green zone:** RGB `(46, 211, 178)`, `tol = 11`
- **Blue bite indicator:** RGB `(32, 123, 251)`, `tol = 10`
- **Saturation floor:** `20%`
- Use **`i32` / `int32`** for RGB squared-distance math (`255 * 255 = 65025` overflows `int16`).

### Steering Direction (Confirmed from Real Yuiki Logs)
- `yellow_x < trig_left` → hold **`D`** (`Right`)
- `yellow_x > trig_right` → hold **`A`** (`Left`)
- Hysteresis uses `tracking_margin` and `settle_zone`, scaled by `height_scale`.

### Any-Screen-Size Normalized Auto-Layout
| Zone | Normalized `(x1, y1, x2, y2)` or `(x, y)` |
| --- | --- |
| Minigame bar | `(0.20, 0.02, 0.80, 0.15)` |
| Bite indicator | `(0.78, 0.72, 1.00, 1.00)` |
| Catch popup | `(0.25, 0.78, 0.75, 0.97)` |
| Safe empty-corner click | `(0.03, 0.05)` |
| Fish Hold tab (inside centered 16:9 rect) | `(0.072, 0.382)` |
| Top-right menu close `X` | `(0.955, 0.058)` |

### Catch Detection & OCR Quirks
- **During fishing:** Uses fast multi-scale grayscale template matching (`detect_catch_scaled`, max downscale width **520 px**, ~2–5 ms per check, <1% CPU). Full OCR is **never** polled continuously during fishing (calling RapidOCR every 0.25 s previously spiked all CPU cores).
- **Note on downscale width:** Keeping max downscale width at `520 px` (instead of `360 px`) is required for `3840×1600` catch banners to score cleanly above `80%`.
- **Rust `Windows.Media.Ocr` quirks:**
  - GDI `GetDIBits` leaves alpha = 0; pass `BitmapAlphaMode::Ignore` when constructing `SoftwareBitmap`.
  - The circular `+` icon beside the stamina cap is occasionally merged as a trailing `0` (e.g., `"670/7000"` instead of `"670/700"`). `parse_pair_slash` corrects `max >= 2000 && max % 10 == 0`.
  - Low-contrast pink single `"Sell"` button is missed on full-frame 720p OCR; handled by `run_native_ocr_crop(..., upscale = 2)`.
- **Python `RapidOCR`:** Initialized with `use_cls=False, intra_op_num_threads=2, inter_op_num_threads=1` to cap CPU usage.

---

## 5. Build, Manifest & Test Fixtures

- **`nte-fisher-rs/build.rs`:** Embeds `app.manifest` (`requireAdministrator` + `PerMonitorV2`) **only when `PROFILE == "release"`**, so `cargo test` runs non-elevated.
- **Windows SDK tool:** Release builds require `rc.exe` on `PATH` (typically `C:\Program Files (x86)\Windows Kits\10\bin\10.0.26100.0\x64`).
- **Rust `windows` 0.58 notes:** `PW_RENDERFULLCONTENT` is defined manually as `const u32 = 2`; `ClientToScreen` is imported from `Win32::Graphics::Gdi`.
- **Test fixtures:**
  - `sell_captures/sell_screen_20261229_104654.png` (Fish Market, 1280×720, `670/700`)
  - `sell_captures/sell_screen_20261229_105552.png` (Fish Hold, 1280×720, `670/700`, `Sell`, `QUICK SELL`)
  - `test_output/nte_preview.png`, `bite.png`, `catch.png`, `minigame.png`
  - Read-only `%APPDATA%\Yuiki FQOL\captures\{bite,minigame}.png` and `templates\catch.png`
- **Known non-blocking warnings:** Rust release/test builds emit 5–6 pre-existing `dead_code` warnings for unused struct fields/methods (`pid`, `stamina_before`, `catch_pct`, `steer`, `as_str`, `source_path`, `green_px`, `yellow_px`).
