#!/usr/bin/env python3
"""
yt_uploader.py — Automated YouTube Shorts Uploader & Scheduler for Viral Clips.

Safety Rules & Guardrails:
1. HARD DURATION SAFETY CHECK: Strictly rejects and skips any clip longer than 25.0 seconds
   using ffprobe to ensure no oversized clips can ever be uploaded.
2. BAN #Viral & GENERIC TITLES: Completely removes #Viral and requires unique scene
   metadata from clips_metadata.json or companion JSON.
3. CHANNEL VERIFICATION: Verifies the active YouTube Studio channel matches config.json's
   configured `channel_name` before initiating Create -> Upload.
4. HARD SINGLE-CLIP LOCK: Requires --only-file / --clip-path (--max-uploads defaults to 1),
   excludes backups/, and validates 23.5h cooldown + 20m future buffer.
5. DEDUPLICATION: Skips all clips recorded in uploaded_log.json.
"""

import os
import sys
import re
import json
import time
import argparse
import subprocess
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

from config_loader import get_config

_APP_CFG = get_config()

# Terminal Color Codes
CYAN = "\033[96m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
BOLD = "\033[1m"
RESET = "\033[0m"

# Timezone & Scheduling Constants
IST = _APP_CFG.tz
MIN_SCHEDULE_BUFFER_MINUTES = 30  # Earliest schedule slot must be >= now + 30 mins
MAX_CLIP_DURATION_SECONDS = 25.0  # Hard duration safety limit: 15-20s target, strict max 25s
EXPECTED_CHANNEL_NAME = _APP_CFG.channel_name

DEFAULT_CLIP_DIR = _APP_CFG.output_dir
DEFAULT_CHROME_DIR = _APP_CFG.chrome_profile_dir
DEFAULT_LOG_PATH = Path("uploaded_log.json")
DEFAULT_METADATA_PATH = Path("clips_metadata.json")



def _neutralize_studio_backdrops(page):
    try:
        page.evaluate("""() => {
            if (!document.getElementById('clipper-fix-backdrop')) {
                const s = document.createElement('style');
                s.id = 'clipper-fix-backdrop';
                s.textContent = 'tp-yt-iron-overlay-backdrop { pointer-events: none !important; }';
                (document.head || document.documentElement).appendChild(s);
            }
            document.querySelectorAll('tp-yt-iron-overlay-backdrop').forEach(el => {
                el.style.setProperty('pointer-events', 'none', 'important');
            });
            const dismissTexts = ['got it', 'dismiss', 'not now', 'skip', 'close'];
            document.querySelectorAll('ytcp-feature-discovery, ytcp-announcement-dialog, tp-yt-paper-dialog').forEach(dlg => {
                if (dlg.closest('ytcp-uploads-dialog') || dlg.querySelector('ytcp-uploads-dialog')) return;
                dlg.querySelectorAll('button, ytcp-button, tp-yt-paper-button').forEach(btn => {
                    const txt = (btn.innerText || btn.getAttribute('aria-label') || '').trim().toLowerCase();
                    if (dismissTexts.includes(txt) && btn.offsetParent !== null) {
                        btn.click();
                    }
                });
            });
        }""")
    except Exception:
        pass


def log_info(msg: str) -> None:
    print(f"{CYAN}[INFO]{RESET} {msg}")


def log_success(msg: str) -> None:
    print(f"{GREEN}{BOLD}[SUCCESS]{RESET} {msg}")


def log_warning(msg: str) -> None:
    print(f"{YELLOW}[WARNING]{RESET} {msg}")


def log_error(msg: str) -> None:
    print(f"{RED}{BOLD}[ERROR]{RESET} {msg}")


# ==============================================================================
# 1. HARD FFPROBE DURATION SAFETY CHECK (MAX 25.0 SECONDS)
# ==============================================================================

def get_ffprobe_binary() -> str:
    """Finds available ffprobe binary."""
    for candidate in ["/usr/local/bin/ffprobe", "/opt/homebrew/bin/ffprobe", "ffprobe"]:
        if candidate.startswith("/") and Path(candidate).exists():
            return candidate
    return "ffprobe"


def get_clip_duration_seconds(clip_path: Path) -> Optional[float]:
    """
    Runs ffprobe to strictly measure video duration in seconds.
    Returns float duration or None if probe fails.
    """
    ffprobe_bin = get_ffprobe_binary()
    try:
        res = subprocess.check_output(
            [
                ffprobe_bin,
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(clip_path.resolve())
            ],
            stderr=subprocess.DEVNULL,
            timeout=10
        ).decode().strip()
        return float(res)
    except Exception as e:
        log_warning(f"Could not probe duration for {clip_path.name}: {e}")
        return None


# ==============================================================================
# 2. TITLE FORMATTER & METADATA VALIDATOR (NO #Viral, NO GENERIC FALLBACKS)
# ==============================================================================

ALLOWED_TAG_SETS = [
    ["#Shorts", "#GTA6", "#SteveTheGamer55"],
    ["#Shorts", "#GTA6", "#ohnePixel"],
    ["#Shorts", "#GTA6", "#IShowSpeed"],
    ["#Shorts", "#GTA6", "#KaiCenat"],
    ["#Shorts", "#GTA6", "#MrBeast"],
    ["#Shorts", "#GTA6", "#Gaming"]
]


def _infer_creator_tag(streamer: str, raw_title: str = "") -> str:
    """Derives creator hashtag cleanly from streamer metadata without matching gameplay words like 'speed'."""
    s_u = (streamer or "").upper()
    t_u = (raw_title or "").upper()
    if re.search(r"\bsteve\w*gamer\w*|\bstevethegamer55\b", s_u) or "#STEVETHEGAMER55" in t_u:
        return "#SteveTheGamer55"
    if re.search(r"\bohne(?:pixel)?\b", s_u) or "#OHNEPIXEL" in t_u:
        return "#ohnePixel"
    if re.search(r"\bmr\s*beast\b|\bmrbeast\b", s_u) or "#MRBEAST" in t_u:
        return "#MrBeast"
    if re.search(r"\bishowspeed\b|\blive\s*speedy\b", s_u) or "#ISHOWSPEED" in t_u:
        return "#IShowSpeed"
    if re.search(r"\bkai\s*cenat\b|\bkaicenat\b", s_u) or "#KAICENAT" in t_u:
        return "#KaiCenat"
    if re.search(r"\btechno\s*gamerz\b", s_u) or "#TECHNOGAMERZ" in t_u:
        return "#TechnoGamerz"
    if re.search(r"\blive\s*insaan\b", s_u) or "#LIVEINSAAN" in t_u:
        return "#LiveInsaan"
    if streamer:
        tokens = re.findall(r"[A-Za-z0-9]+", streamer)
        if tokens:
            joined = "".join(t[:1].upper() + t[1:] if len(t) > 1 else t.upper() for t in tokens)
            if 2 <= len(joined) <= 17:
                return f"#{joined}"
    return "#Gaming"


