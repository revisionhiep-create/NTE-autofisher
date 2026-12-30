use crate::capture::FrameBgra;
use crate::vision::CropBox;
use windows::core::HSTRING;
use windows::Globalization::Language;
use windows::Graphics::Imaging::{BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap};
use windows::Media::Ocr::OcrEngine;
use windows::Storage::Streams::DataWriter;
use windows::Win32::System::Com::{CoInitializeEx, COINIT_MULTITHREADED};

#[derive(Debug, Clone)]
pub struct OcrLine {
    pub text: String,
    pub center_x: f32,
    pub center_y: f32,
}

fn downscale_bgra(frame: &FrameBgra, max_width: u32) -> (u32, u32, Vec<u8>, f32) {
    if max_width == 0 || frame.width <= max_width {
        return (frame.width, frame.height, frame.data.clone(), 1.0);
    }
    let scale = max_width as f32 / frame.width as f32;
    let dw = max_width.max(1);
    let dh = ((frame.height as f32 * scale).round() as u32).max(1);
    let mut out = vec![0u8; (dw as usize) * (dh as usize) * 4];
    let sx = frame.width as f32 / dw as f32;
    let sy = frame.height as f32 / dh as f32;
    let sw = frame.width as usize;

    for y in 0..dh as usize {
        let sy0 = ((y as f32 * sy) as usize).min(frame.height as usize - 1);
        for x in 0..dw as usize {
            let sx0 = ((x as f32 * sx) as usize).min(sw - 1);
            let si = (sy0 * sw + sx0) * 4;
            let di = (y * dw as usize + x) * 4;
            out[di] = frame.data[si];
            out[di + 1] = frame.data[si + 1];
            out[di + 2] = frame.data[si + 2];
            out[di + 3] = 255;
        }
    }
    (dw, dh, out, 1.0 / scale)
}

/// Run built-in Windows 10/11 OCR (`Windows.Media.Ocr`) directly in-memory (~30 ms, ~0 MB models).
pub fn run_native_ocr(frame: &FrameBgra, max_width: u32) -> Result<Vec<OcrLine>, String> {
    if frame.is_empty() {
        return Ok(Vec::new());
    }

    // Ensure COM is initialized on this worker thread (ignore RPC_E_CHANGED_MODE if STA).
    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
    }

    let (w, h, bytes, inv_scale) = downscale_bgra(frame, max_width);
    let writer = DataWriter::new().map_err(|e| format!("DataWriter::new: {e}"))?;
    writer
        .WriteBytes(&bytes)
        .map_err(|e| format!("WriteBytes: {e}"))?;
    let buffer = writer
        .DetachBuffer()
        .map_err(|e| format!("DetachBuffer: {e}"))?;

    // BitmapAlphaMode::Ignore is critical because GDI PrintWindow leaves alpha at 0.
    let bitmap = SoftwareBitmap::CreateCopyFromBuffer(
        &buffer,
        BitmapPixelFormat::Bgra8,
        w as i32,
        h as i32,
    )
    .and_then(|bmp| SoftwareBitmap::ConvertWithAlpha(&bmp, BitmapPixelFormat::Bgra8, BitmapAlphaMode::Ignore))
    .map_err(|e| format!("SoftwareBitmap: {e}"))?;

    let engine = OcrEngine::TryCreateFromUserProfileLanguages()
        .or_else(|_| {
            let lang = Language::CreateLanguage(&HSTRING::from("en-US"))?;
            OcrEngine::TryCreateFromLanguage(&lang)
        })
        .map_err(|e| format!("OcrEngine: {e}"))?;

    let result = engine
        .RecognizeAsync(&bitmap)
        .map_err(|e| format!("RecognizeAsync: {e}"))?
        .get()
        .map_err(|e| format!("RecognizeAsync.get: {e}"))?;

    let mut out = Vec::new();
    let lines = result.Lines().map_err(|e| format!("Lines: {e}"))?;
    for line in lines {
        let text = line
            .Text()
            .map_err(|e| format!("Line.Text: {e}"))?
            .to_string_lossy();
        let trimmed = text.trim();
        if trimmed.is_empty() {
            continue;
        }
        let words = line.Words().map_err(|e| format!("Line.Words: {e}"))?;
        let mut min_x = f32::MAX;
        let mut min_y = f32::MAX;
        let mut max_x = f32::MIN;
        let mut max_y = f32::MIN;
        for word in words {
            if let Ok(rect) = word.BoundingRect() {
                min_x = min_x.min(rect.X);
                min_y = min_y.min(rect.Y);
                max_x = max_x.max(rect.X + rect.Width);
                max_y = max_y.max(rect.Y + rect.Height);
            }
        }
        if min_x <= max_x && min_y <= max_y {
            out.push(OcrLine {
                text: trimmed.to_string(),
                center_x: ((min_x + max_x) * 0.5) * inv_scale,
                center_y: ((min_y + max_y) * 0.5) * inv_scale,
            });
        }
    }

    out.sort_by(|a, b| {
        let ya = (a.center_y / 12.0).round() as i32;
        let yb = (b.center_y / 12.0).round() as i32;
        ya.cmp(&yb).then_with(|| a.center_x.total_cmp(&b.center_x))
    });
    Ok(out)
}

