"""Interactive probe for testing background window capture and unfocused Xbox gamepad input in NTE."""

from __future__ import annotations

import ctypes
from pathlib import Path
import sys
import time

import cv2

from nte_gamepad_fisher.background_input import post_key_hold, post_left_click
from nte_gamepad_fisher.settings_loader import (
    Region,
    YuikiSettings,
    load_yuiki_settings,
    region_to_window_local,
)
from nte_gamepad_fisher.window_capture import (
    WindowInfo,
    capture_window_bgr_with_error,
    enable_dpi_awareness,
    find_nte_window,
    get_window_info,
    is_frame_mostly_black,
    is_running_as_admin,
    list_visible_windows,
)

OUTPUT_DIR = Path(__file__).resolve().parent / "test_output"
XINPUT_GAMEPAD_A = 0x1000


def _print_settings(settings: YuikiSettings) -> None:
    print(f"Loaded settings (read-only): {settings.source_path}")
    for label, reg in (
        ("Minigame", settings.minigame),
        ("Bite", settings.bite),
        ("Catch", settings.catch),
    ):
        print(f"  {label:8s}: x={reg.x}, y={reg.y}, w={reg.w}, h={reg.h}")


def _select_window() -> WindowInfo | None:
    windows = list_visible_windows()
    detected = find_nte_window(windows)
    if detected is not None:
        print(
            f"\nAuto-detected NTE window: [{detected.process_name}] "
            f"{detected.title!r} ({detected.client_width}x{detected.client_height} "
            f"at {detected.client_left},{detected.client_top}, minimized={detected.is_minimized})"
        )
        ans = input("Use this window? [Y/n]: ").strip().lower()
        if ans in ("", "y", "yes"):
            return detected

    print("\nAvailable visible windows:")
    for idx, win in enumerate(windows, start=1):
        status = "MINIMIZED" if win.is_minimized else f"{win.client_width}x{win.client_height}"
        print(f"  [{idx:2d}] {win.process_name or '?'} | {win.title} ({status})")
    print("  [ 0] Cancel")

    while True:
        raw = input("\nEnter window number: ").strip()
        if raw == "0":
            return None
        if raw.isdigit():
            choice = int(raw)
            if 1 <= choice <= len(windows):
                return windows[choice - 1]
        print("Invalid selection, try again.")


def _save_preview(frame, out_path: Path, max_width: int = 1280) -> None:
    h, w = frame.shape[:2]
    if w > max_width:
        scale = max_width / float(w)
        resized = cv2.resize(frame, (max_width, max(1, int(round(h * scale)))))
    else:
        resized = frame
    cv2.imwrite(str(out_path), resized)


def run_capture_test(hwnd: int, settings: YuikiSettings) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    info = get_window_info(hwnd)
    if info is None:
        print("Window no longer exists.")
        return
    if info.is_minimized:
        print("WARNING: Window is minimized. Restore it (it can be covered by other windows).")
        return

    print(
        f"\n--- Test A: Background Window Capture ---\n"
        f"Client rect: left={info.client_left}, top={info.client_top}, "
        f"size={info.client_width}x{info.client_height}"
    )
    frame, err = capture_window_bgr_with_error(hwnd)
    if frame is None:
        if err == 5:
            print("FAIL: PrintWindow returned ERROR_ACCESS_DENIED (err=5).")
            print("  NTE (HTGame.exe) runs as Administrator, so run this script as Administrator.")
            print("  Double-click run_gamepad_test.bat to auto-elevate.")
        else:
            print(f"FAIL: PrintWindow returned no frame (Win32 error={err}).")
        return

    h, w = frame.shape[:2]
    mean_val = float(frame.mean())
    mostly_black = is_frame_mostly_black(frame)
    print(f"Captured frame: {w}x{h}, mean brightness={mean_val:.2f}")
    if mostly_black:
        print("WARNING: Captured frame appears mostly BLACK (DirectX/exclusive mode may block PrintWindow).")
    else:
        print("OK: Captured frame is NOT black.")

    preview_path = OUTPUT_DIR / "nte_preview.png"
    _save_preview(frame, preview_path)
    print(f"Saved preview: {preview_path}")

    regions: list[tuple[str, Region]] = [
        ("minigame", settings.minigame),
        ("bite", settings.bite),
        ("catch", settings.catch),
    ]
    for name, reg in regions:
        local = region_to_window_local(
            reg, info.client_left, info.client_top, w, h
        )
        if local is None:
            print(f"  {name:8s}: OUT OF BOUNDS / unconfigured for this window")
            continue
        x1, y1, x2, y2 = local
        crop = frame[y1:y2, x1:x2]
        crop_path = OUTPUT_DIR / f"{name}.png"
        cv2.imwrite(str(crop_path), crop)
        print(f"  {name:8s}: saved {crop_path.name} ({x2 - x1}x{y2 - y1}, local=({x1},{y1})-({x2},{y2}))")