def format_clean_short_title(
    headline: str,
    hashtags: Optional[List[str]] = None,
    preferred_tag: str = "#Gaming"
) -> str:
    """
    Formats YouTube title strictly under 55 characters with max 3 hashtags:
    Strictly BANS #Viral/#fyp/#trending. Preserves natural headline casing & creator tags.
    """
    banned_tags = {"#viral", "#fyp", "#trending"}
    raw_tags = hashtags or ["#Shorts", "#GTA6", preferred_tag]
    filtered_tags = [t for t in raw_tags if t.lower() not in banned_tags]

    # Normalize hashtags preserving exact creator tag casing
    normalized: List[str] = []
    for t in filtered_tags:
        cleaned = "#" + t.lstrip("#")
        if cleaned.lower() in banned_tags:
            continue
        if cleaned.lower() == "#ohnepixel":
            cleaned = "#ohnePixel"
        elif cleaned.lower() == "#stevethegamer55":
            cleaned = "#SteveTheGamer55"
        if cleaned not in normalized:
            normalized.append(cleaned)

    # Ensure required base tags
    for base in ["#Shorts", "#GTA6"]:
        if base not in normalized and len(normalized) < 3:
            normalized.insert(0, base)

    # Ensure 3rd tag is valid
    if len(normalized) < 3:
        for opt in [preferred_tag, "#Gaming", "#SteveTheGamer55", "#ohnePixel", "#TechnoGamerz", "#MrBeast", "#IShowSpeed", "#KaiCenat"]:
            if opt not in normalized and len(normalized) < 3:
                normalized.append(opt)

    tags = normalized[:3]
    tag_str = " ".join(tags)

    # Target length strictly < 55 characters (maximum 54 chars)
    max_headline_len = 54 - len(tag_str) - 1  # account for space

    clean_h = re.sub(r"\s+", " ", headline).strip().rstrip(" ,-")
    if len(clean_h) > max_headline_len:
        limit = max(5, max_headline_len - 1)
        truncated = clean_h[:limit].rstrip()
        if " " in truncated:
            clean_h = truncated.rsplit(" ", 1)[0].rstrip(" ,!-")
        else:
            clean_h = truncated.rstrip(" ,!-")
        if clean_h and clean_h[-1] not in "!?":
            clean_h += "!"

    if not clean_h:
        clean_h = "GTA 6 Insane Moment!"
    title = f"{clean_h} {tag_str}".strip()

    if len(title) > 54:
        avail = max(5, 54 - len(tag_str) - 2)
        title = f"{clean_h[:avail].rstrip()}! {tag_str}"[:54]

    return title


def get_title_for_clip(clip_path: Path) -> Optional[str]:
    """
    Pulls the unique scene hook title generated by clipper_engine.py.
    STRICT SAFETY RULE: Never uses generic repetitive templates like 'SPEED'S CRAZIEST GTA 6 CLIP!'.
    If no unique scene metadata/hook exists for this clip, returns None so clip is safely skipped.
    """
    # 1. Companion JSON next to clip
    for candidate in [clip_path.with_suffix(".json"), clip_path.parent / f"{clip_path.stem}_meta.json"]:
        if candidate.exists():
            try:
                with open(candidate, "r", encoding="utf-8") as f:
                    data = json.load(f)
                raw_title = data.get("yt_title") or data.get("title")
                if raw_title and raw_title.strip():
                    if len(raw_title.strip()) <= 54 and "#viral" not in raw_title.lower() and len([t for t in raw_title.split() if t.startswith("#")]) <= 3:
                        return raw_title.strip()
                    headline_part = raw_title.split("#")[0].strip()
                    tags = [f"#{t.lstrip('#')}" for t in (data.get("hashtags") or data.get("yt_hashtags") or []) if t.lower() != "#viral"]
                    streamer = data.get("streamer", "")
                    pref = _infer_creator_tag(streamer, raw_title)
                    return format_clean_short_title(headline_part, tags, preferred_tag=pref)
            except Exception:
                pass

    # 2. Central metadata
    if DEFAULT_METADATA_PATH.exists():
        try:
            with open(DEFAULT_METADATA_PATH, "r", encoding="utf-8") as f:
                meta = json.load(f)
            clip_meta = meta.get(clip_path.name)
            if clip_meta and "title" in clip_meta and clip_meta["title"].strip():
                raw_title = clip_meta["title"].strip()
                if len(raw_title) <= 54 and "#viral" not in raw_title.lower() and len([t for t in raw_title.split() if t.startswith("#")]) <= 3:
                    return raw_title
                headline_part = raw_title.split("#")[0].strip()
                tags = [f"#{t.lstrip('#')}" for t in (clip_meta.get("hashtags") or clip_meta.get("yt_hashtags") or []) if t.lower() != "#viral"]
                streamer = clip_meta.get("streamer", "")
                pref = _infer_creator_tag(streamer, raw_title)
                return format_clean_short_title(headline_part, tags, preferred_tag=pref)
        except Exception:
            pass

    # No unique scene title found — return None to skip generic repetition
    return None


# ==============================================================================
# 3. SCHEDULING LOGIC (7:30 PM IST & 1:30 AM IST — >= 6 HOURS APART)
# ==============================================================================

def get_candidate_slots(base_date: datetime) -> List[datetime]:
    """Returns the two daily schedule slots in IST: 1:30 AM (01:30) and 7:30 PM (19:30)."""
    return [
        base_date.replace(hour=1, minute=30, second=0, microsecond=0),
        base_date.replace(hour=19, minute=30, second=0, microsecond=0),
    ]


def calculate_next_schedule_slot(
    last_scheduled_time_ist: Optional[datetime] = None,
    current_time_ist: Optional[datetime] = None
) -> datetime:
    """
    Calculates the next valid schedule slot in IST:
    - Strictly alternates between 7:30 PM IST (19:30) and 1:30 AM IST (01:30 next day).
    - Guarantees each slot is at least 6 hours apart (6h or 18h).
    - Ignores legacy skipped entries and resets schedule to today's upcoming slot.
    """
    now = current_time_ist or datetime.now(IST)

    # If a real future slot is already booked:
    if last_scheduled_time_ist is not None and last_scheduled_time_ist > (now + timedelta(minutes=MIN_SCHEDULE_BUFFER_MINUTES)):
        if last_scheduled_time_ist.hour == 1:
            # 1:30 AM -> Next slot is 7:30 PM same day (+18h)
            return last_scheduled_time_ist.replace(hour=19, minute=30, second=0, microsecond=0)
        else:
            # 7:30 PM -> Next slot is 1:30 AM next calendar day (+6h)
            next_day = last_scheduled_time_ist + timedelta(days=1)
            return next_day.replace(hour=1, minute=30, second=0, microsecond=0)

    # Fresh schedule: search for earliest upcoming slot >= now + 30 minutes
    curr_date = now.date()
    candidates: List[datetime] = []
    for d in range(5):
        day_date = datetime(curr_date.year, curr_date.month, curr_date.day, tzinfo=IST) + timedelta(days=d)
        for s in get_candidate_slots(day_date):
            if s >= now + timedelta(minutes=MIN_SCHEDULE_BUFFER_MINUTES):
                candidates.append(s)

    candidates.sort()
    return candidates[0]


def format_youtube_schedule_date_time(dt_ist: datetime) -> Tuple[str, str]:
    """
    Formats datetime for YouTube Studio inputs:
    - Date string: 'Dec 2, 2026' (no leading zero on day on POSIX)
    - Time string: '1:00 AM' or '7:30 PM'
    """
    date_str = dt_ist.strftime("%b %-d, %Y") if sys.platform != "win32" else dt_ist.strftime("%b %#d, %Y")
    time_str = dt_ist.strftime("%-I:%M %p") if sys.platform != "win32" else dt_ist.strftime("%#I:%M %p")
    return date_str, time_str


def parse_explicit_schedule_slots(slots_arg: Optional[str]) -> List[datetime]:
    """
    Parses comma-separated IST schedule timestamps such as:
    '2026-12-02 01:00,2026-12-02 09:30,2026-12-02 19:30'
    and resolves any immediate past/near-past Dec 2 01:00 slot per rule:
    if now > 2026-12-02 00:50 IST when uploading starts, bump to now + 20 minutes.
    """
    if not slots_arg or not slots_arg.strip():
        return []
    parsed: List[datetime] = []
    for raw in slots_arg.split(","):
        s = raw.strip().replace(" IST", "").strip()
        if not s:
            continue
        dt: Optional[datetime] = None
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt = datetime.strptime(s, fmt).replace(tzinfo=IST)
                break
            except ValueError:
                continue
        if dt is None:
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=IST)
        parsed.append(dt.astimezone(IST))
    return parsed


def resolve_effective_schedule_slot(slot_ist: datetime, current_time_ist: Optional[datetime] = None) -> datetime:
    """Normalizes slot timezone to IST without silently advancing into immediate publish."""
    return slot_ist.astimezone(IST) if slot_ist.tzinfo else slot_ist.replace(tzinfo=IST)


