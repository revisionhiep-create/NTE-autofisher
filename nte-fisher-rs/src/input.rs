use std::collections::HashSet;
use std::ffi::c_void;
use std::thread;
use std::time::Duration;
use windows::Win32::Foundation::{HWND, LPARAM, POINT, WPARAM};
use windows::Win32::Graphics::Gdi::ClientToScreen;
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetAsyncKeyState, MapVirtualKeyW, MAPVK_VK_TO_VSC, VK_LBUTTON, VK_RBUTTON,
};
use windows::Win32::UI::WindowsAndMessaging::{
    GetCursorPos, PostMessageW, SetCursorPos, WA_ACTIVE, WM_ACTIVATE, WM_KEYDOWN, WM_KEYUP,
    WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE, WM_SETFOCUS,
};

pub const VK_A: u32 = b'A' as u32;
pub const VK_D: u32 = b'D' as u32;
pub const VK_F: u32 = b'F' as u32;
pub const VK_Q: u32 = b'Q' as u32;
pub const VK_R: u32 = b'R' as u32;
pub const VK_ESCAPE: u32 = 0x1B;
const MK_LBUTTON: usize = 0x0001;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Steer {
    None,
    Left,
    Right,
}

impl Steer {
    pub fn as_str(&self) -> &'static str {
        match self {
            Steer::None => "none",
            Steer::Left => "left",
            Steer::Right => "right",
        }
    }
}

pub fn make_key_lparam(vk: u32, is_up: bool, scan_code_override: Option<u32>) -> isize {
    let scan = scan_code_override
        .unwrap_or_else(|| unsafe { MapVirtualKeyW(vk, MAPVK_VK_TO_VSC) });
    let mut lparam: u32 = 1 | ((scan & 0xFF) << 16);
    if is_up {
        lparam |= (1 << 30) | (1 << 31);
    }
    lparam as i32 as isize
}

pub fn make_mouse_lparam(x: i32, y: i32) -> isize {
    let packed = (((y as u32) & 0xFFFF) << 16) | ((x as u32) & 0xFFFF);
    packed as i32 as isize
}

