use std::ffi::c_void;
use std::path::Path;
use windows::core::PWSTR;
use windows::Win32::Foundation::{BOOL, CloseHandle, GetLastError, HWND, LPARAM, POINT, RECT};
use windows::Win32::Graphics::Gdi::{
    BI_RGB, BITMAPINFO, BITMAPINFOHEADER, ClientToScreen, CreateCompatibleBitmap, CreateCompatibleDC,
    DeleteDC, DeleteObject, DIB_RGB_COLORS, GetDC, GetDIBits, HBITMAP, HDC, HGDIOBJ, ReleaseDC,
    SelectObject,
};
use windows::Win32::Storage::Xps::{PW_CLIENTONLY, PRINT_WINDOW_FLAGS, PrintWindow};
const PW_RENDERFULLCONTENT: u32 = 0x0000_0002;
use windows::Win32::System::Threading::{
    OpenProcess, QueryFullProcessImageNameW, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
};
use windows::Win32::UI::HiDpi::{
    DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetProcessDpiAwarenessContext,
};
use windows::Win32::UI::Shell::IsUserAnAdmin;
use windows::Win32::UI::WindowsAndMessaging::{
    EnumWindows, GetClientRect, GetWindowRect, GetWindowTextLengthW,
    GetWindowTextW, GetWindowThreadProcessId, IsIconic, IsWindow, IsWindowVisible,
};

#[derive(Debug, Clone)]
pub struct FrameBgra {
    pub width: u32,
    pub height: u32,
    pub data: Vec<u8>, // BGRA, width * height * 4 bytes
}

impl FrameBgra {
    pub fn is_empty(&self) -> bool {
        self.width == 0 || self.height == 0 || self.data.is_empty()
    }
}

#[derive(Debug, Clone)]
pub struct WindowInfo {
    pub hwnd: isize,
    pub pid: u32,
    pub process_name: String,
    pub title: String,
    pub client_left: i32,
    pub client_top: i32,
    pub client_width: u32,
    pub client_height: u32,
    pub is_minimized: bool,
}

impl WindowInfo {
    pub fn display_label(&self) -> String {
        let proc = if self.process_name.is_empty() {
            "?"
        } else {
            &self.process_name
        };
        let title_trimmed = self.title.trim();
        let title = if title_trimmed.is_empty() {
            "(untitled)".to_string()
        } else if title_trimmed.chars().count() > 34 {
            format!(
                "{}...",
                title_trimmed.chars().take(31).collect::<String>()
            )
        } else {
            title_trimmed.to_string()
        };
        let size = if self.is_minimized {
            "MINIMIZED".to_string()
        } else {
            format!("{}×{}", self.client_width, self.client_height)
        };
        format!("{proc} | {title} ({size})")
    }
}

pub fn enable_dpi_awareness() {
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    }
}

pub fn is_running_as_admin() -> bool {
    unsafe { IsUserAnAdmin().as_bool() }
}

fn hwnd_from(raw: isize) -> HWND {
    HWND(raw as *mut c_void)
}

fn get_process_name(pid: u32) -> String {
    if pid == 0 {
        return String::new();
    }
    unsafe {
        let Ok(handle) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else {
            return String::new();
        };
        let mut buf = vec![0u16; 1024];
        let mut size = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(
            handle,
            PROCESS_NAME_WIN32,
            PWSTR(buf.as_mut_ptr()),
            &mut size,
        )
        .is_ok();
        let _ = CloseHandle(handle);
        if !ok {
            return String::new();
        }
        let full = String::from_utf16_lossy(&buf[..size as usize]);
        Path::new(&full)
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default()
    }
}

fn get_window_title(hwnd: HWND) -> String {
    unsafe {
        let len = GetWindowTextLengthW(hwnd);
        if len <= 0 {
            return String::new();
        }
        let mut buf = vec![0u16; (len + 1) as usize];
        let written = GetWindowTextW(hwnd, &mut buf);
        String::from_utf16_lossy(&buf[..written as usize])
    }
}

pub fn get_window_info(raw_hwnd: isize) -> Option<WindowInfo> {
    let hwnd = hwnd_from(raw_hwnd);
    unsafe {
        if !IsWindow(hwnd).as_bool() {
            return None;
        }
        let mut pid = 0u32;
        GetWindowThreadProcessId(hwnd, Some(&mut pid));
        let is_minimized = IsIconic(hwnd).as_bool();
        let mut client = RECT::default();
        let _ = GetClientRect(hwnd, &mut client);
        let mut origin = POINT { x: 0, y: 0 };
        let _ = ClientToScreen(hwnd, &mut origin);
        Some(WindowInfo {
            hwnd: raw_hwnd,
            pid,
            process_name: get_process_name(pid),
            title: get_window_title(hwnd),
            client_left: origin.x,
            client_top: origin.y,
            client_width: (client.right - client.left).max(0) as u32,
            client_height: (client.bottom - client.top).max(0) as u32,
            is_minimized,
        })
    }
}