def validate_upload_schedule_safety(
    target_schedule_dt: datetime,
    last_published_at: Optional[datetime],
    now_ist: Optional[datetime] = None,
) -> Tuple[bool, str]:
    """
    Secondary upload-time safety guard inside yt_uploader.py:
    - Verifies target_schedule_dt >= now_ist + 20 minutes.
    - Verifies target_schedule_dt >= last_published_at + 23.5 hours.
    Never allows silent immediate or back-to-back publishing.
    """
    now = (now_ist or datetime.now(IST)).astimezone(IST)
    target = target_schedule_dt.astimezone(IST) if target_schedule_dt.tzinfo else target_schedule_dt.replace(tzinfo=IST)

    if target < now + timedelta(minutes=20):
        return (
            False,
            f"Target schedule {target.strftime('%Y-%m-%d %H:%M IST')} is less than 20 minutes from now "
            f"({now.strftime('%Y-%m-%d %H:%M IST')}). Refusing immediate/near-now publish.",
        )

    if last_published_at is not None:
        last_ist = last_published_at.astimezone(IST) if last_published_at.tzinfo else last_published_at.replace(tzinfo=IST)
        min_allowed = last_ist + timedelta(hours=23, minutes=30)
        if target < min_allowed:
            return (
                False,
                f"Target schedule {target.strftime('%Y-%m-%d %H:%M IST')} violates 23.5h safety gap from "
                f"last published Short ({last_ist.strftime('%Y-%m-%d %H:%M IST')}; earliest allowed "
                f"{min_allowed.strftime('%Y-%m-%d %H:%M IST')}).",
            )

    return True, "OK"


# ==============================================================================
# 4. DEDUPLICATION LOG MANAGEMENT (uploaded_log.json)
# ==============================================================================

def load_upload_log(log_path: Path = DEFAULT_LOG_PATH) -> Dict[str, Any]:
    """Loads uploaded_log.json or returns an empty structure."""
    if log_path.exists():
        try:
            with open(log_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            log_warning(f"Could not parse {log_path}: {e}")
    return {"uploaded_clips": {}, "last_scheduled_iso": None}


def save_upload_log(log_data: Dict[str, Any], log_path: Path = DEFAULT_LOG_PATH) -> None:
    """Safely saves upload state to uploaded_log.json."""
    try:
        with open(log_path, "w", encoding="utf-8") as f:
            json.dump(log_data, f, indent=2)
    except Exception as e:
        log_error(f"Failed to write to {log_path}: {e}")


def is_clip_uploaded_or_skipped(clip_path: Path, log_data: Dict[str, Any]) -> bool:
    """Checks whether a clip has already been uploaded or marked as skipped."""
    uploaded = log_data.get("uploaded_clips", {})
    return (clip_path.name in uploaded) or (str(clip_path.resolve()) in uploaded)


def record_upload_success(
    clip_path: Path,
    title: str,
    scheduled_slot_ist: datetime,
    log_data: Dict[str, Any],
    log_path: Path = DEFAULT_LOG_PATH
) -> None:
    """Records an uploaded video into uploaded_log.json."""
    slot_iso = scheduled_slot_ist.isoformat()
    now_iso = datetime.now(IST).isoformat()
    record = {
        "filename": clip_path.name,
        "filepath": str(clip_path.resolve()),
        "filesize_bytes": clip_path.stat().st_size if clip_path.exists() else 0,
        "title": title,
        "scheduled_time_ist": scheduled_slot_ist.strftime("%Y-%m-%d %I:%M %p IST"),
        "scheduled_iso": slot_iso,
        "uploaded_at": now_iso,
        "status": "scheduled"
    }
    if "uploaded_clips" not in log_data:
        log_data["uploaded_clips"] = {}
    log_data["uploaded_clips"][clip_path.name] = record
    log_data["last_scheduled_iso"] = slot_iso
    save_upload_log(log_data, log_path)
    log_success(f"Logged {clip_path.name} in {log_path} (Scheduled for {record['scheduled_time_ist']})")


# ==============================================================================
# 5. CHROME & CHANNEL VERIFICATION
# ==============================================================================

def is_cdp_available(cdp_url: str = "http://localhost:9222") -> bool:
    """Checks if Chrome DevTools Protocol is responding on localhost:9222."""
    try:
        req = urllib.request.Request(f"{cdp_url.rstrip('/')}/json/version", headers={"User-Agent": "Playwright"})
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def get_default_chrome_profile(user_data_dir: Path) -> str:
    """Detects the Chrome profile to use, preferring Profile 11."""
    if (user_data_dir / "Profile 11").exists():
        return "Profile 11"
    candidates = []
    for item in user_data_dir.iterdir():
        if item.is_dir() and (item.name == "Default" or item.name.startswith("Profile ")):
            candidates.append((item.stat().st_mtime, item.name))
    if candidates:
        candidates.sort(reverse=True)
        return candidates[0][1]
    return "Default"


def is_chrome_running() -> bool:
    """Checks if Google Chrome process is currently running on macOS."""
    try:
        out = subprocess.check_output(["pgrep", "-f", "Google Chrome"], stderr=subprocess.DEVNULL)
        return bool(out.strip())
    except Exception:
        return False


def launch_chrome_with_cdp(user_data_dir: Path, profile_name: str, port: int = 9222) -> bool:
    """Launches Google Chrome with remote debugging port enabled."""
    chrome_binary = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if not Path(chrome_binary).exists():
        log_error(f"Google Chrome binary not found at: {chrome_binary}")
        return False

    cmd = [
        chrome_binary,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data_dir}",
        f"--profile-directory={profile_name}",
        "--no-first-run",
        "--no-default-browser-check"
    ]
    log_info(f"Starting Google Chrome with remote debugging on port {port} (Profile: {profile_name})...")
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(15):
            time.sleep(1)
            if is_cdp_available(f"http://localhost:{port}"):
                log_success(f"Chrome remote debugging is ready on port {port}!")
                return True
        log_warning("Chrome started but remote debugging port did not respond in time.")
    except Exception as e:
        log_error(f"Failed to launch Chrome with remote debugging: {e}")
    return False


def verify_active_channel_name(page: Any, expected_channel: str = EXPECTED_CHANNEL_NAME, max_wait_seconds: int = 60) -> bool:
    """
    Verifies that the active channel inside YouTube Studio matches `expected_channel`.
    Polls up to max_wait_seconds and dismisses browser interstitials if encountered.
    """
    log_info(f"Verifying active YouTube Studio channel name matches: '{expected_channel}' ...")
    start_time = time.time()

    while time.time() - start_time < max_wait_seconds:
        # Handle YouTube Studio browser warning interstitial ("SKIP TO YOUTUBE STUDIO") if ever shown
        try:
            skip_btn = page.locator("a:has-text('SKIP TO YOUTUBE STUDIO'), button:has-text('SKIP TO YOUTUBE STUDIO'), #skip-to-studio").first
            if skip_btn.is_visible(timeout=400):
                skip_btn.click()
                page.wait_for_timeout(2000)
        except Exception:
            pass

        detected_channel: Optional[str] = None

        # Method 1: Evaluate JS config
        try:
            js_channel = page.evaluate("""() => {
                if (window.yt && window.yt.config_) {
                    if (window.yt.config_.CHANNEL_TITLE) return window.yt.config_.CHANNEL_TITLE;
                    if (window.yt.config_.CHANNEL_NAME) return window.yt.config_.CHANNEL_NAME;
                }
                const e1 = document.querySelector('#entity-name');
                if (e1 && e1.innerText && e1.innerText.trim()) return e1.innerText.trim();
                const e2 = document.querySelector('#channel-title');
                if (e2 && e2.innerText && e2.innerText.trim()) return e2.innerText.trim();
                const e3 = document.querySelector('ytcp-navigation-drawer #entity-name');
                if (e3 && e3.innerText && e3.innerText.trim()) return e3.innerText.trim();
                const e4 = document.querySelector('#channel-handle');
                if (e4 && e4.innerText && e4.innerText.trim()) return e4.innerText.trim();
                return null;
            }""")
            if js_channel:
                detected_channel = str(js_channel).strip()
        except Exception:
            pass

        # Method 2: DOM locators
        if not detected_channel:
            selectors = [
                "#entity-name",
                "#channel-title",
                "ytcp-navigation-drawer #entity-name",
                "ytcp-navigation-drawer #channel-title",
                "#channel-handle",
                "ytcp-header #channel-title",
                "#account-picker-button"
            ]
            for sel in selectors:
                try:
                    loc = page.locator(sel).first
                    if loc.is_visible(timeout=500):
                        txt = loc.inner_text().strip()
                        if txt:
                            detected_channel = txt
                            break
                except Exception:
                    continue

        if detected_channel:
            log_info(f"Detected active YouTube Studio channel: '{detected_channel}'")
            det_low = detected_channel.lower()
            aliases = [expected_channel.lower(), *[a for a in get_config().extra_brand_aliases if a]]
            if any(alias in det_low for alias in aliases if alias):
                log_success(f"Channel verified: '{detected_channel}' matches expected '{expected_channel}'!")
                return True
            else:
                log_warning(f"Active channel is currently '{detected_channel}', expected '{expected_channel}'.")
                rem = int(max_wait_seconds - (time.time() - start_time))
                log_info(f"If needed, click your avatar at top-right -> 'Switch account' -> select {expected_channel}... (waiting {rem}s)")
                time.sleep(3)
                continue

        # Method 3: Fallback check against page title or HTML
        try:
            page_content = page.content()
            content_low = page_content.lower()
            aliases = [expected_channel.lower(), *[a for a in get_config().extra_brand_aliases if a]]
            if any(alias in content_low for alias in aliases if alias):
                log_success(f"Channel '{expected_channel}' confirmed present in Studio dashboard session!")
                return True
        except Exception:
            pass

        time.sleep(2)

    log_error(f"CHANNEL VERIFICATION FAILED: Active channel did not match '{expected_channel}' within {max_wait_seconds}s.")
    return False


