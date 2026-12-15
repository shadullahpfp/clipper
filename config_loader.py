"""
config_loader.py - Centralized configuration & environment loader.

Loads settings in precedence order:
1. Process environment variables
2. Local `.env` file (if present)
3. Local `config.json` (gitignored)
4. Public safe defaults (derived from `Path.home()` and repo root)
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.json"
DEFAULT_ENV_PATH = BASE_DIR / ".env"


@dataclass
class AppConfig:
    channel_name: str
    youtube_channel_handle: str
    youtube_channel_url: str
    niche_name: str
    brand_logo_enabled: bool
    brand_logo_path: Optional[Path]
    watermark_text: str
    watermark_enabled: bool
    watermark_position: str
    watermark_style: Dict[str, Any]
    output_dir: Path
    rejected_dir: Path
    backups_dir: Path
    chrome_profile_dir: Path
    cookies_file: Path
    timezone_name: str
    tz: tzinfo
    in_slots: List[Tuple[int, int]]
    en_slots: Dict[str, Any]
    indian_creators: List[str]
    niche_search_queries: List[str]
    trend_seeds: List[str]
    gate_min_hours: float
    gate_viral_hold_hours: float
    gate_viral_multiplier: float
    gate_min_baseline_views: int
    gate_min_viral_views: int
    min_virality_score: float
    backup_clips_count: int
    extra_brand_aliases: List[str] = field(default_factory=list)


DEFAULT_RAW_CONFIG: Dict[str, Any] = {
    "channel_name": "MyShortsChannel",
    "youtube_channel_handle": "@YourChannelHandle",
    "youtube_channel_url": "",
    "niche_name": "GTA 6",
    "brand_logo_enabled": False,
    "brand_logo_path": "./assets/your_logo.png",
    "watermark_text": "",
    "watermark_enabled": False,
    "watermark_position": "center-seam",
    "watermark_style": {
        "position": "center-seam",
        "y": 642,
        "font_size": 30,
        "bg_color": "#19191ee6",
        "border_color": "#00e6ff",
        "text_color": "#ffffff",
        "accent_color": "#ffd700",
    },
    "output_dir": "~/Downloads/clips_output",
    "chrome_profile_dir": "./chrome_profile",
    "cookies_file": "./youtube_cookies.txt",
    "timezone": "Asia/Kolkata",
    "in_slots": ["13:30", "17:30"],
    "en_slots": {
        "window_start_hour": 1,
        "window_end_hour": 2,
        "default_time": "01:30",
        "min_minute": 15,
        "max_minute": 55,
        "step_minutes": 5,
    },
    "indian_creators": [
        "techno gamerz",
        "mythpat",
        "triggered insaan",
        "gamer fleet",
        "carryislive",
        "carryminati",
        "beastboyshub",
        "hindustani gamer",
        "chapati",
        "live insaan",
        "shreeman legend",
        "shreeman",
        "payal gaming",
        "total gaming",
        "ajju bhai",
        "ujjwal",
        "scout",
        "mortal",
        "loggy",
        "bixu",
        "jonathan",
    ],
    "niche_search_queries": [
        "ytsearch20:GTA 6 gameplay live",
        "ytsearch15:GTA 6 full gameplay",
    ],
    "trend_seeds": [
        "gta 6",
        "gta 6 ",
        "gta 6 gameplay ",
        "gta 6 trailer ",
        "gta 6 leak ",
        "gta 6 funny ",
        "gta 6 police ",
        "gta 6 rp ",
    ],
    "gate_min_hours": 24,
    "gate_viral_hold_hours": 48,
    "gate_viral_multiplier": 2.0,
    "gate_min_baseline_views": 500,
    "gate_min_viral_views": 1000,
    "min_virality_score": 90.0,
    "backup_clips_count": 2,
}


def parse_env_file(env_path: Path = DEFAULT_ENV_PATH) -> Dict[str, str]:
    """Reads KEY=VALUE pairs from a .env file without modifying process globals."""
    parsed: Dict[str, str] = {}
    if not env_path.is_file():
        return parsed
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
                val = val[1:-1]
            if key:
                parsed[key] = val
    except Exception:
        pass
    return parsed


def _resolve_path(raw: str, base_dir: Path = BASE_DIR) -> Path:
    p = Path(str(raw).strip()).expanduser()
    if p.is_absolute():
        return p.resolve()
    return (base_dir / p).resolve()


def _parse_bool(val: Any, default: bool = True) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    s = str(val).strip().lower()
    if s in {"1", "true", "yes", "on"}:
        return True
    if s in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_hm_slots(raw_slots: Any) -> List[Tuple[int, int]]:
    out: List[Tuple[int, int]] = []
    if isinstance(raw_slots, list):
        for item in raw_slots:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                out.append((int(item[0]), int(item[1])))
            elif isinstance(item, str) and ":" in item:
                parts = item.strip().split(":", 1)
                try:
                    out.append((int(parts[0]), int(parts[1])))
                except ValueError:
                    pass
    return out or [(13, 30), (17, 30)]


def _resolve_timezone(tz_name: str) -> tzinfo:
    name = (tz_name or "Asia/Kolkata").strip()
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        return timezone(timedelta(hours=5, minutes=30), name="IST")


def _derive_shorts_url(explicit_url: str, handle: str) -> str:
    u = (explicit_url or "").strip()
    if u:
        return u
    h = (handle or "").strip()
    if h and h != "@YourChannelHandle":
        clean_h = h if h.startswith("@") else f"@{h}"
        return f"https://www.youtube.com/{clean_h}/shorts"
    return ""


def load_config(
    config_path: Optional[Path] = None,
    env_path: Optional[Path] = None,
    environ: Optional[Dict[str, str]] = None,
) -> AppConfig:
    """Loads validated application configuration cleanly from config.json + .env + env."""
    cfg_file = config_path or DEFAULT_CONFIG_PATH
    env_file = env_path or DEFAULT_ENV_PATH
    env_map = {**parse_env_file(env_file), **(os.environ if environ is None else environ)}

    file_data: Dict[str, Any] = {}
    if cfg_file.is_file():
        try:
            loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                file_data = loaded
        except Exception:
            file_data = {}

    merged: Dict[str, Any] = {**DEFAULT_RAW_CONFIG, **file_data}
    wm_style = dict(DEFAULT_RAW_CONFIG["watermark_style"])
    if isinstance(file_data.get("watermark_style"), dict):
        wm_style.update(file_data["watermark_style"])

    def env_str(keys: List[str], default: str) -> str:
        for k in keys:
            if k in env_map and str(env_map[k]).strip() != "":
                return str(env_map[k]).strip()
        return default

    channel_name = env_str(["CHANNEL_NAME"], str(merged["channel_name"]))
    handle = env_str(["YOUTUBE_CHANNEL_HANDLE"], str(merged["youtube_channel_handle"]))
    raw_url = env_str(["CHANNEL_SHORTS_URL", "YOUTUBE_CHANNEL_URL"], str(merged.get("youtube_channel_url", "")))
    youtube_channel_url = _derive_shorts_url(raw_url, handle)
    niche_name = env_str(["NICHE_NAME"], str(merged.get("niche_name") or "GTA 6"))

    base_for_paths = cfg_file.resolve().parent if config_path else BASE_DIR

    wm_text = env_str(["WATERMARK_TEXT"], str(merged.get("watermark_text") or ""))
    # Support both brand_logo_enabled and watermark_enabled cleanly
    if "BRAND_LOGO_ENABLED" in env_map:
        logo_enabled_raw = env_map["BRAND_LOGO_ENABLED"]
    elif "WATERMARK_ENABLED" in env_map:
        logo_enabled_raw = env_map["WATERMARK_ENABLED"]
    elif "brand_logo_enabled" in file_data:
        logo_enabled_raw = file_data["brand_logo_enabled"]
    elif "watermark_enabled" in file_data:
        logo_enabled_raw = file_data["watermark_enabled"]
    else:
        logo_enabled_raw = merged.get("brand_logo_enabled", False)
    brand_logo_enabled = _parse_bool(logo_enabled_raw, False)

    raw_logo_path = env_str(
        ["BRAND_LOGO_PATH", "SPONSORSHIP_LOGO_PATH"],
        str(merged.get("sponsorship_logo_path") or merged.get("brand_logo_path") or ""),
    )
    brand_logo_path = _resolve_path(raw_logo_path, base_for_paths) if raw_logo_path else None

    wm_pos = env_str(["WATERMARK_POSITION"], str(wm_style.get("position") or merged.get("watermark_position") or "center-seam"))
    wm_style["position"] = wm_pos

    out_raw = env_str(["OUTPUT_DIR"], str(merged["output_dir"]))
    output_dir = _resolve_path(out_raw, base_for_paths)
    rejected_dir = output_dir.parent / f"{output_dir.name}_rejected"
    backups_dir = output_dir / "backups"

    chrome_raw = env_str(["CHROME_PROFILE_DIR", "YT_CHROME_PROFILE"], str(merged["chrome_profile_dir"]))
    chrome_profile_dir = _resolve_path(chrome_raw, base_for_paths)

    cookies_raw = env_str(["COOKIES_FILE", "YT_COOKIES_FILE"], str(merged["cookies_file"]))
    cookies_file = _resolve_path(cookies_raw, base_for_paths)

    tz_name = env_str(["TIMEZONE"], str(merged.get("timezone") or "Asia/Kolkata"))
    tz_obj = _resolve_timezone(tz_name)

    in_slots = _parse_hm_slots(merged.get("in_slots"))
    en_slots = dict(DEFAULT_RAW_CONFIG["en_slots"])
    raw_en = merged.get("en_slots")
    if isinstance(raw_en, dict):
        en_slots.update(raw_en)
    elif isinstance(raw_en, list) and raw_en:
        parsed_en = _parse_hm_slots(raw_en)
        if parsed_en:
            hr, mn = parsed_en[0]
            en_slots["window_start_hour"] = hr
            en_slots["window_end_hour"] = (hr + 1) % 24
            en_slots["default_time"] = f"{hr:02d}:{mn:02d}"

    gate_min_hours = float(env_map.get("GATE_MIN_HOURS") or merged.get("gate_min_hours") or 24)
    gate_hold_hours = float(env_map.get("GATE_VIRAL_HOLD_HOURS") or merged.get("gate_viral_hold_hours") or 48)
    gate_mult = float(env_map.get("GATE_VIRAL_MULTIPLIER") or env_map.get("VIRAL_MULTIPLIER") or merged.get("gate_viral_multiplier") or 2.0)
    gate_min_base = int(env_map.get("GATE_MIN_BASELINE_VIEWS") or env_map.get("MIN_BASELINE_VIEWS") or merged.get("gate_min_baseline_views") or 500)
    gate_min_viral = int(env_map.get("GATE_MIN_VIRAL_VIEWS") or merged.get("gate_min_viral_views") or 1000)
    min_score = float(env_map.get("MIN_VIRALITY_SCORE") or merged.get("min_virality_score") or 90.0)
    backup_count = int(merged.get("backup_clips_count", 2))

    indian_creators = [str(x).strip().lower() for x in (merged.get("indian_creators") or []) if str(x).strip()]
    if "niche_search_queries" in file_data and isinstance(file_data.get("niche_search_queries"), list):
        niche_queries = [str(x).strip() for x in file_data["niche_search_queries"] if str(x).strip()]
    elif niche_name.lower() != "gta 6":
        niche_queries = [f"ytsearch20:{niche_name} live", f"ytsearch15:{niche_name} highlights"]
    else:
        niche_queries = [str(x).strip() for x in (merged.get("niche_search_queries") or []) if str(x).strip()]

    raw_seeds = file_data.get("trend_seeds") or file_data.get("niche_seeds")
    if isinstance(raw_seeds, list) and raw_seeds:
        trend_seeds = [str(x) for x in raw_seeds if str(x)]
    elif niche_name.lower() != "gta 6":
        niche_seeds = [niche_name.lower(), f"{niche_name.lower()} "]
        trend_seeds = niche_seeds
    else:
        trend_seeds = [str(x) for x in (merged.get("trend_seeds") or []) if str(x)]

    aliases = [a.lower() for a in [channel_name, handle.lstrip("@")] if a]

    return AppConfig(
        channel_name=channel_name,
        youtube_channel_handle=handle,
        youtube_channel_url=youtube_channel_url,
        niche_name=niche_name,
        brand_logo_enabled=brand_logo_enabled,
        brand_logo_path=brand_logo_path,
        watermark_text=wm_text,
        watermark_enabled=brand_logo_enabled,
        watermark_position=wm_pos,
        watermark_style=wm_style,
        output_dir=output_dir,
        rejected_dir=rejected_dir,
        backups_dir=backups_dir,
        chrome_profile_dir=chrome_profile_dir,
        cookies_file=cookies_file,
        timezone_name=tz_name,
        tz=tz_obj,
        in_slots=in_slots,
        en_slots=en_slots,
        indian_creators=indian_creators,
        niche_search_queries=niche_queries,
        trend_seeds=trend_seeds,
        gate_min_hours=gate_min_hours,
        gate_viral_hold_hours=gate_hold_hours,
        gate_viral_multiplier=gate_mult,
        gate_min_baseline_views=gate_min_base,
        gate_min_viral_views=gate_min_viral,
        min_virality_score=min_score,
        backup_clips_count=backup_count,
        extra_brand_aliases=aliases,
    )


_CACHED_CONFIG: Optional[AppConfig] = None


def get_config(reload: bool = False) -> AppConfig:
    global _CACHED_CONFIG
    if _CACHED_CONFIG is None or reload:
        _CACHED_CONFIG = load_config()
    return _CACHED_CONFIG