unsafe extern "system" fn enum_windows_proc(hwnd: HWND, lparam: LPARAM) -> BOOL {
    let out = &mut *(lparam.0 as *mut Vec<WindowInfo>);
    if !IsWindowVisible(hwnd).as_bool() {
        return BOOL(1);
    }
    let title = get_window_title(hwnd);
    if title.trim().is_empty() {
        return BOOL(1);
    }
    if let Some(info) = get_window_info(hwnd.0 as isize) {
        if info.is_minimized || (info.client_width >= 200 && info.client_height >= 200) {
            out.push(info);
        }
    }
    BOOL(1)
}

pub fn list_visible_windows() -> Vec<WindowInfo> {
    let mut windows: Vec<WindowInfo> = Vec::new();
    unsafe {
        let _ = EnumWindows(
            Some(enum_windows_proc),
            LPARAM(&mut windows as *mut Vec<WindowInfo> as isize),
        );
    }
    windows.sort_by_key(|w| {
        (
            w.is_minimized,
            std::cmp::Reverse((w.client_width as u64) * (w.client_height as u64)),
        )
    });
    windows
}

const NTE_KEYWORDS: &[&str] = &["nte", "neverness", "ht-win64", "htgame", "异环"];
const EXCLUDED_KEYWORDS: &[&str] = &["yuiki", "antigravity", "auto-fisher", "nte-fisher"];
const EXCLUDED_PROCESSES: &[&str] = &[
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "windowsterminal.exe",
    "python.exe",
    "pythonw.exe",
    "code.exe",
    "nte auto-fisher.exe",
    "nte-fisher-rs.exe",
];

pub fn find_nte_window(windows: &[WindowInfo]) -> Option<WindowInfo> {
    let mut best: Option<(i32, u64, WindowInfo)> = None;
    for win in windows {
        let proc_low = win.process_name.to_lowercase();
        let title_low = win.title.to_lowercase();
        if EXCLUDED_PROCESSES.contains(&proc_low.as_str()) {
            continue;
        }
        let hay = format!("{proc_low} {title_low}");
        if EXCLUDED_KEYWORDS.iter().any(|k| hay.contains(k)) {
            continue;
        }
        if !NTE_KEYWORDS.iter().any(|k| hay.contains(k)) {
            continue;
        }

        let mut score = 0i32;
        if proc_low.contains("htgame.exe") || proc_low.contains("ht-win64") {
            score += 200;
        }
        if title_low.contains("neverness") || title_low.contains("异环") {
            score += 80;
        }
        if proc_low.contains("nte") || title_low.contains("nte") {
            score += 40;
        }
        if !win.is_minimized {
            score += 10;
        }
        if win.client_width >= 640 && win.client_height >= 360 {
            score += 5;
        }
        let area = (win.client_width as u64) * (win.client_height as u64);
        let replace = match &best {
            None => true,
            Some((bs, ba, _)) => (score, area) > (*bs, *ba),
        };
        if replace {
            best = Some((score, area, win.clone()));
        }
    }
    best.map(|(_, _, w)| w)
}

pub fn is_frame_mostly_black(frame: &FrameBgra) -> bool {
    if frame.is_empty() {
        return true;
    }
    // Sample every 16th pixel for speed while staying accurate on black frames.
    let step = 16 * 4;
    let mut sum = 0u64;
    let mut count = 0u64;
    let mut i = 0usize;
    while i + 2 < frame.data.len() {
        sum += frame.data[i] as u64 + frame.data[i + 1] as u64 + frame.data[i + 2] as u64;
        count += 3;
        i += step;
    }
    if count == 0 {
        return true;
    }
    (sum as f64 / count as f64) < 2.0
}

fn make_bmi(width: u32, height: u32) -> BITMAPINFO {
    let mut bmi = BITMAPINFO::default();
    bmi.bmiHeader = BITMAPINFOHEADER {
        biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
        biWidth: width as i32,
        biHeight: -(height as i32), // top-down DIB
        biPlanes: 1,
        biBitCount: 32,
        biCompression: BI_RGB.0,
        ..Default::default()
    };
    bmi
}