# ==============================================================================
# 6. PLAYWRIGHT YOUTUBE STUDIO AUTOMATION ENGINE
# ==============================================================================

def upload_short_to_studio(
    page: Any,
    clip_path: Path,
    title: str,
    scheduled_slot_ist: datetime,
    allow_focus_steal: bool = False,
    skip_channel_verify: bool = False,
) -> bool:
    """
    Navigates YouTube Studio, uploads clip, configures metadata, and schedules.
    Returns True on success, False on failure.
    """
    date_str, time_str = format_youtube_schedule_date_time(scheduled_slot_ist)
    log_info(f"Initiating upload for: {BOLD}{clip_path.name}{RESET}")
    log_info(f"• Title: {BOLD}{YELLOW}{title}{RESET} ({len(title)} chars)")
    log_info(f"• Target Schedule: {BOLD}{GREEN}{date_str} at {time_str} IST{RESET}")

    # Step 1: Open / reset cleanly on YouTube Studio
    curr_url = page.url
    if ("studio.youtube.com" not in curr_url) or ("accounts.google.com" in curr_url):
        log_info("Opening https://studio.youtube.com ...")
        try:
            page.goto("https://studio.youtube.com", wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            log_warning(f"page.goto note: {e}. Checking if already at studio.youtube.com...")
            if "studio.youtube.com" not in page.url:
                page.goto("https://studio.youtube.com", wait_until="commit")
        page.wait_for_timeout(3000)
    else:
        log_info("Already on YouTube Studio. Ensuring clean dashboard state...")
        _neutralize_studio_backdrops(page)
        try:
            dialog = page.locator("ytcp-uploads-dialog")
            if dialog.is_visible():
                close_btn = page.locator(
                    "ytcp-uploads-dialog #close-button, ytcp-button#close-button, button:has-text('Close')"
                ).first
                if close_btn.is_visible():
                    close_btn.click()
                    page.wait_for_timeout(2000)
        except Exception:
            pass
        # Clear any lingering backdrops from closed dialogs
        try:
            page.evaluate("() => document.querySelectorAll('tp-yt-iron-overlay-backdrop').forEach(el => el.remove())")
        except Exception:
            pass
        page.wait_for_timeout(1500)

    # Detect Google Account login redirection
    curr_url = page.url
    if ("accounts.google.com" in curr_url) or ("signin" in curr_url) or ("ServiceLogin" in curr_url):
        if allow_focus_steal:
            try:
                subprocess.run(["osascript", "-e", 'tell application "Google Chrome" to activate'], check=False)
                page.bring_to_front()
            except Exception:
                pass

        print(f"\n{BOLD}{YELLOW}========================================================================================{RESET}")
        print(f"{BOLD}{YELLOW} [ACTION REQUIRED] ONE-TIME GOOGLE SIGN-IN REQUIRED FOR YOUTUBE STUDIO{RESET}")
        print(f"{CYAN} Please log into your {BOLD}{EXPECTED_CHANNEL_NAME}{RESET}{CYAN} Google account in the open Chrome window.{RESET}")
        print(f"{CYAN} Waiting up to 300 seconds (5 minutes) for you to complete sign-in...{RESET}")
        print(f"{CYAN} (Once logged in, your session is saved in {DEFAULT_CHROME_DIR.name} for all future runs!){RESET}")
        print(f"{BOLD}{YELLOW}========================================================================================{RESET}\n")

        start_login_wait = time.time()
        logged_in = False
        last_heartbeat = start_login_wait
        while time.time() - start_login_wait < 300:
            u = page.url
            if ("studio.youtube.com" in u) and ("accounts.google.com" not in u) and ("signin" not in u) and ("ServiceLogin" not in u):
                logged_in = True
                break
            if time.time() - last_heartbeat >= 20:
                elapsed = int(time.time() - start_login_wait)
                remaining = max(0, 300 - elapsed)
                log_info(f"Waiting for Google sign-in... ({remaining}s remaining)")
                last_heartbeat = time.time()
            time.sleep(2)

        if not logged_in:
            log_error("Sign-in timeout (300s) expired. Please re-run yt_uploader.py and complete the login.")
            return False

        log_success("Successfully signed into YouTube Studio!")
        page.wait_for_timeout(5000)

    # Step 2: Channel Verification Check
    if not skip_channel_verify:
        if not verify_active_channel_name(page, EXPECTED_CHANNEL_NAME):
            log_error(f"ABORTING UPLOAD: Active channel is not '{EXPECTED_CHANNEL_NAME}'.")
            return False

    # Step 3: Click Create -> Upload videos
    log_info("Clicking Create -> Upload videos...")
    create_button = None
    create_selectors = [
        "ytcp-button#create-icon",
        "button[aria-label='Create']",
        "#create-icon",
        "ytcp-icon-button#create-icon"
    ]
    for sel in create_selectors:
        btn = page.locator(sel).first
        if btn.is_visible():
            create_button = btn
            break

    if not create_button:
        upload_icon = page.locator("#upload-icon, button:has-text('Upload videos')").first
        if upload_icon.is_visible():
            create_button = upload_icon

    # Clear any lingering backdrops before clicking Create
    try:
        page.evaluate("() => document.querySelectorAll('tp-yt-iron-overlay-backdrop').forEach(el => el.remove())")
    except Exception:
        pass

    if create_button:
        try:
            create_button.click(timeout=5000)
        except Exception:
            log_warning("Direct click on Create button intercepted, using JS click...")
            page.evaluate("""() => {
                const btn = document.querySelector('button[aria-label="Create"]') || 
                            document.querySelector('ytcp-button#create-icon') || 
                            document.querySelector('#create-icon button') ||
                            document.querySelector('#create-icon');
                if (btn) btn.click();
            }""")
        page.wait_for_timeout(1000)
        upload_menu_item = page.locator(
            "tp-yt-paper-item:has-text('Upload videos'), yt-formatted-string:has-text('Upload videos'), #text-item-0"
        ).first
        try:
            upload_menu_item.wait_for(state="visible", timeout=6000)
            upload_menu_item.click(timeout=5000)
        except Exception:
            page.evaluate("""() => {
                const item = document.querySelector('tp-yt-paper-item#text-item-0') ||
                             Array.from(document.querySelectorAll('tp-yt-paper-item')).find(el => el.textContent.includes('Upload'));
                if (item) item.click();
            }""")
        page.wait_for_timeout(2000)
    else:
        log_warning("Checking for existing file upload input...")

    # Step 4: Select File
    log_info(f"Selecting video file: {clip_path} ...")
    file_input = page.locator("input[type='file']").first
    file_input.wait_for(state="attached", timeout=20000)
    file_input.set_input_files(str(clip_path.resolve()))
    page.wait_for_timeout(4000)

    # Step 5: Wait for Details dialog & fill Title
    log_info("Waiting for Details form to initialize...")
    _neutralize_studio_backdrops(page)
    title_box = page.locator(
        "ytcp-social-suggestions-textbox #textbox, div#textbox[contenteditable='true'], div[aria-label*='title' i]"
    ).first
    title_box.wait_for(state="visible", timeout=35000)
    title_box.click()
    page.wait_for_timeout(500)

    # Replace title
    page.keyboard.press("Meta+A")
    page.keyboard.press("Backspace")
    page.wait_for_timeout(300)
    title_box.fill(title)
    page.wait_for_timeout(500)
    log_success(f"Title set: '{title}' ({len(title)} chars)")

    # Step 6: Audience Selection — 'No, it's not made for kids'
    log_info("Setting Audience: 'No, it\\'s not made for kids'...")
    not_for_kids_radio = page.locator(
        "tp-yt-paper-radio-button[name='VIDEO_MADE_FOR_KIDS_NOT_MFK'], "
        "tp-yt-paper-radio-button:has-text('No, it\\'s not made for kids'), "
        "tp-yt-paper-radio-button:has-text('No, it’s not made for kids')"
    ).first
    not_for_kids_radio.scroll_into_view_if_needed()
    not_for_kids_radio.click()
    page.wait_for_timeout(500)

    # Step 7: Age Restriction — 'No, don't restrict my video to viewers over 18'
    log_info("Verifying Age Restriction: 'No, don\\'t restrict my video to viewers over 18'...")
    age_not_restricted = page.locator(
        "tp-yt-paper-radio-button[name='VIDEO_AGE_RESTRICTION_NOT_RESTRICTED'], "
        "tp-yt-paper-radio-button:has-text('No, don\\'t restrict')"
    ).first
    if age_not_restricted.is_visible():
        age_not_restricted.scroll_into_view_if_needed()
        if not age_not_restricted.get_attribute("checked"):
            age_not_restricted.click()
            page.wait_for_timeout(300)

    # Step 8: Advance through Video Elements & Checks (verifying Copyright: No issues found) to Visibility
    log_info("Advancing through wizard steps (Video elements -> Checks -> Visibility)...")
    copyright_verified = False
    for step_attempt in range(8):
        # Dismiss any popup / promo tooltips YouTube might display
        try:
            for dismiss_btn in page.locator(
                "ytcp-button:has-text('Got it'), ytcp-button:has-text('Dismiss'), button:has-text('Got it')"
            ).all():
                if dismiss_btn.is_visible():
                    dismiss_btn.click()
                    page.wait_for_timeout(400)
        except Exception:
            pass

        # Inspect Copyright status whenever visible in footer or Checks panel
        try:
            status_text = page.evaluate("""() => {
                const els = document.querySelectorAll('ytcp-uploads-checks, #checks-results, #status-container, .checks-summary-status, ytcp-video-upload-progress');
                return Array.from(els).map(e => e.innerText || '').join(' | ');
            }""") or ""
            low_st = status_text.lower()
            if "no issues found" in low_st:
                if not copyright_verified:
                    log_success("Copyright check verified: No issues found.")
                    copyright_verified = True
            elif ("copyright claim" in low_st or "blocked" in low_st) and "checking" not in low_st:
                log_error(f"Copyright issue detected during checks: {status_text[:200]}")
                return False
        except Exception:
            pass

        # Check if already reached Visibility (#done-button visible)
        done_btn = page.locator("#done-button").first
        if done_btn.is_visible():
            if not copyright_verified:
                # Wait briefly up to 20s if footer still says Checking
                for _ in range(10):
                    try:
                        st = (page.locator("#status-container, ytcp-uploads-dialog").inner_text() or "").lower()
                        if "no issues found" in st:
                            log_success("Copyright check verified: No issues found.")
                            copyright_verified = True
                            break
                        if "checking" not in st:
                            break
                    except Exception:
                        break
                    page.wait_for_timeout(2000)
            log_info("Visibility tab reached (#done-button visible).")
            break

        # Advance linearly with #next-button so Video Elements & Checks aren't skipped silently
        next_button = page.locator("#next-button").first
        if next_button.is_visible():
            next_button.scroll_into_view_if_needed()
            next_button.click()
            page.wait_for_timeout(2000)
        else:
            # Fallback direct step badge click
            try:
                vis_step = page.locator("#step-badge-3, [test-id='visibility'], tp-yt-paper-tab:has-text('Visibility')").first
                if vis_step.is_visible():
                    vis_step.click()
                    page.wait_for_timeout(1500)
                    if page.locator("#done-button").is_visible():
                        break
            except Exception:
                pass
            break

    # Step 9: Visibility Tab — Expand Schedule Panel cleanly
    log_info("Selecting 'Schedule' option...")
    page.wait_for_timeout(1000)

    date_trigger_check = page.locator("#datepicker-trigger").first
    if not date_trigger_check.is_visible():
        schedule_candidates = [
            "#second-container-expand-button",
            "#schedule-radio-button",
            "tp-yt-paper-radio-button[name='SCHEDULE']",
            "#second-container-checkbox",
            "ytcp-form-expansion-panel#schedule-section #second-container-expand-button",
            "#second-container",
            "tp-yt-paper-radio-button:has-text('Schedule')",
        ]
        for sel in schedule_candidates:
            loc = page.locator(sel).first
            try:
                if loc.is_visible():
                    loc.scroll_into_view_if_needed()
                    loc.click()
                    page.wait_for_timeout(1200)
                    if date_trigger_check.is_visible():
                        break
            except Exception:
                continue

    date_trigger = page.locator("#datepicker-trigger, ytcp-datetime-picker #datepicker-trigger").first
    date_trigger.wait_for(state="visible", timeout=15000)

    # Step 10: Configure Schedule Date & Time (commit cleanly with Enter so dropdown closes)
    log_info(f"Configuring schedule date: {date_str} and time: {time_str} IST...")
    _neutralize_studio_backdrops(page)

    date_trigger.scroll_into_view_if_needed()
    date_trigger.click()
    page.wait_for_timeout(800)
    date_input = page.locator("ytcp-date-picker input, tp-yt-iron-dropdown input").first
    date_input.wait_for(state="visible", timeout=10000)
    date_input.click()
    page.keyboard.press("Meta+A")
    date_input.fill(date_str)
    page.wait_for_timeout(300)
    page.keyboard.press("Enter")
    page.wait_for_timeout(1000)

    # Click safe header to dismiss datepicker dropdown if still open
    if page.locator("ytcp-date-picker").is_visible():
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)

    time_input = page.locator(
        "#time-of-day-container input, ytcp-form-input-container#time-of-day-container input, ytcp-datetime-picker input, ytcp-time-of-day-picker input, #time-of-day-picker input"
    ).first
    time_input.wait_for(state="visible", timeout=10000)
    time_input.scroll_into_view_if_needed()
    time_input.click()
    page.wait_for_timeout(400)
    page.keyboard.press("Meta+A")
    time_input.fill(time_str)
    page.wait_for_timeout(300)
    page.keyboard.press("Enter")
    page.wait_for_timeout(600)

    # Blur inputs safely
    try:
        safe_header = page.locator("ytcp-uploads-dialog #dialog-title, ytcp-uploads-dialog h1").first
        if safe_header.is_visible():
            safe_header.click()
            page.wait_for_timeout(800)
    except Exception:
        pass

    # Wait for background file upload/checks to finish so 'Schedule' does not lock in Draft
    log_info("Verifying video upload transfer & copyright check completion before clicking Schedule...")
    for _ in range(30):
        try:
            st = (page.locator("ytcp-uploads-dialog").inner_text() or "").lower()
            if "no issues found" in st:
                if not copyright_verified:
                    log_success("Copyright check verified: No issues found.")
                    copyright_verified = True
                break
            if "uploading" not in st and "checking" not in st:
                break
        except Exception:
            break
        page.wait_for_timeout(2000)

    # Step 11: Click Schedule / Done Button (must explicitly read 'Schedule' and be enabled)
    log_info("Clicking final 'Schedule' button...")
    done_button = page.locator("#done-button, ytcp-button#done-button").first
    done_button.wait_for(state="visible", timeout=15000)

    for _ in range(20):
        aria_dis = done_button.get_attribute("aria-disabled")
        dis = done_button.get_attribute("disabled")
        btn_txt = (done_button.inner_text() or "").strip().lower()
        if (aria_dis != "true") and (dis is None) and ("schedule" in btn_txt or "save" in btn_txt):
            break
        page.wait_for_timeout(500)

    btn_label = (done_button.inner_text() or "").strip()
    if "schedule" not in btn_label.lower():
        log_error(f"Aborting final click: #done-button reads '{btn_label}' instead of 'Schedule'!")
        return False

    done_button.scroll_into_view_if_needed()
    done_button.click(timeout=10000)
    page.wait_for_timeout(4000)

    # Step 12: Wait explicitly for Schedule confirmation dialog ('Video scheduled' / share dialog)
    log_info("Waiting for 'Video scheduled' confirmation dialog...")
    confirm_close = page.locator(
        "ytcp-video-share-dialog #close-button, ytcp-uploads-still-processing-dialog #close-button, "
        "ytcp-video-share-dialog button:has-text('Close'), ytcp-uploads-still-processing-dialog button:has-text('Close')"
    ).first
    try:
        confirm_close.wait_for(state="visible", timeout=35000)
        dlg_text = (page.locator("ytcp-video-share-dialog, ytcp-uploads-still-processing-dialog").first.inner_text() or "").lower()
        log_info(f"Confirmation modal shown: {'video scheduled' in dlg_text or 'processing' in dlg_text}")
        confirm_close.click()
        page.wait_for_timeout(2000)
        log_success(f"Video {clip_path.name} successfully uploaded and scheduled for {date_str} at {time_str} IST!")
        return True
    except Exception as e:
        if not page.locator("ytcp-uploads-dialog").is_visible():
            log_success(f"Upload dialog completed! Video {clip_path.name} successfully scheduled for {date_str} at {time_str} IST!")
            return True
        log_warning(f"Confirmation check note: {e}.")
        return False