def _tap_button(gamepad, button, label: str, hold: float = 0.12) -> None:
    print(f"Sending {label} (hold {hold:.2f}s) while this terminal stays focused...")
    try:
        gamepad.press_button(button=button)
        gamepad.update()
        time.sleep(hold)
    finally:
        gamepad.release_button(button=button)
        gamepad.update()
    print(f"Released {label}.")


def _tap_right_trigger(gamepad, hold: float = 0.12) -> None:
    print(f"Sending RT (hold {hold:.2f}s) while this terminal stays focused...")
    try:
        gamepad.right_trigger_float(value_float=1.0)
        gamepad.update()
        time.sleep(hold)
    finally:
        gamepad.right_trigger_float(value_float=0.0)
        gamepad.update()
    print("Released RT.")


def _nudge_left_stick(gamepad, hold: float = 0.30) -> None:
    print(f"Nudging Left Stick LEFT ({hold:.2f}s) then RIGHT ({hold:.2f}s)...")
    try:
        gamepad.left_joystick_float(x_value_float=-1.0, y_value_float=0.0)
        gamepad.update()
        time.sleep(hold)
        gamepad.left_joystick_float(x_value_float=1.0, y_value_float=0.0)
        gamepad.update()
        time.sleep(hold)
    finally:
        gamepad.left_joystick_float(x_value_float=0.0, y_value_float=0.0)
        gamepad.update()
    print("Left Stick centered.")


class _XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", ctypes.c_ushort),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class _XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", ctypes.c_uint32),
        ("Gamepad", _XINPUT_GAMEPAD),
    ]


def _load_xinput():
    for dll_name in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
        try:
            return ctypes.windll.LoadLibrary(dll_name)
        except OSError:
            continue
    return None


def _get_connected_xinput_slots(xinput) -> list[int]:
    if xinput is None:
        return []
    slots: list[int] = []
    for i in range(4):
        state = _XINPUT_STATE()
        if xinput.XInputGetState(i, ctypes.byref(state)) == 0:
            slots.append(i)
    return slots


def _verify_xinput_slot(xinput, gamepad, button_a) -> int | None:
    if xinput is None:
        print("XInput self-check skipped (could not load xinput DLL).")
        return None
    detected_slot: int | None = None
    try:
        gamepad.press_button(button=button_a)
        gamepad.update()
        time.sleep(0.08)
        for i in range(4):
            state = _XINPUT_STATE()
            if xinput.XInputGetState(i, ctypes.byref(state)) == 0:
                if state.Gamepad.wButtons & XINPUT_GAMEPAD_A:
                    detected_slot = i
                    break
    finally:
        gamepad.release_button(button=button_a)
        gamepad.update()

    if detected_slot is None:
        print("XInput self-check FAILED: no XInput slot saw virtual button A.")
    elif detected_slot == 0:
        print("XInput self-check PASSED on Slot 0.")
    else:
        print(
            f"XInput self-check PASSED on Slot {detected_slot} "
            f"(NOTE: another controller already occupies Slot 0 — NTE may only listen to Slot 0)."
        )
    return detected_slot


def _run_postmessage_ad_test(hwnd: int, wake_window: bool) -> None:
    mode = "with WM_ACTIVATE/WM_SETFOCUS" if wake_window else "plain PostMessage"
    print(f"\nSending background A (0.8s) then D (0.8s) via {mode} while NTE stays unfocused...")
    ok_a = post_key_hold(hwnd, ord("A"), hold_seconds=0.8, wake_window=wake_window)
    time.sleep(0.15)
    ok_d = post_key_hold(hwnd, ord("D"), hold_seconds=0.8, wake_window=wake_window)
    print(f"Done (PostMessage ok: A={ok_a}, D={ok_d}). Watch if your character moved while unfocused!")


def _run_postmessage_f_test(hwnd: int) -> None:
    print("\nSending background F (0.12s) with WM_ACTIVATE/WM_SETFOCUS while NTE stays unfocused...")
    ok_f = post_key_hold(hwnd, ord("F"), hold_seconds=0.12, wake_window=True)
    print(f"Done (PostMessage ok: F={ok_f}). Watch if NTE cast/interacted while unfocused!")


