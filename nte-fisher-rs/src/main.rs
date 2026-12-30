#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod auto_seller;
mod capture;
mod engine;
mod gui;
mod hotkey;
mod input;
mod ocr;
mod settings;
mod vision;

#[cfg(test)]
mod tests;

fn main() -> eframe::Result<()> {
    capture::enable_dpi_awareness();
    let options = eframe::NativeOptions {
        viewport: eframe::egui::ViewportBuilder::default()
            .with_inner_size([560.0, 560.0])
            .with_min_inner_size([500.0, 460.0]),
        ..Default::default()
    };
    eframe::run_native(
        "NTE Auto-Fisher",
        options,
        Box::new(|cc| Ok(Box::new(gui::AutoFisherApp::new(cc)))),
    )
}