# ==============================================================================
# 7. WORKFLOW ORCHESTRATION & DRY RUN
# ==============================================================================

def discover_unuploaded_clips(
    clip_dir: Path,
    log_data: Dict[str, Any],
    explicit_slots: Optional[List[datetime]] = None
) -> List[Tuple[Path, str, datetime]]:
    """
    Scans clip_dir for .mp4 files, applying all 4 safety guardrails:
    1. Rejects any clip recorded as uploaded or skipped_legacy in uploaded_log.json.
    2. Runs ffprobe: strictly rejects any clip longer than 25.0 seconds.
    3. Rejects any clip lacking unique scene hook metadata (bans generic repetitive titles).
    4. Resets starting schedule slot by ignoring skipped_legacy entries.
    """
    if not clip_dir.exists():
        log_error(f"Clip directory does not exist: {clip_dir}")
        return []

    pattern = re.compile(r"viral_short_(\d+)")
    all_files = [f for f in clip_dir.glob("*.mp4") if not f.name.startswith(".")]

    def sort_key(p: Path):
        m = pattern.search(p.name)
        return (0, int(m.group(1))) if m else (1, p.name)

    all_files.sort(key=sort_key)

    # 1. Filter out already uploaded or skipped_legacy clips
    candidate_files: List[Path] = []
    for f in all_files:
        if is_clip_uploaded_or_skipped(f, log_data):
            continue

        # 2. Hard ffprobe duration safety check: max 25.0s
        dur = get_clip_duration_seconds(f)
        if dur is None or dur > MAX_CLIP_DURATION_SECONDS:
            dur_str = f"{dur:.1f}s" if dur is not None else "unreadable"
            log_warning(f"[HARD SAFETY REJECT] Skipping {f.name}: duration is {dur_str} (exceeds {MAX_CLIP_DURATION_SECONDS}s max limit).")
            continue

        # 3. Unique scene hook title check (BAN repetitive generic titles)
        title = get_title_for_clip(f)
        if not title:
            log_warning(f"[SAFETY REJECT] Skipping {f.name}: no unique scene metadata/hook text found in clips_metadata.json or companion JSON.")
            continue

        candidate_files.append(f)

    # 4. Reset schedule slot: find latest scheduled time ONLY among non-legacy scheduled/uploaded clips
    last_slot: Optional[datetime] = None
    uploaded_clips = log_data.get("uploaded_clips", {})
    valid_slots: List[datetime] = []
    for k, v in uploaded_clips.items():
        if isinstance(v, dict) and v.get("status") in ["scheduled", "uploaded"]:
            iso_str = v.get("scheduled_iso")
            if iso_str:
                try:
                    dt = datetime.fromisoformat(iso_str)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=IST)
                    valid_slots.append(dt)
                except Exception:
                    pass

    if valid_slots:
        valid_slots.sort()
        last_slot = valid_slots[-1]

    planned_batch: List[Tuple[Path, str, datetime]] = []
    curr_slot = last_slot

    for idx, clip in enumerate(candidate_files):
        if explicit_slots and idx < len(explicit_slots):
            curr_slot = resolve_effective_schedule_slot(explicit_slots[idx])
        else:
            curr_slot = calculate_next_schedule_slot(curr_slot)
        title = get_title_for_clip(clip)
        if title:
            planned_batch.append((clip, title, curr_slot))

    return planned_batch


