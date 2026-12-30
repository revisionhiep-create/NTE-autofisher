use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use windows::Win32::Foundation::HWND;
use windows::Win32::UI::Input::KeyboardAndMouse::{
    RegisterHotKey, UnregisterHotKey, HOT_KEY_MODIFIERS, MOD_NOREPEAT, VK_F6,
};
use windows::Win32::UI::WindowsAndMessaging::{
    GetMessageW, PeekMessageW, MSG, PM_NOREMOVE, WM_HOTKEY,
};

const HOTKEY_ID: i32 = 1;

pub struct GlobalF6Hotkey {
    stop: Arc<AtomicBool>,
    handle: Option<JoinHandle<()>>,
}

impl GlobalF6Hotkey {
    pub fn start<F>(on_press: F) -> Self
    where
        F: Fn() + Send + 'static,
    {
        let stop = Arc::new(AtomicBool::new(false));
        let stop_bg = stop.clone();
        let handle = thread::spawn(move || unsafe {
            let mut msg = MSG::default();
            // Force message queue creation on this thread.
            let _ = PeekMessageW(&mut msg, HWND::default(), 0, 0, PM_NOREMOVE);
            let mods = HOT_KEY_MODIFIERS(MOD_NOREPEAT.0);
            if RegisterHotKey(HWND::default(), HOTKEY_ID, mods, VK_F6.0 as u32).is_err() {
                return;
            }
            while !stop_bg.load(Ordering::Relaxed) {
                let res = GetMessageW(&mut msg, HWND::default(), 0, 0);
                if res.0 <= 0 {
                    break;
                }
                if msg.message == WM_HOTKEY && msg.wParam.0 as i32 == HOTKEY_ID {
                    on_press();
                }
            }
            let _ = UnregisterHotKey(HWND::default(), HOTKEY_ID);
        });
        Self {
            stop,
            handle: Some(handle),
        }
    }
}

impl Drop for GlobalF6Hotkey {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        // Thread unblocks on next message or process exit.
        let _ = self.handle.take();
    }
}
