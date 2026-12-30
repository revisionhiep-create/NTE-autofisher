use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Deserialize, Serialize)]
pub struct Region {
    #[serde(rename = "X", default)]
    pub x: i32,
    #[serde(rename = "Y", default)]
    pub y: i32,
    #[serde(rename = "W", default)]
    pub w: i32,
    #[serde(rename = "H", default)]
    pub h: i32,
}

impl Region {
    pub fn is_configured(&self) -> bool {
        self.w > 0 && self.h > 0
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Deserialize, Serialize)]
pub struct ColorCalibration {
    #[serde(rename = "R", default)]
    pub r: i32,
    #[serde(rename = "G", default)]
    pub g: i32,
    #[serde(rename = "B", default)]
    pub b: i32,
    #[serde(rename = "Tolerance", default)]
    pub tolerance: i32,
    #[serde(rename = "Calibrated", default)]
    pub calibrated: bool,
}

#[derive(Debug, Clone)]
pub struct YuikiSettings {
    pub source_path: Option<PathBuf>,
    pub minigame: Region,
    pub bite: Region,
    pub catch: Region,
    pub safe_click_spot: Region,
    pub yellow_color: ColorCalibration,
    pub green_color: ColorCalibration,
    pub blue_color: ColorCalibration,
    pub tracking_margin: i32,
    pub settle_zone: i32,
    pub update_rate: u32,
    pub stuck_timeout: u32,
    pub bite_sensitivity: i32,
    pub saturation_floor_pct: i32,
    pub action_transition_delay_ms: u64,
}

impl Default for YuikiSettings {
    fn default() -> Self {
        Self {
            source_path: None,
            minigame: Region::default(),
            bite: Region::default(),
            catch: Region::default(),
            safe_click_spot: Region::default(),
            yellow_color: ColorCalibration {
                r: 254,
                g: 247,
                b: 162,
                tolerance: 9,
                calibrated: true,
            },
            green_color: ColorCalibration {
                r: 46,
                g: 211,
                b: 178,
                tolerance: 11,
                calibrated: true,
            },
            blue_color: ColorCalibration {
                r: 32,
                g: 123,
                b: 251,
                tolerance: 10,
                calibrated: true,
            },
            tracking_margin: 60,
            settle_zone: 40,
            update_rate: 120,
            stuck_timeout: 60,
            bite_sensitivity: 100,
            saturation_floor_pct: 20,
            action_transition_delay_ms: 2000,
        }
    }
}

#[derive(Debug, Deserialize)]
struct RawYuikiJson {
    #[serde(rename = "Minigame")]
    minigame: Option<Region>,
    #[serde(rename = "Bite")]
    bite: Option<Region>,
    #[serde(rename = "Catch")]
    catch: Option<Region>,
    #[serde(rename = "SafeClickSpot")]
    safe_click_spot: Option<Region>,
    #[serde(rename = "YellowColor")]
    yellow_color: Option<ColorCalibration>,
    #[serde(rename = "GreenColor")]
    green_color: Option<ColorCalibration>,
    #[serde(rename = "BlueColor")]
    blue_color: Option<ColorCalibration>,
    #[serde(rename = "TrackingMargin")]
    tracking_margin: Option<i32>,
    #[serde(rename = "SettleZone")]
    settle_zone: Option<i32>,
    #[serde(rename = "UpdateRate")]
    update_rate: Option<u32>,
    #[serde(rename = "StuckTimeout")]
    stuck_timeout: Option<u32>,
    #[serde(rename = "BiteSensitivity")]
    bite_sensitivity: Option<i32>,
    #[serde(rename = "SaturationFloorPct")]
    saturation_floor_pct: Option<i32>,
    #[serde(rename = "ActionTransitionDelayMs")]
    action_transition_delay_ms: Option<u64>,
}

pub fn default_yuiki_settings_path() -> Option<PathBuf> {
    std::env::var_os("APPDATA").map(|appdata| {
        PathBuf::from(appdata)
            .join("Yuiki FQOL")
            .join("settings.json")
    })
}

/// Read-only load of Yuiki FQOL settings.json, falling back to built-in NTE defaults.
pub fn load_yuiki_settings_or_defaults() -> (YuikiSettings, bool) {
    let Some(path) = default_yuiki_settings_path() else {
        return (YuikiSettings::default(), false);
    };
    load_yuiki_settings_from_path(&path)
}