def print_upload_plan_table(planned_batch: List[Tuple[Path, str, datetime]]) -> None:
    """Prints a formatted summary table of all scheduled clips."""
    print(f"\n{BOLD}{CYAN}===================================================================================================={RESET}")
    print(f"{BOLD}{CYAN}                            YOUTUBE SHORTS UPLOAD & SCHEDULE PLAN                                   {RESET}")
    print(f"{BOLD}{CYAN}===================================================================================================={RESET}")
    print(f"{'CLIP FILENAME':<20} | {'SCHEDULED TIME (IST)':<27} | {'TITLE (<55 CHARS + MAX 3 HASHTAGS)'}")
    print("-" * 100)

    for clip, title, slot in planned_batch:
        time_str = slot.strftime("%b %d, %Y at %I:%M %p IST")
        print(f"{clip.name:<20} | {time_str:<27} | {title}")

    print("=" * 100 + "\n")


def _get_desktop_chrome_user_agent() -> str:
    """Returns a non-headless macOS Chrome User-Agent matching installed Google Chrome."""
    ver = "131.0.0.0"
    try:
        res = subprocess.run(
            ["defaults", "read", "/Applications/Google Chrome.app/Contents/Info.plist", "CFBundleShortVersionString"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        )
        if res.returncode == 0 and res.stdout.strip():
            ver = res.stdout.strip()
    except Exception:
        pass
    return f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{ver} Safari/537.36"


def _hide_chrome_window_silently(context: Any, page: Any) -> None:
    """Minimizes Chrome window via CDP and hides Google Chrome process on macOS so it never steals focus."""
    try:
        cdp = context.new_cdp_session(page)
        win_info = cdp.send("Browser.getWindowForTarget")
        win_id = win_info.get("windowId")
        if win_id is not None:
            cdp.send("Browser.setWindowBounds", {"windowId": win_id, "bounds": {"windowState": "minimized"}})
    except Exception:
        pass
    try:
        subprocess.run(
            ["osascript", "-e", 'tell application "System Events" to set visible of process "Google Chrome" to false'],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=5,
        )
    except Exception:
        pass


def _launch_persistent_chrome(p: Any, chrome_dir: Path, mode: str) -> Any:
    """
    Launches persistent Google Chrome using the configured profile directory.
    mode in {'bg-silent-new', 'bg-fallback-hidden', 'headless', 'visible'}.
    """
    common_args = [
        "--disable-blink-features=AutomationControlled",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    kwargs: Dict[str, Any] = {
        "user_data_dir": str(chrome_dir.resolve()),
        "channel": "chrome",
        "ignore_default_args": ["--enable-automation"],
        "viewport": {"width": 1440, "height": 900},
    }
    if mode == "bg-silent-new":
        kwargs["headless"] = False
        kwargs["user_agent"] = _get_desktop_chrome_user_agent()
        kwargs["args"] = ["--headless=new", "--window-size=1440,900", *common_args]
    elif mode == "headless":
        kwargs["headless"] = True
        kwargs["user_agent"] = _get_desktop_chrome_user_agent()
        kwargs["args"] = common_args
    elif mode == "bg-fallback-hidden":
        kwargs["headless"] = False
        kwargs["args"] = ["--window-size=1440,900", "--window-position=-2400,-2400", *common_args]
    else:
        kwargs["headless"] = False
        kwargs["args"] = common_args
        kwargs["viewport"] = {"width": 1280, "height": 820}

    return p.chromium.launch_persistent_context(**kwargs)


def resolve_locked_single_clip(
    only_file: Optional[str],
    clip_path_arg: Optional[str],
    clip_dir: Path,
    log_data: Dict[str, Any],
    explicit_slots: Optional[List[datetime]] = None,
) -> Optional[Tuple[Path, str, datetime]]:
    """
    Resolves strictly the ONE approved clip specified by --only-file or --clip-path.
    Never scans ~/Downloads/gta6/ for arbitrary unuploaded .mp4 files and excludes backups/.
    """
    raw = (clip_path_arg or only_file or "").strip()
    if not raw:
        log_error("Missing mandatory --only-file <filename.mp4> (or --clip-path <path>). Directory scanning is disabled to prevent duplicate/backup uploads.")
        return None

    cand = Path(raw).expanduser()
    if not cand.is_absolute() and not cand.exists():
        cand = clip_dir / cand.name
    cand = cand.resolve()

    if "backups" in cand.parts:
        log_error(f"[HARD LOCK] Refusing to upload backup file: {cand}")
        return None

    if not cand.exists() or not cand.is_file() or cand.suffix.lower() != ".mp4":
        log_error(f"Target clip file does not exist or is not an .mp4: {cand}")
        return None

    if is_clip_uploaded_or_skipped(cand, log_data):
        log_error(f"Target clip {cand.name} is already marked uploaded/skipped in uploaded_log.json! Refusing duplicate upload.")
        return None

    dur = get_clip_duration_seconds(cand)
    if dur is None or dur > MAX_CLIP_DURATION_SECONDS:
        dur_str = f"{dur:.1f}s" if dur is not None else "unreadable"
        log_error(f"[HARD SAFETY REJECT] {cand.name} duration is {dur_str} (exceeds {MAX_CLIP_DURATION_SECONDS}s limit).")
        return None

    title = get_title_for_clip(cand)
    if not title:
        log_error(f"[SAFETY REJECT] {cand.name} lacks unique scene metadata/hook text.")
        return None

    if not explicit_slots:
        log_error("Missing explicit --schedule-slots YYYY-MM-DD HH:MM for locked single-clip upload.")
        return None

    slot = resolve_effective_schedule_slot(explicit_slots[0])
    return cand, title, slot


def run_uploader(args: argparse.Namespace) -> None:
    clip_dir = Path(args.clip_dir).expanduser()
    chrome_dir = Path(args.profile_dir).expanduser()
    log_path = Path(args.log_file)
    max_uploads = args.max_uploads if args.max_uploads is not None else 1
    allow_multi = bool(getattr(args, "allow_multi_override", False))

    if max_uploads > 1 and not allow_multi:
        log_error(f"[HARD LOCK] --max-uploads={max_uploads} rejected (max 1 Short per run unless --allow-multi-override is explicitly set).")
        sys.exit(1)

    log_info(f"Target Clips Directory: {clip_dir}")
    log_info(f"Upload State Log: {log_path.resolve()}")

    # Load state
    log_data = load_upload_log(log_path)
    already_logged_count = len(log_data.get("uploaded_clips", {}))
    skipped_legacy_count = sum(1 for v in log_data.get("uploaded_clips", {}).values() if isinstance(v, dict) and v.get("status") == "skipped_legacy")
    log_info(f"Found {already_logged_count} total entries in {log_path.name} ({skipped_legacy_count} skipped legacy)")

    login_only = bool(getattr(args, "login_only", False) or getattr(args, "connect_youtube", False))
    explicit_slots = parse_explicit_schedule_slots(getattr(args, "schedule_slots", None))

    planned_batch: List[Tuple[Path, str, datetime]] = []
    if not login_only:
        locked_item = resolve_locked_single_clip(
            only_file=getattr(args, "only_file", None),
            clip_path_arg=getattr(args, "clip_path", None),
            clip_dir=clip_dir,
            log_data=log_data,
            explicit_slots=explicit_slots,
        )
        if locked_item is None:
            sys.exit(1)
        planned_batch = [locked_item]

        # Secondary upload-time safety guard BEFORE launching Chrome / YouTube Studio
        last_pub: Optional[datetime] = None
        try:
            import performance_gate as pg
            last_pub = pg.get_effective_last_published_at(force_refresh=not args.dry_run)
        except Exception as guard_err:
            log_warning(f"Could not query performance_gate directly ({guard_err}); falling back to uploaded_log.json.")
            for v in (log_data.get("uploaded_clips") or {}).values():
                if isinstance(v, dict) and v.get("status") in {"scheduled", "uploaded"} and v.get("scheduled_iso"):
                    try:
                        dt = datetime.fromisoformat(str(v["scheduled_iso"]))
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=IST)
                        if last_pub is None or dt > last_pub:
                            last_pub = dt
                    except Exception:
                        pass

        guard_ok, guard_msg = validate_upload_schedule_safety(planned_batch[0][2], last_pub)
        if not guard_ok:
            log_error(f"[UPLOAD GUARD BLOCKED] {guard_msg}")
            sys.exit(1)

        log_info(f"Hard-locked single Short ready for scheduling: {planned_batch[0][0].name}")
        print_upload_plan_table(planned_batch)

        if args.dry_run:
            log_success(f"[DRY-RUN] Verified 1 locked Short ({planned_batch[0][0].name}) and 23.5h/20m safety guard. No browser launched.")
            return

    from playwright.sync_api import sync_playwright

    chrome_dir.mkdir(parents=True, exist_ok=True)
    log_info(f"Using dedicated persistent Chrome profile directory: {chrome_dir.resolve()}")

    bg_silent = bool(getattr(args, "bg_silent", False))
    if bg_silent and not login_only:
        initial_mode = "bg-silent-new"
    elif args.headless and not login_only:
        initial_mode = "headless"
    else:
        initial_mode = "visible"

    success_count = 0
    with sync_playwright() as p:
        context = None
        log_info(f"Launching persistent Google Chrome (mode={initial_mode}) ...")
        try:
            context = _launch_persistent_chrome(p, chrome_dir, initial_mode)
        except Exception as e:
            log_error(f"Failed to launch Chrome persistent profile: {e}")
            log_info("If another process is using this profile, please ensure any open test Chrome windows are closed and re-run.")
            sys.exit(1)

        try:
            page = context.pages[0] if context.pages else context.new_page()

            if not bg_silent and not args.headless:
                try:
                    subprocess.run(["osascript", "-e", 'tell application "Google Chrome" to activate'], check=False)
                    page.bring_to_front()
                except Exception:
                    pass

            # Handle --connect-youtube / --login-only setup mode
            if login_only:
                log_info("Opening https://studio.youtube.com for one-time manual sign-in setup...")
                page.goto("https://studio.youtube.com", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(3000)

                try:
                    curr_url = page.url
                except Exception:
                    curr_url = ""

                if ("accounts.google.com" in curr_url) or ("signin" in curr_url) or ("ServiceLogin" in curr_url) or not curr_url:
                    print(f"\n{BOLD}{YELLOW}========================================================================================{RESET}")
                    print(f"{BOLD}{YELLOW} [ACTION REQUIRED] ONE-TIME GOOGLE SIGN-IN FOR YOUTUBE STUDIO{RESET}")
                    print(f"{CYAN} Log into your {BOLD}{EXPECTED_CHANNEL_NAME}{RESET}{CYAN} Google/YouTube account in the open Chrome window.{RESET}")
                    print(f"{CYAN} Waiting up to 300 seconds (or until you finish in Chrome and close/continue)...{RESET}")
                    print(f"{CYAN} (Session cookies remain saved locally in {chrome_dir.resolve()} for future runs.){RESET}")
                    print(f"{BOLD}{YELLOW}========================================================================================{RESET}\n")

                    start_login_wait = time.time()
                    logged_in = False
                    last_heartbeat = start_login_wait
                    while time.time() - start_login_wait < 300:
                        try:
                            if not context.pages:
                                logged_in = True
                                break
                            u = page.url
                        except Exception:
                            logged_in = True
                            break
                        if ("studio.youtube.com" in u) and ("accounts.google.com" not in u) and ("signin" not in u) and ("ServiceLogin" not in u):
                            logged_in = True
                            break
                        if time.time() - last_heartbeat >= 20:
                            elapsed = int(time.time() - start_login_wait)
                            remaining = max(0, 300 - elapsed)
                            log_info(f"Waiting for Google sign-in... ({remaining}s remaining)")
                            last_heartbeat = time.time()
                        time.sleep(2)

                    if not logged_in:
                        log_error("Sign-in timeout expired. Please re-run to complete sign-in.")
                        sys.exit(1)

                try:
                    if context.pages and verify_active_channel_name(page, EXPECTED_CHANNEL_NAME, max_wait_seconds=20):
                        log_success(f"YouTube connection ready! Account verified as '{EXPECTED_CHANNEL_NAME}'.")
                    else:
                        log_success(f"Chrome session saved in: {chrome_dir.resolve()} (switch to '{EXPECTED_CHANNEL_NAME}' if needed).")
                except Exception:
                    log_success(f"Chrome session saved in: {chrome_dir.resolve()}")
                return

            # Open Studio ONCE and verify active channel; fallback cleanly if --headless=new fails verification
            log_info("Opening https://studio.youtube.com in persistent Chrome session...")
            page.goto("https://studio.youtube.com", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)

            channel_ok = verify_active_channel_name(page, EXPECTED_CHANNEL_NAME, max_wait_seconds=25 if bg_silent else 60)
            if not channel_ok and bg_silent:
                log_warning("Channel verification failed in --headless=new. Retrying once in hidden/minimized Chrome...")
                try:
                    context.close()
                except Exception:
                    pass
                time.sleep(1.5)
                context = _launch_persistent_chrome(p, chrome_dir, "bg-fallback-hidden")
                page = context.pages[0] if context.pages else context.new_page()
                _hide_chrome_window_silently(context, page)
                page.goto("https://studio.youtube.com", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(3000)
                _hide_chrome_window_silently(context, page)
                channel_ok = verify_active_channel_name(page, EXPECTED_CHANNEL_NAME, max_wait_seconds=45)

            if not channel_ok:
                log_error(f"ABORTING BATCH: Active channel did not verify as '{EXPECTED_CHANNEL_NAME}'.")
                return

            # Reuse this single Chrome session & page across ALL Shorts in the batch
            for idx, (clip, title, slot) in enumerate(planned_batch):
                effective_slot = resolve_effective_schedule_slot(slot) if explicit_slots else slot
                try:
                    if idx > 0:
                        log_info("Returning to https://studio.youtube.com for next Short in shared Chrome session...")
                        page.goto("https://studio.youtube.com", wait_until="domcontentloaded", timeout=45000)
                        page.wait_for_timeout(2500)
                        if bg_silent:
                            _hide_chrome_window_silently(context, page)

                    success = upload_short_to_studio(
                        page,
                        clip,
                        title,
                        effective_slot,
                        allow_focus_steal=(not bg_silent),
                        skip_channel_verify=True,
                    )
                    if success:
                        record_upload_success(clip, title, effective_slot, log_data, log_path)
                        success_count += 1
                    else:
                        log_error(f"Failed to complete upload for {clip.name}. Halting batch.")
                        break
                except Exception as e:
                    try:
                        page.screenshot(path="upload_error.png")
                        log_warning("Captured screenshot of failure state to: upload_error.png")
                    except Exception:
                        pass
                    log_error(f"Exception during upload of {clip.name}: {e}")
                    break

                time.sleep(2)

            if success_count == 0 or success_count < len(planned_batch):
                log_error(f"Upload incomplete: scheduled {success_count} / {len(planned_batch)} Shorts.")
            else:
                log_success(f"Batch completed: {success_count} / {len(planned_batch)} Shorts successfully scheduled!")
        finally:
            if context:
                try:
                    context.close()
                except Exception:
                    pass

    if success_count == 0 or success_count < len(planned_batch):
        sys.exit(1)


# ==============================================================================
# 8. CLI ENTRYPOINT
# ==============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Automatically upload and schedule YouTube Shorts using Playwright and your configured local Chrome profile."
    )
    parser.add_argument(
        "--clip-dir",
        type=str,
        default=str(DEFAULT_CLIP_DIR),
        help=f"Directory containing .mp4 clips (default: {DEFAULT_CLIP_DIR})"
    )
    parser.add_argument(
        "--profile-dir",
        type=str,
        default=str(DEFAULT_CHROME_DIR),
        help=f"Chrome user data directory (default: {DEFAULT_CHROME_DIR})"
    )
    parser.add_argument(
        "--profile-name",
        type=str,
        default=None,
        help="Optional Chrome profile directory name"
    )
    parser.add_argument(
        "--cdp-url",
        type=str,
        default="http://localhost:9222",
        help="CDP URL to connect to existing running Chrome (default: http://localhost:9222)"
    )
    parser.add_argument(
        "--log-file",
        type=str,
        default=str(DEFAULT_LOG_PATH),
        help=f"Path to JSON log of uploaded clips (default: {DEFAULT_LOG_PATH})"
    )
    parser.add_argument(
        "--max-uploads",
        type=int,
        default=1,
        help="Maximum number of clips to upload in this run (hard default: 1)"
    )
    parser.add_argument(
        "--only-file",
        type=str,
        default=None,
        help="Mandatory filename (e.g. viral_short_120.mp4) of the exact 1 approved Short to upload"
    )
    parser.add_argument(
        "--clip-path",
        type=str,
        default=None,
        help="Alternative explicit path to the exact 1 approved Short to upload"
    )
    parser.add_argument(
        "--allow-multi-override",
        action="store_true",
        help="Explicitly allow --max-uploads > 1"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Scan clips, validate titles, and display the calculated schedule plan without uploading"
    )
    parser.add_argument(
        "--launch-chrome-debug",
        action="store_true",
        help="Automatically launch Google Chrome with --remote-debugging-port=9222 before uploading"
    )
    parser.add_argument(
        "--connect-youtube",
        action="store_true",
        help="Open dedicated local Chrome profile to YouTube Studio for one-time sign-in setup without uploading"
    )
    parser.add_argument(
        "--login-only",
        action="store_true",
        help="Alias for --connect-youtube"
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run browser in legacy headless mode (default: False)"
    )
    parser.add_argument(
        "--bg-silent",
        action="store_true",
        help="Run real Google Chrome in silent --headless=new mode (or minimized fallback) without stealing focus"
    )
    parser.add_argument(
        "--schedule-slots",
        type=str,
        default=None,
        help="Optional comma-separated explicit IST schedule timestamps (e.g. '2026-12-02 01:00,2026-12-02 09:30,2026-12-02 19:30')"
    )

    args = parser.parse_args()
    run_uploader(args)


if __name__ == "__main__":
    main()
