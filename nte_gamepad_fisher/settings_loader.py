"""Read-only loader for Yuiki FQOL's existing settings.json."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path

DEFAULT_YUIKI_SETTINGS_PATH = (
    Path.home() / "AppData" / "Roaming" / "Yuiki FQOL" / "settings.json"
)
DEFAULT_FISHER_CONFIG_PATH = Path(__file__).resolve().parent.parent / "fisher_config.json"


@dataclass(frozen=True)
class Region:
    x: int
    y: int
    w: int
    h: int

    @property
    def is_configured(self) -> bool:
        return self.w > 0 and self.h > 0


@dataclass(frozen=True)
class ColorCalibration:
    r: int
    g: int
    b: int
    tolerance: int
    calibrated: bool


@dataclass(frozen=True)
class YuikiSettings:
    source_path: Path
    minigame: Region
    bite: Region
    catch: Region
    safe_click_spot: Region
    yellow_color: ColorCalibration
    green_color: ColorCalibration
    blue_color: ColorCalibration
    catch_template_path: str
    tracking_margin: int
    settle_zone: int
    update_rate: int
    stuck_timeout: int
    stuck_count_before_buy: int
    restock_bait_every_n_fish: int
    bite_sensitivity: int
    catch_sensitivity: int
    saturation_floor_pct: int
    action_transition_delay_ms: int


@dataclass
class FisherConfig:
    wake_window: bool = True
    catch_threshold_pct: int = 55
    dismiss_fallback_seconds: float = 3.5
    always_on_top: bool = False
    max_fps: int = 30
    auto_detect_regions: bool = True
    cursor_assist_click: bool = True
    auto_sell_enabled: bool = False
    sell_every_n_fish: int = 50
    sell_for_city_stamina: bool = True
    double_stamina_week: bool = False
    store_open_key: str = "Q"
    use_quick_sell: bool = True
    peek_stamina_on_start: bool = True


def default_yuiki_settings() -> YuikiSettings:
    """Return built-in NTE color calibrations and tuning defaults."""
    return YuikiSettings(
        source_path=DEFAULT_YUIKI_SETTINGS_PATH,
        minigame=Region(0, 0, 0, 0),
        bite=Region(0, 0, 0, 0),
        catch=Region(0, 0, 0, 0),
        safe_click_spot=Region(0, 0, 0, 0),
        yellow_color=ColorCalibration(254, 247, 162, 9, True),
        green_color=ColorCalibration(46, 211, 178, 11, True),
        blue_color=ColorCalibration(32, 123, 251, 10, True),
        catch_template_path="",
        tracking_margin=60,
        settle_zone=40,
        update_rate=120,
        stuck_timeout=60,
        stuck_count_before_buy=2,
        restock_bait_every_n_fish=20,
        bite_sensitivity=100,
        catch_sensitivity=70,
        saturation_floor_pct=20,
        action_transition_delay_ms=2000,
    )


def load_yuiki_settings_or_defaults(path: Path | str | None = None) -> tuple[YuikiSettings, bool]:
    """Load Yuiki FQOL settings.json if present, otherwise return built-in defaults."""
    settings_path = Path(path) if path is not None else DEFAULT_YUIKI_SETTINGS_PATH
    if not settings_path.is_file():
        return default_yuiki_settings(), False
    try:
        return load_yuiki_settings(settings_path), True
    except Exception:
        return default_yuiki_settings(), False


def load_fisher_config(path: Path | str | None = None) -> FisherConfig:
    """Load local background auto-fisher preferences, falling back to defaults."""
    cfg_path = Path(path) if path is not None else DEFAULT_FISHER_CONFIG_PATH
    if not cfg_path.is_file():
        return FisherConfig()
    try:
        with cfg_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return FisherConfig()

    if not isinstance(data, dict):
        return FisherConfig()
    raw_key = str(data.get("store_open_key", "Q")).strip().upper()
    store_open_key = raw_key if raw_key in ("Q", "R") else "Q"
    return FisherConfig(
        wake_window=bool(data.get("wake_window", True)),
        catch_threshold_pct=max(10, min(99, int(data.get("catch_threshold_pct", 55)))),
        dismiss_fallback_seconds=max(0.5, float(data.get("dismiss_fallback_seconds", 3.5))),
        always_on_top=bool(data.get("always_on_top", False)),
        max_fps=max(10, min(120, int(data.get("max_fps", 30)))),
        auto_detect_regions=bool(data.get("auto_detect_regions", True)),
        cursor_assist_click=bool(data.get("cursor_assist_click", True)),
        auto_sell_enabled=bool(data.get("auto_sell_enabled", False)),
        sell_every_n_fish=max(1, min(200, int(data.get("sell_every_n_fish", 50)))),
        sell_for_city_stamina=bool(data.get("sell_for_city_stamina", True)),
        double_stamina_week=bool(data.get("double_stamina_week", False)),
        store_open_key=store_open_key,
        use_quick_sell=bool(data.get("use_quick_sell", True)),
        peek_stamina_on_start=bool(data.get("peek_stamina_on_start", True)),
    )


def save_fisher_config(config: FisherConfig, path: Path | str | None = None) -> None:
    """Save local background auto-fisher preferences without touching Yuiki settings."""
    cfg_path = Path(path) if path is not None else DEFAULT_FISHER_CONFIG_PATH
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    with cfg_path.open("w", encoding="utf-8") as f:
        json.dump(asdict(config), f, indent=2)


def _parse_region(raw: object) -> Region:
    if not isinstance(raw, dict):
        return Region(0, 0, 0, 0)
    return Region(
        x=int(raw.get("X", 0)),
        y=int(raw.get("Y", 0)),
        w=int(raw.get("W", 0)),
        h=int(raw.get("H", 0)),
    )


def _parse_color(raw: object) -> ColorCalibration:
    if not isinstance(raw, dict):
        return ColorCalibration(0, 0, 0, 0, False)
    return ColorCalibration(
        r=int(raw.get("R", 0)),
        g=int(raw.get("G", 0)),
        b=int(raw.get("B", 0)),
        tolerance=int(raw.get("Tolerance", 0)),
        calibrated=bool(raw.get("Calibrated", False)),
    )


def load_yuiki_settings(path: Path | str | None = None) -> YuikiSettings:
    """Load Yuiki FQOL settings.json without modifying it."""
    settings_path = Path(path) if path is not None else DEFAULT_YUIKI_SETTINGS_PATH
    with settings_path.open("r", encoding="utf-8-sig") as f:
        data = json.load(f)

    return YuikiSettings(
        source_path=settings_path,
        minigame=_parse_region(data.get("Minigame")),
        bite=_parse_region(data.get("Bite")),
        catch=_parse_region(data.get("Catch")),
        safe_click_spot=_parse_region(data.get("SafeClickSpot")),
        yellow_color=_parse_color(data.get("YellowColor")),
        green_color=_parse_color(data.get("GreenColor")),
        blue_color=_parse_color(data.get("BlueColor")),
        catch_template_path=str(data.get("CatchTemplatePath", "")),
        tracking_margin=int(data.get("TrackingMargin", 60)),
        settle_zone=int(data.get("SettleZone", 40)),
        update_rate=int(data.get("UpdateRate", 120)),
        stuck_timeout=int(data.get("StuckTimeout", 60)),
        stuck_count_before_buy=int(data.get("StuckCountBeforeBuy", 2)),
        restock_bait_every_n_fish=int(data.get("RestockBaitEveryNFish", 20)),
        bite_sensitivity=int(data.get("BiteSensitivity", 100)),
        catch_sensitivity=int(data.get("CatchSensitivity", 70)),
        saturation_floor_pct=int(data.get("SaturationFloorPct", 20)),
        action_transition_delay_ms=int(data.get("ActionTransitionDelayMs", 2000)),
    )


def region_to_window_local(
    region: Region,
    win_left: int,
    win_top: int,
    win_w: int,
    win_h: int,
) -> tuple[int, int, int, int] | None:
    """Convert a physical screen-coordinate Region to client-area-local (x1, y1, x2, y2).

    Returns None if the region is unconfigured, the window has non-positive size,
    or the clamped region has no overlap with the window client area.
    """
    if not region.is_configured or win_w <= 0 or win_h <= 0:
        return None

    x1 = region.x - win_left
    y1 = region.y - win_top
    x2 = x1 + region.w
    y2 = y1 + region.h

    cx1 = max(0, min(win_w, x1))
    cy1 = max(0, min(win_h, y1))
    cx2 = max(0, min(win_w, x2))
    cy2 = max(0, min(win_h, y2))

    if cx2 <= cx1 or cy2 <= cy1:
        return None
    return (cx1, cy1, cx2, cy2)