fn print_window_bgra(hwnd: HWND, width: u32, height: u32, flags: u32) -> (Option<FrameBgra>, u32) {
    unsafe {
        let wnd_dc = GetDC(hwnd);
        if wnd_dc.is_invalid() {
            return (None, GetLastError().0);
        }
        let mem_dc = CreateCompatibleDC(wnd_dc);
        if mem_dc.is_invalid() {
            let err = GetLastError().0;
            ReleaseDC(hwnd, wnd_dc);
            return (None, err);
        }
        let hbmp = CreateCompatibleBitmap(wnd_dc, width as i32, height as i32);
        if hbmp.is_invalid() {
            let err = GetLastError().0;
            let _ = DeleteDC(mem_dc);
            ReleaseDC(hwnd, wnd_dc);
            return (None, err);
        }
        let old = SelectObject(mem_dc, hbmp);
        let ok = PrintWindow(hwnd, mem_dc, PRINT_WINDOW_FLAGS(flags)).as_bool();
        let err = if ok { 0 } else { GetLastError().0 };

        let result = if ok {
            let mut bmi = make_bmi(width, height);
            let mut data = vec![0u8; (width as usize) * (height as usize) * 4];
            let lines = GetDIBits(
                mem_dc,
                hbmp,
                0,
                height,
                Some(data.as_mut_ptr() as *mut c_void),
                &mut bmi,
                DIB_RGB_COLORS,
            );
            if lines == height as i32 {
                (Some(FrameBgra { width, height, data }), 0)
            } else {
                (None, GetLastError().0)
            }
        } else {
            (None, err)
        };

        SelectObject(mem_dc, old);
        let _ = DeleteObject(hbmp);
        let _ = DeleteDC(mem_dc);
        ReleaseDC(hwnd, wnd_dc);
        result
    }
}

pub fn capture_window_bgra_with_error(raw_hwnd: isize) -> (Option<FrameBgra>, u32) {
    let hwnd = hwnd_from(raw_hwnd);
    unsafe {
        if !IsWindow(hwnd).as_bool() || IsIconic(hwnd).as_bool() {
            return (None, 0);
        }
        let mut client = RECT::default();
        if GetClientRect(hwnd, &mut client).is_err() {
            return (None, GetLastError().0);
        }
        let cw = (client.right - client.left).max(0) as u32;
        let ch = (client.bottom - client.top).max(0) as u32;
        if cw == 0 || ch == 0 {
            return (None, 0);
        }

        let (frame, err) = print_window_bgra(hwnd, cw, ch, PW_CLIENTONLY.0 | PW_RENDERFULLCONTENT);
        if let Some(ref f) = frame {
            if !is_frame_mostly_black(f) {
                return (frame, 0);
            }
        }

        // Fallback: full-window PrintWindow crop to client rect.
        let mut win_rect = RECT::default();
        let mut origin = POINT { x: 0, y: 0 };
        if GetWindowRect(hwnd, &mut win_rect).is_err() || !ClientToScreen(hwnd, &mut origin).as_bool()
        {
            return (frame, err);
        }
        let ww = (win_rect.right - win_rect.left).max(0) as u32;
        let wh = (win_rect.bottom - win_rect.top).max(0) as u32;
        if ww == 0 || wh == 0 {
            return (frame, err);
        }

        let (full_opt, full_err) = print_window_bgra(hwnd, ww, wh, PW_RENDERFULLCONTENT);
        let Some(full) = full_opt else {
            return (frame, if full_err != 0 { full_err } else { err });
        };

        let off_x = (origin.x - win_rect.left).max(0) as u32;
        let off_y = (origin.y - win_rect.top).max(0) as u32;
        let crop_w = cw.min(full.width.saturating_sub(off_x));
        let crop_h = ch.min(full.height.saturating_sub(off_y));
        if crop_w == 0 || crop_h == 0 {
            return (frame, err);
        }

        let mut cropped = vec![0u8; (crop_w as usize) * (crop_h as usize) * 4];
        let src_stride = (full.width as usize) * 4;
        let dst_stride = (crop_w as usize) * 4;
        for row in 0..crop_h as usize {
            let src_start = (off_y as usize + row) * src_stride + (off_x as usize) * 4;
            let dst_start = row * dst_stride;
            cropped[dst_start..dst_start + dst_stride]
                .copy_from_slice(&full.data[src_start..src_start + dst_stride]);
        }
        let cropped_frame = FrameBgra {
            width: crop_w,
            height: crop_h,
            data: cropped,
        };
        if frame.is_some() && is_frame_mostly_black(&cropped_frame) {
            return (frame, 0);
        }
        (Some(cropped_frame), 0)
    }
}

pub trait FrameCapturer {
    fn capture(&mut self, hwnd: isize) -> (Option<FrameBgra>, u32);
}