fn post_message(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> bool {
    unsafe { PostMessageW(HWND(hwnd as *mut c_void), msg, WPARAM(wparam), LPARAM(lparam)).is_ok() }
}

fn is_mouse_button_down() -> bool {
    unsafe {
        ((GetAsyncKeyState(VK_LBUTTON.0 as i32) as u16) & 0x8000) != 0
            || ((GetAsyncKeyState(VK_RBUTTON.0 as i32) as u16) & 0x8000) != 0
    }
}

pub fn wait_for_idle_mouse_with<FPos, FBtn, FSleep>(
    max_wait_ms: u64,
    quiet_ms: u64,
    poll_ms: u64,
    mut get_pos: FPos,
    mut is_btn_down: FBtn,
    mut sleep_ms: FSleep,
) -> u64
where
    FPos: FnMut() -> Option<(i32, i32)>,
    FBtn: FnMut() -> bool,
    FSleep: FnMut(u64),
{
    let mut elapsed_ms = 0u64;
    let mut quiet_ms_acc = 0u64;
    let mut last_pos = get_pos();
    let poll = poll_ms.max(1);

    while elapsed_ms < max_wait_ms {
        let btn_down = is_btn_down();
        let pos = get_pos();
        let moved = match (last_pos, pos) {
            (Some((lx, ly)), Some((x, y))) => (x - lx).abs() > 3 || (y - ly).abs() > 3,
            _ => false,
        };
        if btn_down || moved {
            quiet_ms_acc = 0;
            last_pos = pos;
        } else if quiet_ms_acc >= quiet_ms {
            return elapsed_ms;
        }
        let step = poll.min(max_wait_ms - elapsed_ms);
        sleep_ms(step);
        elapsed_ms += step;
        if !(btn_down || moved) {
            quiet_ms_acc += step;
        }
    }
    elapsed_ms
}

pub fn wait_for_idle_mouse(max_wait_ms: u64, quiet_ms: u64) {
    wait_for_idle_mouse_with(
        max_wait_ms,
        quiet_ms,
        30,
        || {
            let mut pt = POINT::default();
            if unsafe { GetCursorPos(&mut pt).is_ok() } {
                Some((pt.x, pt.y))
            } else {
                None
            }
        },
        is_mouse_button_down,
        |ms| thread::sleep(Duration::from_millis(ms)),
    );
}

struct CursorRestoreGuard {
    old_pos: Option<POINT>,
}

impl Drop for CursorRestoreGuard {
    fn drop(&mut self) {
        if let Some(pt) = self.old_pos {
            unsafe {
                let _ = SetCursorPos(pt.x, pt.y);
            }
        }
    }
}

pub trait InputDriver {
    fn current_steer(&self) -> Steer;
    fn set_options(&mut self, wake_window: bool, cursor_assist: bool);
    fn tap_key(&mut self, vk: u32, hold_ms: u64) -> bool;
    fn set_steer(&mut self, dir: Steer);
    fn click_client(&mut self, x: i32, y: i32) -> bool;
    fn release_all(&mut self);
}

pub struct BackgroundInputController {
    hwnd: isize,
    wake_window: bool,
    cursor_assist: bool,
    held_keys: HashSet<u32>,
    current_steer: Steer,
}

impl BackgroundInputController {
    pub fn new(hwnd: isize, wake_window: bool, cursor_assist: bool) -> Self {
        Self {
            hwnd,
            wake_window,
            cursor_assist,
            held_keys: HashSet::new(),
            current_steer: Steer::None,
        }
    }

    fn wake(&self) -> bool {
        if !self.wake_window {
            return true;
        }
        let ok1 = post_message(self.hwnd, WM_ACTIVATE, WA_ACTIVE as usize, 0);
        let ok2 = post_message(self.hwnd, WM_SETFOCUS, 0, 0);
        ok1 && ok2
    }

    fn key_down(&mut self, vk: u32) -> bool {
        if self.held_keys.contains(&vk) {
            return true;
        }
        self.wake();
        let ok = post_message(self.hwnd, WM_KEYDOWN, vk as usize, make_key_lparam(vk, false, None));
        self.held_keys.insert(vk);
        ok
    }

    fn key_up(&mut self, vk: u32) -> bool {
        if !self.held_keys.remove(&vk) {
            return true;
        }
        post_message(self.hwnd, WM_KEYUP, vk as usize, make_key_lparam(vk, true, None))
    }
}

impl InputDriver for BackgroundInputController {
    fn current_steer(&self) -> Steer {
        self.current_steer
    }

    fn set_options(&mut self, wake_window: bool, cursor_assist: bool) {
        self.wake_window = wake_window;
        self.cursor_assist = cursor_assist;
    }

    fn tap_key(&mut self, vk: u32, hold_ms: u64) -> bool {
        let mut ok = self.wake();
        ok = post_message(self.hwnd, WM_KEYDOWN, vk as usize, make_key_lparam(vk, false, None)) && ok;
        thread::sleep(Duration::from_millis(hold_ms));
        ok = post_message(self.hwnd, WM_KEYUP, vk as usize, make_key_lparam(vk, true, None)) && ok;
        self.held_keys.remove(&vk);
        ok
    }

    fn set_steer(&mut self, dir: Steer) {
        if dir == self.current_steer {
            return;
        }
        match dir {
            Steer::Left => {
                self.key_up(VK_D);
                self.key_down(VK_A);
            }
            Steer::Right => {
                self.key_up(VK_A);
                self.key_down(VK_D);
            }
            Steer::None => {
                self.key_up(VK_A);
                self.key_up(VK_D);
            }
        }
        self.current_steer = dir;
    }

    fn click_client(&mut self, x: i32, y: i32) -> bool {
        // RAII guard ensures cursor is always restored even on early return/panic.
        let _restore = if self.cursor_assist {
            wait_for_idle_mouse(1500, 250);
            let mut old_pt = POINT::default();
            let got_old = unsafe { GetCursorPos(&mut old_pt).is_ok() };
            let mut target_pt = POINT { x, y };
            let got_target = unsafe { ClientToScreen(HWND(self.hwnd as *mut c_void), &mut target_pt).as_bool() };
            if got_target {
                let moved = unsafe { SetCursorPos(target_pt.x, target_pt.y).is_ok() };
                CursorRestoreGuard {
                    old_pos: if got_old && moved { Some(old_pt) } else { None },
                }
            } else {
                CursorRestoreGuard { old_pos: None }
            }
        } else {
            CursorRestoreGuard { old_pos: None }
        };

        let mut ok = self.wake();
        let lparam = make_mouse_lparam(x, y);
        ok = post_message(self.hwnd, WM_MOUSEMOVE, 0, lparam) && ok;
        // Let Unreal Engine register hover state before pressing down.
        thread::sleep(Duration::from_millis(60));
        ok = post_message(self.hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam) && ok;
        thread::sleep(Duration::from_millis(80));
        ok = post_message(self.hwnd, WM_LBUTTONUP, 0, lparam) && ok;
        // Keep cursor on target briefly so UE5 processes WM_LBUTTONUP on its next tick.
        if self.cursor_assist {
            thread::sleep(Duration::from_millis(80));
        }
        ok
    }

    fn release_all(&mut self) {
        let keys: Vec<u32> = self.held_keys.iter().copied().collect();
        for vk in keys {
            self.key_up(vk);
        }
        self.current_steer = Steer::None;
    }
}

impl Drop for BackgroundInputController {
    fn drop(&mut self) {
        self.release_all();
    }
}