pub fn load_yuiki_settings_from_path(path: &Path) -> (YuikiSettings, bool) {
    let Ok(bytes) = fs::read(path) else {
        return (YuikiSettings::default(), false);
    };
    let text = String::from_utf8_lossy(&bytes);
    let clean = text.strip_prefix('\u{feff}').unwrap_or(&text);
    let Ok(raw) = serde_json::from_str::<RawYuikiJson>(clean) else {
        return (YuikiSettings::default(), false);
    };

    let d = YuikiSettings::default();
    (
        YuikiSettings {
            source_path: Some(path.to_path_buf()),
            minigame: raw.minigame.unwrap_or(d.minigame),
            bite: raw.bite.unwrap_or(d.bite),
            catch: raw.catch.unwrap_or(d.catch),
            safe_click_spot: raw.safe_click_spot.unwrap_or(d.safe_click_spot),
            yellow_color: raw.yellow_color.unwrap_or(d.yellow_color),
            green_color: raw.green_color.unwrap_or(d.green_color),
            blue_color: raw.blue_color.unwrap_or(d.blue_color),
            tracking_margin: raw.tracking_margin.unwrap_or(d.tracking_margin),
            settle_zone: raw.settle_zone.unwrap_or(d.settle_zone),
            update_rate: raw.update_rate.unwrap_or(d.update_rate).max(10),
            stuck_timeout: raw.stuck_timeout.unwrap_or(d.stuck_timeout).max(10),
            bite_sensitivity: raw.bite_sensitivity.unwrap_or(d.bite_sensitivity).max(10),
            saturation_floor_pct: raw
                .saturation_floor_pct
                .unwrap_or(d.saturation_floor_pct)
                .clamp(0, 100),
            action_transition_delay_ms: raw
                .action_transition_delay_ms
                .unwrap_or(d.action_transition_delay_ms),
        },
        true,
    )
}

pub fn region_to_window_local(
    region: Region,
    win_left: i32,
    win_top: i32,
    win_w: i32,
    win_h: i32,
) -> Option<(u32, u32, u32, u32)> {
    if !region.is_configured() || win_w <= 0 || win_h <= 0 {
        return None;
    }
    let x1 = (region.x - win_left).clamp(0, win_w);
    let y1 = (region.y - win_top).clamp(0, win_h);
    let x2 = (region.x - win_left + region.w).clamp(0, win_w);
    let y2 = (region.y - win_top + region.h).clamp(0, win_h);
    if x2 <= x1 || y2 <= y1 {
        return None;
    }
    Some((x1 as u32, y1 as u32, x2 as u32, y2 as u32))
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct FisherConfig {
    pub auto_detect_regions: bool,
    pub wake_window: bool,
    pub cursor_assist_click: bool,
    pub auto_sell_enabled: bool,
    pub sell_every_n_fish: u32,
    pub sell_for_city_stamina: bool,
    pub store_open_key: String,
    pub use_quick_sell: bool,
    pub peek_stamina_on_start: bool,
    pub catch_threshold_pct: f32,
    pub dismiss_fallback_seconds: f64,
    pub always_on_top: bool,
    pub max_fps: u32,
}

impl Default for FisherConfig {
    fn default() -> Self {
        Self {
            auto_detect_regions: true,
            wake_window: true,
            cursor_assist_click: true,
            auto_sell_enabled: true,
            sell_every_n_fish: 50,
            sell_for_city_stamina: true,
            store_open_key: "Q".to_string(),
            use_quick_sell: true,
            peek_stamina_on_start: true,
            catch_threshold_pct: 55.0,
            dismiss_fallback_seconds: 3.5,
            always_on_top: false,
            max_fps: 30,
        }
    }
}

pub fn default_config_path() -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|dir| dir.join("fisher_rs_config.json")))
        .unwrap_or_else(|| PathBuf::from("fisher_rs_config.json"))
}

pub fn default_log_path() -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|dir| dir.join("fisher_rs.log")))
        .unwrap_or_else(|| PathBuf::from("fisher_rs.log"))
}

pub fn load_fisher_config(path: &Path) -> FisherConfig {
    let Ok(text) = fs::read_to_string(path) else {
        return FisherConfig::default();
    };
    let mut cfg = serde_json::from_str::<FisherConfig>(&text).unwrap_or_default();
    cfg.sanitize();
    cfg
}

pub fn save_fisher_config(cfg: &FisherConfig, path: &Path) {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(json) = serde_json::to_string_pretty(cfg) {
        let _ = fs::write(path, json);
    }
}

impl FisherConfig {
    pub fn sanitize(&mut self) {
        self.sell_every_n_fish = self.sell_every_n_fish.clamp(1, 200);
        self.catch_threshold_pct = self.catch_threshold_pct.clamp(20.0, 95.0);
        self.dismiss_fallback_seconds = self.dismiss_fallback_seconds.clamp(1.0, 15.0);
        self.max_fps = self.max_fps.clamp(10, 120);
        let key = self.store_open_key.trim().to_ascii_uppercase();
        self.store_open_key = if key == "R" { "R".to_string() } else { "Q".to_string() };
    }
}