pub struct FastWindowCapturer {
    hwnd: isize,
    width: u32,
    height: u32,
    wnd_dc: HDC,
    mem_dc: HDC,
    hbmp: HBITMAP,
    old_obj: HGDIOBJ,
    bmi: BITMAPINFO,
    buf: Vec<u8>,
}

impl Default for FastWindowCapturer {
    fn default() -> Self {
        Self::new()
    }
}

impl FastWindowCapturer {
    pub fn new() -> Self {
        Self {
            hwnd: 0,
            width: 0,
            height: 0,
            wnd_dc: HDC::default(),
            mem_dc: HDC::default(),
            hbmp: HBITMAP::default(),
            old_obj: HGDIOBJ::default(),
            bmi: BITMAPINFO::default(),
            buf: Vec::new(),
        }
    }

    pub fn close(&mut self) {
        unsafe {
            if !self.mem_dc.is_invalid() && !self.old_obj.is_invalid() {
                SelectObject(self.mem_dc, self.old_obj);
            }
            if !self.hbmp.is_invalid() {
                let _ = DeleteObject(self.hbmp);
            }
            if !self.mem_dc.is_invalid() {
                let _ = DeleteDC(self.mem_dc);
            }
            if self.hwnd != 0 && !self.wnd_dc.is_invalid() {
                ReleaseDC(hwnd_from(self.hwnd), self.wnd_dc);
            }
        }
        self.hwnd = 0;
        self.width = 0;
        self.height = 0;
        self.wnd_dc = HDC::default();
        self.mem_dc = HDC::default();
        self.hbmp = HBITMAP::default();
        self.old_obj = HGDIOBJ::default();
        self.buf.clear();
    }

    fn allocate(&mut self, raw_hwnd: isize, width: u32, height: u32) -> bool {
        self.close();
        let hwnd = hwnd_from(raw_hwnd);
        unsafe {
            let wnd_dc = GetDC(hwnd);
            if wnd_dc.is_invalid() {
                return false;
            }
            let mem_dc = CreateCompatibleDC(wnd_dc);
            if mem_dc.is_invalid() {
                ReleaseDC(hwnd, wnd_dc);
                return false;
            }
            let hbmp = CreateCompatibleBitmap(wnd_dc, width as i32, height as i32);
            if hbmp.is_invalid() {
                let _ = DeleteDC(mem_dc);
                ReleaseDC(hwnd, wnd_dc);
                return false;
            }
            let old_obj = SelectObject(mem_dc, hbmp);
            self.hwnd = raw_hwnd;
            self.width = width;
            self.height = height;
            self.wnd_dc = wnd_dc;
            self.mem_dc = mem_dc;
            self.hbmp = hbmp;
            self.old_obj = old_obj;
            self.bmi = make_bmi(width, height);
            self.buf.resize((width as usize) * (height as usize) * 4, 0);
            true
        }
    }
}

impl FrameCapturer for FastWindowCapturer {
    fn capture(&mut self, raw_hwnd: isize) -> (Option<FrameBgra>, u32) {
        let hwnd = hwnd_from(raw_hwnd);
        unsafe {
            if !IsWindow(hwnd).as_bool() || IsIconic(hwnd).as_bool() {
                return (None, 0);
            }
            let mut client = RECT::default();
            if GetClientRect(hwnd, &mut client).is_err() {
                return (None, GetLastError().0);
            }
            let width = (client.right - client.left).max(0) as u32;
            let height = (client.bottom - client.top).max(0) as u32;
            if width == 0 || height == 0 {
                return (None, 0);
            }

            if self.hwnd != raw_hwnd || self.width != width || self.height != height || self.mem_dc.is_invalid() {
                if !self.allocate(raw_hwnd, width, height) {
                    return capture_window_bgra_with_error(raw_hwnd);
                }
            }

            let ok = PrintWindow(
                hwnd,
                self.mem_dc,
                PRINT_WINDOW_FLAGS(PW_CLIENTONLY.0 | PW_RENDERFULLCONTENT),
            )
            .as_bool();
            if ok {
                let lines = GetDIBits(
                    self.mem_dc,
                    self.hbmp,
                    0,
                    height,
                    Some(self.buf.as_mut_ptr() as *mut c_void),
                    &mut self.bmi,
                    DIB_RGB_COLORS,
                );
                if lines == height as i32 {
                    let frame = FrameBgra {
                        width,
                        height,
                        data: self.buf.clone(),
                    };
                    if !is_frame_mostly_black(&frame) {
                        return (Some(frame), 0);
                    }
                }
            }
        }
        capture_window_bgra_with_error(raw_hwnd)
    }
}

impl Drop for FastWindowCapturer {
    fn drop(&mut self) {
        self.close();
    }
}
