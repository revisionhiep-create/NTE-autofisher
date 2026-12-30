# NTE Auto-Fisher

Hands-free background auto-fishing tool for **Neverness to Everness (NTE)** (`HTGame.exe`).

It reads the game window in the background via Win32 `PrintWindow` and sends keyboard/mouse messages via `PostMessageW`, so **NTE can stay unfocused behind other windows** while you keep using your PC.

- **Primary app:** `NTE-Auto-Fisher.exe` (~5.2 MB self-contained native Rust executable using built-in Windows 10/11 OCR). Download the latest prebuilt binary from [GitHub Releases](https://github.com/revisionhiep-create/NTE-autofisher/releases), or build locally with `scripts/verify.ps1 -WithReleaseBuild`.
- **Backup app:** Python version in `nte_gamepad_fisher/` (launched via `run_auto_fisher.bat`).
- **Zero mouse movement during fishing:** Catch popups are dismissed by tapping `F` in the background. Cursor-assist clicks are only used when auto-selling (and rare fallback/stuck recovery), and they wait briefly for your mouse to pause first.
- **Auto-sell & City Stamina tracking:** Periodically opens the fishing menu (`Q` or `R`), switches to **Fish Hold**, clicks **QUICK SELL** → **Confirm**, dismisses the reward popup, reads updated City Stamina, and stops automatically when City Stamina hits `0` (leaving the window open at `STOPPED` so you can see your catch count and log).

> **Optional calibrated color import**
> - Built-in NTE color defaults work out of the box with zero setup.
> - If `%APPDATA%\Yuiki FQOL\settings.json` is present on your PC, it is read strictly **read-only** as an optional source of calibrated color thresholds.

For internal design, state machine flow, and hard-won NTE/UE5 quirks, see [ARCHITECTURE.md](ARCHITECTURE.md).

---

## Quick Start

> **Recommended Display Settings**
> - Use **Windowed mode** at a standard **16:9** resolution (such as `1280×720` or `1920×1080`).
> - Avoid **ultrawide** aspect ratios and **exclusive fullscreen** for the most reliable background capture, catch detection, and auto-sell button clicks.

1. Stand at a fishing spot in NTE and enter the fishing pose (after clicking **Start Fishing**).
   - Keep the game window **un-minimized** (it can be fully covered behind Chrome, Discord, etc.).
2. Launch **`NTE-Auto-Fisher.exe`** (or local `NTE Auto-Fisher.exe`).
   - It automatically asks for Administrator privileges (required because `HTGame.exe` runs elevated; without Admin, `PrintWindow` returns `err=5`).
3. Confirm **Window:** shows `HTGame.exe | NTE` (click **Rescan** if needed).
4. Adjust auto-sell settings if desired:
   - **Auto-sell every N fish** (saved in `fisher_rs_config.json` next to the executable).
   - **Use Quick Sell** (sells all unlocked fish in one batch).
   - **Stop when City Stamina hits 0** (dynamically tracks actual stamina spent per fish, so double-stamina weeks work automatically with no extra checkbox).
   - **Key:** `Q` (default) or `R`.
5. Click **Start (F6)** — or press global hotkey **`F6`** anytime to Start/Stop.
6. Use **Sell Now** (when stopped) to run a single manual Quick Sell cycle and check your City Stamina.
7. When City Stamina reaches `0`, fishing stops and the menu closes automatically while the app stays open at `STOPPED` with your final stats and log.

### Python backup launcher
Create a virtual environment and install dependencies from `requirements.txt`, then run **`run_auto_fisher.bat`** (auto-elevates as Admin and launches `nte_background_fisher.py` using `.venv`).

---

## Folder Map

| Path | Purpose |
| --- | --- |
| `nte-fisher-rs/` | Rust source project (`src/*.rs`, `Cargo.toml`, `build.rs`, `app.manifest`, `assets/catch_prompt.png`) |
| `nte_gamepad_fisher/` | Python backup package (mirrors Rust logic and uses RapidOCR) |
| `nte_background_fisher.py` | Entry point for the Python Tkinter GUI |
| `run_auto_fisher.bat` | Auto-elevated launcher for the Python backup app |
| `requirements.txt` | Python dependencies for the backup app and tests |
| `scripts/verify.ps1` | Local build and test verification script |
| `.github/workflows/` | GitHub Actions CI and Release workflows |
| `tests/` | Python `pytest` test suite (40 tests) |
| `sell_captures/` | Real 1280×720 Fish Market / Fish Hold screenshots & OCR JSON fixtures used by tests |
| `test_output/` | Sample capture fixtures (`nte_preview.png`, `bite.png`, `catch.png`, `minigame.png`) used by tests |
| `test_unfocused_gamepad.py`, `run_gamepad_test.bat` | Early probe scripts confirming NTE ignores virtual Xbox gamepads while unfocused |

---

## Build & Test Commands (Windows PowerShell 5.1)

### Run tests (Rust + Python if `.venv` is present)
```powershell
powershell -ExecutionPolicy Bypass -File scripts/verify.ps1
```

### Run tests and build local `NTE Auto-Fisher.exe`
Requires the Rust toolchain and Windows SDK (`rc.exe`) so `build.rs` can embed `app.manifest`:
```powershell
powershell -ExecutionPolicy Bypass -File scripts/verify.ps1 -WithReleaseBuild
```
*Close `NTE Auto-Fisher.exe` first if Windows reports the file is locked.*

### Python tests only
```powershell
.\.venv\Scripts\python.exe -m pytest -v tests
```

---

## Troubleshooting

- **`Capture blocked (err=5)`:** Run `NTE-Auto-Fisher.exe` (or `run_auto_fisher.bat`) as Administrator because `HTGame.exe` runs elevated.
- **`NTE window is minimized`:** Restore NTE from the taskbar. It does **not** need focus and can sit completely behind other windows.
- **Wrong window picked:** Click **Rescan** and choose `HTGame.exe | NTE` from the dropdown.
- **Quick Sell / Fish Hold not found:** Make sure your character is standing in the active fishing pose (not on the `Fishing Preparations / Start Fishing` screen and not mid-cast). Check `fisher_rs.log` next to the executable for exact state transitions.