/// Crop a small UI region, upscale it cleanly for sharper Windows OCR, and map coordinates back.
pub fn run_native_ocr_crop(
    frame: &FrameBgra,
    crop: CropBox,
    upscale: u32,
) -> Result<Vec<OcrLine>, String> {
    if frame.is_empty() {
        return Ok(Vec::new());
    }
    let x1 = crop.x1.min(frame.width);
    let y1 = crop.y1.min(frame.height);
    let x2 = crop.x2.min(frame.width);
    let y2 = crop.y2.min(frame.height);
    if x2 <= x1 || y2 <= y1 {
        return Ok(Vec::new());
    }
    let cw = x2 - x1;
    let ch = y2 - y1;
    let mult = upscale.max(1);
    let dw = cw * mult;
    let dh = ch * mult;
    let mut data = vec![0u8; (dw as usize) * (dh as usize) * 4];
    let stride = (frame.width as usize) * 4;

    for dy in 0..dh as usize {
        let sy = y1 as usize + dy / mult as usize;
        let srow = sy * stride;
        let drow = dy * (dw as usize) * 4;
        for dx in 0..dw as usize {
            let sx = x1 as usize + dx / mult as usize;
            let si = srow + sx * 4;
            let di = drow + dx * 4;
            data[di] = frame.data[si];
            data[di + 1] = frame.data[si + 1];
            data[di + 2] = frame.data[si + 2];
            data[di + 3] = 255;
        }
    }

    let cropped = FrameBgra {
        width: dw,
        height: dh,
        data,
    };
    let mut lines = run_native_ocr(&cropped, 0)?;
    let inv = 1.0 / mult as f32;
    for ln in &mut lines {
        ln.center_x = x1 as f32 + ln.center_x * inv;
        ln.center_y = y1 as f32 + ln.center_y * inv;
    }
    Ok(lines)
}

pub fn normalize_ocr_text(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut last_space = true;
    for ch in text.chars() {
        if ch.is_ascii_alphanumeric() || ('\u{4e00}'..='\u{9fff}').contains(&ch) {
            out.push(ch.to_ascii_lowercase());
            last_space = false;
        } else if !last_space {
            out.push(' ');
            last_space = true;
        }
    }
    out.trim().to_string()
}

pub fn is_catch_dismiss_text(text: &str) -> bool {
    const PHRASES: &[&str] = &[
        "empty area",
        "area to close",
        "area to dismiss",
        "to dismiss",
        "press empty",
        "click empty",
        "click an empty",
        "tap empty",
        "点击空白",
        "空白处关闭",
    ];
    let norm = normalize_ocr_text(text);
    PHRASES.iter().any(|p| norm.contains(p))
}