def _run_focused_test(gamepad, button_a) -> None:
    print("\nFocused test starting — click into NTE NOW!")
    for n in (3, 2, 1):
        print(f"  {n}...")
        time.sleep(1.0)
    print("Sending Left Stick LEFT (0.5s) -> RIGHT (0.5s) -> Tap A (0.12s)...")
    try:
        gamepad.left_joystick_float(x_value_float=-1.0, y_value_float=0.0)
        gamepad.update()
        time.sleep(0.5)
        gamepad.left_joystick_float(x_value_float=1.0, y_value_float=0.0)
        gamepad.update()
        time.sleep(0.5)
    finally:
        gamepad.left_joystick_float(x_value_float=0.0, y_value_float=0.0)
        gamepad.update()
    time.sleep(0.15)
    _tap_button(gamepad, button_a, "A")
    print("Focused test finished! Return to this terminal and note if NTE reacted.")


def run_gamepad_test(hwnd: int, settings: YuikiSettings) -> None:
    try:
        import vgamepad as vg
    except ImportError as exc:
        print(f"\nERROR: vgamepad is not installed ({exc}).")
        print("Install ViGEmBus first, then run: .venv\\Scripts\\python.exe -m pip install vgamepad")
        return

    print("\n--- Test B: Unfocused vs Focused Virtual Xbox 360 Gamepad Test ---")
    xinput = _load_xinput()
    before_slots = _get_connected_xinput_slots(xinput)
    print(f"XInput slots already connected before virtual gamepad: {before_slots or 'none'}")
    if before_slots:
        print(
            "NOTE: Close any other run_gamepad_test.bat window or unplug extra controllers "
            "if you want the virtual controller on Slot 0."
        )

    print("Connecting virtual Xbox 360 controller...")
    gamepad = vg.VX360Gamepad()
    time.sleep(1.0)
    btn = vg.XUSB_BUTTON
    _verify_xinput_slot(xinput, gamepad, btn.XUSB_GAMEPAD_A)

    print("\nConnected! Keep THIS terminal focused (do NOT click NTE) for [1]-[7].")
    print("Use [f] to test with NTE focused (3s countdown).")
    print("Watch NTE on screen and note:")
    print("  1. Does NTE react to inputs while unfocused?")
    print("  2. Does NTE react to inputs when focused ([f])?")
    print("  3. Which Xbox buttons appear on-screen for Cast, Hook, Minigame Steer, and Close Catch?")

    try:
        while True:
            print(
                "\nGamepad: [1] A  [2] B  [3] X  [4] Y  [5] RT  [6] Nudge Stick  [7] Long Stick (1s)\n"
                "         [f] Focused test (3s countdown — click NTE!)\n"
                "Background PostMessage (keep THIS terminal focused):\n"
                "         [p] A/D plain   [w] A/D with WM_ACTIVATE   [k] F with WM_ACTIVATE\n"
                "Other:   [c] Re-capture  [q] Quit"
            )
            cmd = input("Choice: ").strip().lower()
            if cmd == "1":
                _tap_button(gamepad, btn.XUSB_GAMEPAD_A, "A")
            elif cmd == "2":
                _tap_button(gamepad, btn.XUSB_GAMEPAD_B, "B")
            elif cmd == "3":
                _tap_button(gamepad, btn.XUSB_GAMEPAD_X, "X")
            elif cmd == "4":
                _tap_button(gamepad, btn.XUSB_GAMEPAD_Y, "Y")
            elif cmd == "5":
                _tap_right_trigger(gamepad)
            elif cmd == "6":
                _nudge_left_stick(gamepad)
            elif cmd == "7":
                _nudge_left_stick(gamepad, hold=1.0)
            elif cmd == "f":
                _run_focused_test(gamepad, btn.XUSB_GAMEPAD_A)
            elif cmd == "p":
                _run_postmessage_ad_test(hwnd, wake_window=False)
            elif cmd == "w":
                _run_postmessage_ad_test(hwnd, wake_window=True)
            elif cmd == "k":
                _run_postmessage_f_test(hwnd)
            elif cmd == "c":
                run_capture_test(hwnd, settings)
            elif cmd == "q":
                break
            else:
                print("Unknown choice.")
    finally:
        print("Resetting and disconnecting virtual controller...")
        gamepad.reset()
        gamepad.update()
        del gamepad


def main() -> int:
    dpi_mode = enable_dpi_awareness()
    print(f"DPI awareness: {dpi_mode}")
    if not is_running_as_admin():
        print(
            "WARNING: Not running as Administrator! NTE (HTGame.exe) runs elevated,\n"
            "  so background window capture will fail with err=5. Use run_gamepad_test.bat to auto-elevate."
        )
    else:
        print("Privilege check: running as Administrator (OK).")

    try:
        settings = load_yuiki_settings()
    except Exception as exc:
        print(f"ERROR loading Yuiki FQOL settings.json: {exc}")
        return 1
    _print_settings(settings)

    win = _select_window()
    if win is None:
        print("Cancelled.")
        return 0

    run_capture_test(win.hwnd, settings)
    run_gamepad_test(win.hwnd, settings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
