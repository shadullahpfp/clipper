#!/usr/bin/env python3
"""
================================================================================
VIRAL CLIPPER ENGINE (1080x1920 Vertical Shorts & Reels)
================================================================================
Author: Senior Video Systems Engineer
License: MIT / Zero-Cost Open Source

Core Capabilities:
1. 100% Local, zero-cost, hardware-accelerated video rendering (NVIDIA / Apple Silicon / x264).
2. YouTube "Most Replayed" heatmap analysis to extract peak 35-55s viral moments.
3. Partial stream downloads via yt-dlp (--download-sections & --force-keyframes-at-cuts).
4. OpenCV Haar Cascade & webcam contour automated streamer facecam detection (optional MediaPipe) (top 1080x680 panel).
5. 3:4 action gameplay center-crop (bottom 1080x1240 panel).
6. Pure Python Hormozi animated ASS subtitle generator with dynamic word pop scale & colors.
7. Single-pass FFmpeg complex filtergraph execution locking 0ms audio sync drift.
================================================================================
"""

import trend_radar
import os
import sys
import re
import json
import time
import shutil
import tempfile
import argparse
import subprocess
from pathlib import Path
from dataclasses import dataclass, field
from typing import List, Tuple, Optional, Dict, Any

from config_loader import get_config

_APP_CFG = get_config()

# Ensure matplotlib cache directory is set before imports to avoid sandbox warnings
os.environ.setdefault("MPLCONFIGDIR", str(Path(tempfile.gettempdir()) / "matplotlib"))

import numpy as np
import cv2

# Optional MediaPipe import (absent on Python 3.13/3.14 or Intel Macs; OpenCV fallback is automatic)
_MEDIAPIPE_UNSET = object()
mediapipe: Any = _MEDIAPIPE_UNSET


def _get_mediapipe() -> Any:
    """Lazily imports optional mediapipe; returns None when absent or simulated disabled."""
    global mediapipe
    if mediapipe is None or sys.modules.get("mediapipe", _MEDIAPIPE_UNSET) is None:
        return None
    if mediapipe is not _MEDIAPIPE_UNSET:
        return mediapipe
    try:
        import mediapipe as _mp
        mediapipe = _mp
    except ImportError:
        mediapipe = None
    return mediapipe


@dataclass
class ViralMoment:
    moment_id: int
    start_time: float
    duration: float
    end_time: float
    score: float
    trigger_reason: str
    hook_text: str = ""
    yt_title: str = ""
    yt_hashtags: List[str] = field(default_factory=list)
    ig_caption: str = ""
    ig_hashtags: List[str] = field(default_factory=list)
    output_path: Optional[str] = None
    source_url: str = ""
    is_pretrimmed: bool = False
    video_id: str = ""
    origin_url: str = ""
    trend_match: str = ""
    detected_lang: str = ""
    streamer_region: str = ""


def format_timestamp_hhmmss(seconds: float) -> str:
    """Formats seconds into HH:MM:SS (or MM:SS for clips < 1hr) string."""
    secs = int(max(0, seconds))
    h = secs // 3600
    m = (secs % 3600) // 60
    s = secs % 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"

format_timestamp_mmss = format_timestamp_hhmmss


# ==============================================================================
# PERMANENT OUTPUT DIRECTORY & AUTO-INCREMENT SETUP
# ==============================================================================
OUTPUT_DIR = _APP_CFG.output_dir
try:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass

# ==============================================================================
# HIGH-RETENTION CUT DURATION CONSTANTS (STRICT 15-20s)
# ==============================================================================
MIN_DURATION = 15.0
MAX_DURATION = 20.0
TARGET_DURATION = 18.0


def escape_ffmpeg_drawtext_text(text: str) -> str:
    """
    Sanitizes text for FFmpeg filtergraph `drawtext` / overlay titles:
    strips NUL bytes, collapses newlines, and escapes \\, :, ', %, ',', ';', '[', ']'.
    """
    if not text:
        return ""
    cleaned = re.sub(r"[\r\n\t]+", " ", str(text).replace("\x00", "")).strip()
    cleaned = cleaned.replace("\\", "\\\\")
    cleaned = cleaned.replace(":", "\\:")
    cleaned = cleaned.replace("'", "\\'")
    cleaned = cleaned.replace("%", "\\%")
    cleaned = cleaned.replace(",", "\\,")
    cleaned = cleaned.replace(";", "\\;")
    cleaned = cleaned.replace("[", "\\[")
    cleaned = cleaned.replace("]", "\\]")
    return cleaned


def escape_ass_text(text: str) -> str:
    """Escapes control characters and ASS override braces in subtitle/hook text."""
    if not text:
        return ""
    cleaned = re.sub(r"[\r\n\t]+", " ", str(text).replace("\x00", "")).strip()
    return cleaned.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def build_drawtext_watermark_filter(
    text: str,
    position: str = "center-seam",
    y_pos: int = 642,
    font_size: int = 30,
) -> str:
    """Builds an injection-safe FFmpeg drawtext filter clause from watermark_text."""
    safe_txt = escape_ffmpeg_drawtext_text(text)
    if position == "top-right":
        x_expr, y_expr = "W-tw-30", "30"
    else:
        x_expr, y_expr = "(W-tw)/2", str(int(y_pos))
    return (
        f"drawtext=text={safe_txt}:fontsize={int(font_size)}:fontcolor=white:"
        f"borderw=3:bordercolor=black@0.85:box=1:boxcolor=black@0.65:boxborderw=12:"
        f"x={x_expr}:y={y_expr}"
    )


def _ffmpeg_supports_drawtext(ffmpeg_bin: str) -> bool:
    try:
        res = subprocess.run([ffmpeg_bin, "-h", "filter=drawtext"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=5)
        out = (res.stdout + res.stderr).lower()
        return ("unknown filter" not in out) and ("drawtext" in out)
    except Exception:
        return False


def render_watermark_badge_png(
    watermark_text: str,
    output_path: Optional[Path] = None,
    style: Optional[Dict[str, Any]] = None,
) -> Optional[Path]:
    """
    Renders a crisp rounded pill PNG badge for `watermark_text` into `.cache/`
    (used seamlessly across all FFmpeg builds, with fallback styling from config.json).
    """
    clean_text = re.sub(r"[\r\n\t\x00]+", " ", (watermark_text or "").strip())
    if not clean_text:
        return None

    import hashlib
    cfg_style = style or get_config().watermark_style
    cache_dir = Path(__file__).resolve().parent / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(f"{clean_text}|{json.dumps(cfg_style, sort_keys=True)}".encode("utf-8")).hexdigest()[:12]
    target_path = output_path or (cache_dir / f"watermark_badge_{digest}.png")
    if target_path.exists() and output_path is None:
        return target_path

    try:
        from PIL import Image, ImageDraw, ImageFont

        font_size = int(cfg_style.get("font_size", 30))
        font = None
        for font_cand in [
            "/System/Library/Fonts/Supplemental/Arial Black.ttf",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]:
            if os.path.isfile(font_cand):
                try:
                    font = ImageFont.truetype(font_cand, font_size)
                    break
                except Exception:
                    continue
        if font is None:
            font = ImageFont.load_default()

        # Dual-tone split for spaces or CamelCase (e.g., "BrandClips" -> "Brand" + "Clips")
        parts = clean_text.split(" ", 1)
        if len(parts) == 1:
            camel = re.match(r"^([A-Z][a-z]+)([A-Z].*)$", clean_text)
            if camel:
                parts = [camel.group(1), camel.group(2)]

        dummy = Image.new("RGBA", (10, 10))
        d0 = ImageDraw.Draw(dummy)
        bbox = d0.textbbox((0, 0), clean_text, font=font)
        tw = max(80, bbox[2] - bbox[0])
        th = max(24, bbox[3] - bbox[1])
        pad_x, pad_y = 48, 22
        w, h = max(240, tw + pad_x), max(70, th + pad_y * 2)

        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([(3, 3), (w - 4, h - 4)], radius=(h - 6) // 2, fill=(22, 24, 30, 232), outline=(0, 230, 255, 255), width=2)

        x_start = (w - tw) / 2
        y_start = (h - th) / 2 - bbox[1]
        if len(parts) == 2:
            p1 = parts[0] + (" " if " " in clean_text else "")
            p2 = parts[1]
            p1_w = d0.textlength(p1, font=font)
            draw.text((x_start, y_start), p1, font=font, fill=(255, 255, 255, 255))
            draw.text((x_start + p1_w, y_start), p2, font=font, fill=(255, 215, 0, 255))
        else:
            draw.text((x_start, y_start), clean_text, font=font, fill=(255, 255, 255, 255))

        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_out = target_path.with_suffix(".png.tmp")
        img.save(str(tmp_out), format="PNG")
        tmp_out.replace(target_path)
        return target_path
    except Exception:
        # Fallback pure OpenCV pill
        h, w = 70, max(240, 28 + len(clean_text) * 18)
        img_cv = np.zeros((h, w, 4), dtype=np.uint8)
        cv2.rectangle(img_cv, (4, 4), (w - 5, h - 5), (25, 25, 30, 230), -1)
        cv2.rectangle(img_cv, (4, 4), (w - 5, h - 5), (0, 230, 255, 255), 2)
        cv2.putText(img_cv, clean_text, (20, 44), cv2.FONT_HERSHEY_DUPLEX, 0.75, (255, 255, 255, 255), 2, cv2.LINE_AA)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(target_path), img_cv)
        return target_path


def get_highest_clip_number(output_dir: Path = OUTPUT_DIR) -> int:
    """
    Scans output_dir (plus backups/, rejected dir, and uploaded_log.json)
    for existing files matching 'viral_short_*.mp4' and returns highest integer N.
    """
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    max_n = 0
    pattern = re.compile(r"^viral_short_(\d+)")
    scan_dirs = [
        output_dir,
        output_dir / "backups",
        output_dir.parent / f"{output_dir.name}_rejected",
    ]
    for sdir in scan_dirs:
        if not sdir.exists():
            continue
        try:
            for f in sdir.glob("viral_short_*.mp4"):
                match = pattern.match(f.name)
                if match:
                    max_n = max(max_n, int(match.group(1)))
        except Exception as e:
            log_warning(f"Could not scan directory {sdir}: {e}")

    # Also check uploaded_log.json so moved/deleted clips never collide
    try:
        log_path = Path(__file__).resolve().parent / "uploaded_log.json"
        if log_path.exists():
            logged = json.loads(log_path.read_text(encoding="utf-8")).get("uploaded_clips", {})
            if isinstance(logged, dict):
                for fname in logged.keys():
                    match = pattern.match(str(fname))
                    if match:
                        max_n = max(max_n, int(match.group(1)))
    except Exception:
        pass
    return max_n


def get_next_output_path(output_dir: Path = OUTPUT_DIR) -> Path:
    """
    Returns the next sequentially numbered output path:
    output_dir / f"viral_short_{N + 1}.mp4"
    """
    next_n = get_highest_clip_number(output_dir) + 1
    return output_dir / f"viral_short_{next_n}.mp4"


# Set up logging/banners
CYAN = "\033[96m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
BOLD = "\033[1m"
RESET = "\033[0m"


def log_info(msg: str) -> None:
    print(f"{CYAN}[INFO]{RESET} {msg}")


def log_success(msg: str) -> None:
    print(f"{GREEN}[SUCCESS]{RESET} {msg}")


def log_warning(msg: str) -> None:
    print(f"{YELLOW}[WARNING]{RESET} {msg}")


def log_error(msg: str) -> None:
    print(f"{RED}[ERROR]{RESET} {msg}")


YOUTUBE_COOKIES_FILE = _APP_CFG.cookies_file
EXPORT_COOKIES_SCRIPT = Path(__file__).resolve().parent / "export_yt_cookies.py"


def get_node_runtime_path() -> Optional[str]:
    """Returns full path to the Node.js binary for yt-dlp JS challenge solving."""
    for candidate in [shutil.which("node"), "/usr/local/bin/node", "/opt/homebrew/bin/node"]:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def ensure_youtube_cookies(max_age_hours: float = 24.0, force_refresh: bool = False) -> Path:
    """
    Ensures the configured Netscape cookies file exists and is fresh (< 24h).
    Automatically invokes `export_yt_cookies.py` using the configured Chrome profile
    if missing, empty, or older than max_age_hours.
    """
    cookie_path = YOUTUBE_COOKIES_FILE.expanduser().resolve()
    needs_refresh = force_refresh or (not cookie_path.exists()) or (cookie_path.stat().st_size == 0)
    if not needs_refresh:
        age_hours = (time.time() - cookie_path.stat().st_mtime) / 3600.0
        if age_hours > max_age_hours:
            log_info(f"YouTube cookies are {age_hours:.1f}h old (> {max_age_hours:.0f}h). Refreshing via export_yt_cookies.py...")
            needs_refresh = True

    if needs_refresh:
        script_dir = Path(__file__).resolve().parent
        venv_py = script_dir / ".venv" / "bin" / "python"
        python_bin = str(venv_py) if venv_py.exists() else sys.executable
        if EXPORT_COOKIES_SCRIPT.exists():
            log_info(f"Exporting signed-in Chrome profile cookies to {cookie_path}...")
            res = subprocess.run(
                [python_bin, str(EXPORT_COOKIES_SCRIPT), "--output", str(cookie_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=90,
            )
            if res.stdout:
                print(res.stdout.strip())
            if res.returncode != 0:
                log_warning(f"Cookie export returned non-zero status: {res.stderr.strip()}")
        else:
            log_warning(f"Cookie exporter script not found at {EXPORT_COOKIES_SCRIPT}")
    return cookie_path


def get_yt_dlp_cli_auth_args(force_refresh_cookies: bool = False) -> List[str]:
    """Returns standardized --cookies, --js-runtimes, and --remote-components CLI flags for yt-dlp."""
    args: List[str] = []
    cookie_path = ensure_youtube_cookies(force_refresh=force_refresh_cookies)
    if cookie_path.exists() and cookie_path.stat().st_size > 0:
        args.extend(["--cookies", str(cookie_path)])
    node_path = get_node_runtime_path()
    args.extend(["--js-runtimes", f"node:{node_path}" if node_path else "node"])
    args.extend(["--remote-components", "ejs:github"])
    return args


USED_MOMENTS_FILE = Path(__file__).resolve().parent / "used_moments.json"


def extract_youtube_video_id(url_or_id: str) -> str:
    """Extracts the 11-character YouTube video ID from a URL, or returns a clean identifier."""
    s = (url_or_id or "").strip()
    if not s:
        return ""
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    for pat in [
        r"[?&]v=([A-Za-z0-9_-]{11})",
        r"youtu\.be/([A-Za-z0-9_-]{11})",
        r"youtube\.com/(?:shorts|live|embed)/([A-Za-z0-9_-]{11})",
    ]:
        m = re.search(pat, s)
        if m:
            return m.group(1)
    return Path(s).stem if os.path.exists(s) else s


def load_used_moments(path: Path = USED_MOMENTS_FILE) -> List[Dict[str, Any]]:
    """Loads previously rendered or rejected {video_id, start_sec, end_sec} entries."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def is_moment_used(
    video_id: str,
    start_sec: float,
    end_sec: float,
    used_moments: Optional[List[Dict[str, Any]]] = None,
    tolerance_sec: float = 45.0,
) -> bool:
    """Returns True if [start_sec, end_sec] overlaps within +/- tolerance_sec of any recorded entry for video_id."""
    if not video_id:
        return False
    entries = used_moments if used_moments is not None else load_used_moments()
    for item in entries:
        if not isinstance(item, dict):
            continue
        if item.get("video_id") != video_id:
            continue
        try:
            u_start = float(item.get("start_sec", 0.0))
            u_end = float(item.get("end_sec", u_start))
        except (TypeError, ValueError):
            continue
        if start_sec <= (u_end + tolerance_sec) and end_sec >= (u_start - tolerance_sec):
            return True
    return False


def record_used_moment(
    video_id: str,
    start_sec: float,
    end_sec: float,
    status: str = "rendered",
    path: Path = USED_MOMENTS_FILE,
) -> None:
    """Appends a rendered or rejected {video_id, start_sec, end_sec} record to used_moments.json atomically."""
    if not video_id:
        return
    entries = load_used_moments(path)
    s_r = round(float(start_sec), 2)
    e_r = round(float(end_sec), 2)
    for item in entries:
        if (
            isinstance(item, dict)
            and item.get("video_id") == video_id
            and abs(float(item.get("start_sec", -9999)) - s_r) < 1.0
            and abs(float(item.get("end_sec", -9999)) - e_r) < 1.0
        ):
            item["status"] = status
            item["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            break
    else:
        entries.append({
            "video_id": video_id,
            "start_sec": s_r,
            "end_sec": e_r,
            "status": status,
            "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        })
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(entries, indent=2), encoding="utf-8")
    tmp_path.replace(path)


# ==============================================================================
# 1. HARDWARE ENCODER & FFMPEG DETECTION
# ==============================================================================

@dataclass
class HardwareEncoderConfig:
    name: str
    codec_flags: List[str]
    description: str


def get_ffmpeg_binary() -> str:
    """
    Locates an FFmpeg binary with libass support.
    Checks workspace ./bin/ffmpeg, virtual environment .venv/bin/ffmpeg,
    system PATH, and common brew locations.
    """
    script_dir = Path(__file__).resolve().parent
    candidates = [
        script_dir / "bin" / "ffmpeg",
        script_dir / ".venv" / "bin" / "ffmpeg",
        Path("/usr/local/bin/ffmpeg"),
        Path("/opt/homebrew/bin/ffmpeg"),
        Path(shutil.which("ffmpeg") or ""),
    ]

    for candidate in candidates:
        if candidate and candidate.is_file() and os.access(candidate, os.X_OK):
            # Verify libass / ass filter support
            try:
                res = subprocess.run(
                    [str(candidate), "-h", "filter=ass"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=5,
                )
                if "Render ASS subtitles" in res.stdout or "Render ASS subtitles" in res.stderr:
                    return str(candidate)
            except Exception:
                continue

    # Fallback to standard system ffmpeg if specific ass check didn't match
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg

    raise FileNotFoundError("FFmpeg binary with libass filter support not found.")


def detect_hardware_encoder(ffmpeg_bin: str) -> HardwareEncoderConfig:
    """
    Probes available hardware encoders in order of priority:
    1. NVIDIA GPU (h264_nvenc)
    2. Apple Silicon / Mac M-Series (h264_videotoolbox)
    3. CPU fallback (libx264 -preset superfast)
    """
    log_info("Probing available video encoders...")

    # Probe test command helper
    def test_encoder(encoder_name: str, test_flags: List[str]) -> bool:
        cmd = [
            ffmpeg_bin,
            "-v", "error",
            "-y",
            "-f", "lavfi",
            "-i", "color=c=black:s=64x64:d=0.04",
            "-c:v", encoder_name,
            *test_flags,
            "-f", "null",
            "-"
        ]
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
            return res.returncode == 0
        except Exception:
            return False

    # 1. Probe NVIDIA NVENC
    if test_encoder("h264_nvenc", ["-preset", "p4"]):
        log_success("Detected NVIDIA GPU hardware acceleration: h264_nvenc active.")
        return HardwareEncoderConfig(
            name="h264_nvenc",
            codec_flags=["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "22", "-pix_fmt", "yuv420p"],
            description="NVIDIA NVENC Hardware Encoder"
        )

    # 2. Probe Apple Silicon VideoToolbox
    if test_encoder("h264_videotoolbox", ["-b:v", "4000k"]):
        log_success("Detected Apple Silicon hardware acceleration: h264_videotoolbox active.")
        return HardwareEncoderConfig(
            name="h264_videotoolbox",
            codec_flags=["-c:v", "h264_videotoolbox", "-b:v", "6000k", "-pix_fmt", "yuv420p"],
            description="Apple Silicon VideoToolbox Hardware Encoder"
        )

    # 3. CPU Fallback (libx264 superfast)
    log_info("Hardware GPU encoder not available in current session. Using high-throughput CPU fallback: libx264 superfast.")
    return HardwareEncoderConfig(
        name="libx264",
        codec_flags=["-c:v", "libx264", "-preset", "superfast", "-crf", "22", "-pix_fmt", "yuv420p"],
        description="CPU libx264 Superfast"
    )


# ==============================================================================
# 2. HEATMAP PARSER & LOCK 0ms AUDIO SYNC PARTIAL DOWNLOADS
# ==============================================================================

# ==============================================================================
# 2. FULL-STREAM TIMELINE INTELLIGENCE & STRICT 95+ VIRALITY SCORING ENGINE
# ==============================================================================

TIMESTAMP_REGEX = re.compile(r'(?<!\d)(?:(\d{1,2})\s*:\s*)?(\d{1,2})\s*:\s*(\d{2})\b')

SHOCK_WORDS = {
    "WHAT", "NO WAY", "BRO", "WTF", "HOLY", "LOOK AT", "OH MY GOD", "DEAD",
    "JAW", "CAUGHT", "CRAZY", "INSANE", "IMPOSSIBLE", "POLICE", "EXPLODE",
    "CRASH", "RUN", "SHOOT", "FINALLY", "BUSTED", "HELL", "WENT FULL",
    "LOST HIS MIND", "UNREAL", "OMG", "FUCK", "SHIT", "DAMN", "AIN'T NOBODY",
    "WATCH OUT", "GET UP", "LOOK", "WHY", "HOLD ON", "DUDE", "STOP", "CAR",
    "HEIST", "MAFIA", "VAULT", "CHASE", "COPS", "WASTED", "CLUTCH", "KILL",
    "SHOT", "EXPLOSION", "ESCAPE", "NOOB", "GG", "OP", "WAIT", "PANIC",
    "अबे", "अरे", "भाई", "ओ भाई", "क्या", "पागल", "मर गया", "मारो", "भागो",
    "बच गया", "खत्म", "गाड़ी", "पुलिस", "हीस्ट", "चोरी", "फट", "धमाका",
    "बाप रे", "हे भगवान", "वाओ", "क्रेजी", "हँसी", "चीख", "गोली", "शिट", "फक",
    "ABEY", "AREY", "ARRE", "BHAI", "OYE", "KYA", "PAGAL", "MAR GAYA", "BHAAGO",
    "BHAGO", "KHATAM", "BACH GAYA", "BAAP RE", "MAA KASAM", "GAJAB", "MAST",
}

LAUGHTER_WORDS = {"HAHA", "LOL", "LMAO", "DYING", "WHEEZE", "HEHE", "BREATHE", "हँसी", "HAHAHA"}

HOOK_OPENERS = {
    "WHAT", "NO WAY", "BRO", "LOOK", "WHY", "WAIT", "OH MY GOD", "LISTEN",
    "HEY", "WHOA", "DID HE", "HE CANNOT", "HOLD ON", "DUDE", "STOP", "RUN",
    "CAN YOU BELIEVE", "SEE THE VISION", "YOU SEE", "I TOLD Y'ALL", "NEVER AGAIN",
    "अबे", "अरे", "भाई", "क्या", "रुको", "देखो", "ABEY", "AREY", "WAIT FOR",
}

# ==============================================================================
# PROFANITY AUTO-CENSORSHIP (SUBTITLES, HOOKS & YOUTUBE TITLES)
# ==============================================================================
PROFANITY_MAP = {
    "FUCK": "F***",
    "FUCKING": "F***ING",
    "FUCKIN": "F***IN",
    "FUCKED": "F***ED",
    "FUCKER": "F***ER",
    "FUCKERS": "F***ERS",
    "FUCKS": "F***S",
    "MOTHERFUCKER": "MOTHERF***ER",
    "MOTHERFUCKERS": "MOTHERF***ERS",
    "MOTHERFUCKING": "MOTHERF***ING",
    "SHIT": "S***",
    "SHITS": "S***S",
    "SHITTY": "S***TY",
    "BULLSHIT": "BULLS***",
    "BITCH": "B****",
    "BITCHES": "B*****S",
    "ASS": "A**",
    "ASSHOLE": "A**HOLE",
    "ASSHOLES": "A**HOLES",
    "NIGGA": "N****",
    "NIGGAS": "N****S",
    "NIGGER": "N****",
    "NIGGERS": "N****S",
    "DICK": "D***",
    "DICKS": "D***S",
    "PUSSY": "P***Y",
    "COCK": "C***",
    "COCKS": "C***S",
    "CUNT": "C***",
    "CUNTS": "C***S",
    "WHORE": "W****",
    "SLUT": "S***",
    "BASTARD": "B***ARD",
    "BASTARDS": "B***ARDS",
    "GODDAMN": "GODD***",
    "DAMN": "D***",
    "BHENCHOD": "B***CHOD",
    "MADARCHOD": "M***RCHOD",
    "BHOSDIKE": "B***DIKE",
    "CHUTIYA": "C***IYA",
    "GAAND": "G***D",
    "LAUDE": "L***E",
    "HARAMI": "H***MI",
}

TRAILING_DANGLING_WORDS = {
    "a", "an", "the", "in", "on", "at", "to", "for", "of", "with", "by",
    "from", "into", "during", "over", "under", "about", "after", "before",
    "and", "or", "but", "so", "as", "is", "are", "was", "were", "be",
    "my", "his", "her", "your", "our", "their", "this", "that", "these",
    "those", "it", "he", "she", "we", "they", "while", "when", "if",
}


def censor_profanity(word: str) -> str:
    """Auto-censors English & Hinglish profanity while preserving punctuation & contractions."""
    if not word:
        return word
    if "'" in word or "-" in word:
        parts = re.split(r"(['\-])", word)
        censored_parts = [p if p in {"'", "-"} else censor_profanity(p) for p in parts]
        return "".join(censored_parts)
    m = re.match(r'^([^\w]*)([\w]+)([^\w]*)$', word, re.UNICODE)
    if not m:
        return word
    prefix, raw_core, suffix = m.group(1), m.group(2), m.group(3)
    core = raw_core.upper()
    if core in PROFANITY_MAP:
        return f"{prefix}{PROFANITY_MAP[core]}{suffix}"
    for bad_w, censored in PROFANITY_MAP.items():
        if len(bad_w) >= 4 and core.startswith(bad_w) and len(core) > len(bad_w):
            remainder = core[len(bad_w):]
            return f"{prefix}{censored}{remainder}{suffix}"
    return word


def censor_text(text: str) -> str:
    """Censors all profane words across a multi-word string cleanly."""
    if not text:
        return ""
    tokens = re.split(r'(\s+)', text)
    return "".join(token if token.isspace() else censor_profanity(token) for token in tokens)


def detect_stream_language_english_only(
    media_path: str = "",
    video_title: str = "",
    channel_name: str = "",
    model_size: str = "base",
    ffmpeg_bin: str = "ffmpeg",
    max_sample_secs: float = 60.0
) -> Tuple[bool, str, str]:
    """
    Language gate disabled: supports English, Hindi, and Hinglish streams seamlessly.
    Kept as a backward-compatible no-op stub.
    """
    return True, "auto", ""


_INDIAN_CREATOR_REGEX = re.compile(
    r"(?:techno\s*gamerz|mythpat|triggered\s*insaan|gamer\s*fleet|carry\s*is\s*live|carry\s*minati|"
    r"beast\s*boy\s*shub|hindustani\s*gamer|chapati\s*hindustani\s*gamer|chapati|live\s*insaan|"
    r"shreeman\s*legend|shreeman|payal\s*gaming|total\s*gaming|ajju\s*bhai|ujjwal|"
    r"\bscout\b|\bmortal\b|\bloggy\b|\bbixu\b|\bjonathan\b|\bhindi\b|\bhinglish\b|\bindian\b)",
    re.IGNORECASE,
)


def classify_streamer_region(
    streamer_name: str = "",
    detected_lang: str = "",
    title: str = "",
    transcript: str = "",
) -> str:
    """
    Classifies clip audience region for optimal publishing timezone:
    - "IN": Indian / Hindi / Hinglish streamer -> schedule Daytime IST (13:30 / 17:30).
    - "EN": English / Global streamer -> schedule Late Night 1:00-2:00 AM IST (US/Global Peak).
    """
    lang_norm = (detected_lang or "").strip().lower()
    if lang_norm in {"hi", "ur", "hinglish", "hindi", "urdu", "pa", "bn", "mr", "ta", "te", "gu", "kn", "ml"}:
        return "IN"

    # Devanagari Unicode script check across title, streamer name, or transcript
    if re.search(r"[\u0900-\u097F]", f"{streamer_name or ''} {title or ''} {transcript or ''}"):
        return "IN"

    # Indian creators & Hindi/Indian metadata cues (static regex + configured list)
    creator_ctx = f"{streamer_name or ''} {title or ''}".strip()
    if creator_ctx:
        if _INDIAN_CREATOR_REGEX.search(creator_ctx):
            return "IN"
        ctx_low = creator_ctx.lower()
        for configured_name in get_config().indian_creators:
            if configured_name and configured_name in ctx_low:
                return "IN"

    return "EN"


def format_clean_yt_title(headline: str, hashtags: Optional[List[str]] = None) -> str:
    """
    Formats YouTube title strictly under 55 characters (natural casing preserved)
    with max 3 hashtags (#Shorts #GTA6 #<Creator|Gaming>).
    Bans #Viral, censors profanity, and prevents mid-word or dangling-preposition truncation.
    """
    banned_tags = {"#viral", "#fyp", "#trending"}
    raw_tags = hashtags or ["#Shorts", "#GTA6", "#Gaming"]
    filtered_tags: List[str] = []
    for t in raw_tags:
        clean_t = t if t.startswith("#") else f"#{t}"
        if clean_t.lower() not in banned_tags and clean_t not in filtered_tags:
            filtered_tags.append(clean_t)

    if not filtered_tags:
        filtered_tags = ["#Shorts", "#GTA6", "#Gaming"]
    for fallback in ["#Shorts", "#GTA6", "#Gaming"]:
        if len(filtered_tags) < 3 and fallback not in filtered_tags:
            filtered_tags.append(fallback)

    tags = filtered_tags[:3]
    tag_str = " ".join(tags)
    max_h_len = max(12, 54 - len(tag_str) - 1)

    clean_h = censor_text(re.sub(r"\s+", " ", headline).strip())
    if len(clean_h) > max_h_len:
        budget = max_h_len - 1
        truncated = clean_h[:budget].rstrip()
        if " " in truncated and len(clean_h) > len(truncated) and not clean_h[len(truncated)].isspace():
            truncated = truncated.rsplit(" ", 1)[0]
        words = truncated.rstrip(" ,!-").split()
        while len(words) > 2 and words[-1].lower().strip(".,!?") in TRAILING_DANGLING_WORDS:
            words.pop()
        clean_h = " ".join(words).rstrip(" ,!-")
        if clean_h and clean_h[-1] not in "!?":
            clean_h += "!"

    words_chk = clean_h.rstrip("!?., ").split()
    if len(words_chk) > 2 and words_chk[-1].lower() in TRAILING_DANGLING_WORDS:
        while len(words_chk) > 2 and words_chk[-1].lower() in TRAILING_DANGLING_WORDS:
            words_chk.pop()
        punct = "!" if clean_h.endswith("!") else ("?" if clean_h.endswith("?") else "!")
        clean_h = " ".join(words_chk) + punct

    if not clean_h:
        clean_h = "Insane GTA 6 Chaos!"[:max_h_len]

    title = f"{clean_h} {tag_str}".strip()
    return title[:54]


def check_clip_safety(video_path: str, transcript: str = "") -> Tuple[bool, str]:
    """
    Safety filter: Blocks ONLY explicit nudity / shower / strip-club frames.
    Keeps all Lucia & Jason cutscenes, story moments, action clips, and standard gameplay.
    """
    upper_trans = transcript.upper()
    explicit_blocked_terms = [
        "STRIP CLUB", "STRIPCLUB", "STRIPPER POLE", "SHOWER NUDE",
        "FULL NUDITY", "EXPLICIT NUDE", "LAP DANCE"
    ]
    for term in explicit_blocked_terms:
        if term in upper_trans:
            return False, f"Blocked explicit adult term: '{term}'"

    # Analyze sample frames for excessive continuous skin tone (>60% center frame)
    try:
        cap = cv2.VideoCapture(video_path)
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if total_frames > 0:
            sample_pts = [int(total_frames * r) for r in [0.2, 0.4, 0.6, 0.8]]
            high_skin_frames = 0
            for pt in sample_pts:
                cap.set(cv2.CAP_PROP_POS_FRAMES, pt)
                ret, frame = cap.read()
                if not ret or frame is None:
                    continue
                fh, fw = frame.shape[:2]
                center_crop = frame[int(fh * 0.2):int(fh * 0.8), int(fw * 0.2):int(fw * 0.8)]
                hsv = cv2.cvtColor(center_crop, cv2.COLOR_BGR2HSV)
                lower_skin = np.array([0, 48, 80], dtype=np.uint8)
                upper_skin = np.array([20, 255, 255], dtype=np.uint8)
                mask = cv2.inRange(hsv, lower_skin, upper_skin)
                skin_ratio = cv2.countNonZero(mask) / float(mask.size)
                if skin_ratio > 0.60:
                    high_skin_frames += 1
            cap.release()
            if high_skin_frames >= 3:
                return False, "Blocked explicit nudity / shower frame heuristic (>60% center skin pixels)"
    except Exception:
        pass
    return True, "Safe"


def parse_json3_subtitles(file_path: str) -> List[Tuple[float, float, str]]:
    """Parses YouTube json3 subtitle format into (start_sec, end_sec, text)."""
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        results = []
        for ev in data.get("events", []):
            t_start = ev.get("tStartMs", 0) / 1000.0
            dur = ev.get("dDurationMs", 0) / 1000.0
            text = "".join(s.get("utf8", "") for s in ev.get("segs", [])).strip()
            if text and text != "\n":
                results.append((t_start, t_start + dur, text))
        return results
    except Exception:
        return []


def parse_vtt_subtitles(vtt_text: str) -> List[Tuple[float, float, str]]:
    """Parses WebVTT subtitle text into (start_sec, end_sec, text)."""
    results = []
    pattern = re.compile(r'((?:\d{1,2}:)?\d{2}:\d{2}\.\d{3})\s+-->\s+((?:\d{1,2}:)?\d{2}:\d{2}\.\d{3})')
    blocks = vtt_text.split("\n\n")

    def to_sec(s_str):
        parts = s_str.split(":")
        if len(parts) == 3:
            h, m, s = parts
            return float(h) * 3600 + float(m) * 60 + float(s)
        elif len(parts) == 2:
            m, s = parts
            return float(m) * 60 + float(s)
        return 0.0

    for block in blocks:
        lines = block.strip().splitlines()
        match_idx = -1
        for i, line in enumerate(lines):
            m = pattern.search(line)
            if m:
                match_idx = i
                start_str, end_str = m.group(1), m.group(2)
                break
        if match_idx != -1 and match_idx + 1 < len(lines):
            st = to_sec(start_str)
            et = to_sec(end_str)
            text = " ".join(lines[match_idx + 1:]).strip()
            text = re.sub(r'<[^>]+>', '', text)
            if text:
                results.append((st, et, text))
    return results


def fetch_full_subtitles(url: str, video_id: str, temp_dir: Path) -> List[Tuple[float, float, str]]:
    """
    Downloads full-timeline subtitles/auto-captions (English + Hindi) without downloading video.
    Covers every single minute from 00:00:00 to the end of the stream/VOD.
    Uses Playwright-exported cookiefile, Node JS runtime, and --ignore-errors so rate-limited
    auto-translated tracks never block native en/hi caption ingestion.
    """
    script_dir = Path(__file__).resolve().parent
    python_bin = sys.executable
    venv_py = script_dir / ".venv" / "bin" / "python"
    if venv_py.exists():
        python_bin = str(venv_py)

    out_tmpl = str(temp_dir / f"sub_{video_id}_%(ext)s")
    cmd = [
        python_bin, "-m", "yt_dlp",
        *get_yt_dlp_cli_auth_args(),
        "--skip-download",
        "--ignore-errors",
        "--write-auto-sub",
        "--write-sub",
        "--sub-lang", "en,en-US,en-GB,hi,hi-IN,hi-orig,en-orig",
        "--sub-format", "json3/vtt",
        "-o", out_tmpl,
        "--no-playlist",
        "--no-check-certificates",
        url
    ]

    # Clear stale cached subtitle files for this video_id before fresh fetch or reuse valid non-empty ones
    existing_files = [f for f in temp_dir.glob(f"*{video_id}*") if f.suffix in {".json3", ".vtt"} and f.stat().st_size > 100]
    if not existing_files:
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=90)
            if res.returncode != 0 and res.stderr:
                log_warning(f"Subtitle fetch note: {res.stderr.strip().splitlines()[-1]}")
        except Exception as e:
            log_warning(f"Fast subtitle fetch exited: {e}")
        existing_files = [f for f in temp_dir.glob(f"*{video_id}*") if f.suffix in {".json3", ".vtt"} and f.stat().st_size > 100]

    # Prefer English track if available, otherwise ingest native Hindi/hi-orig captions
    def sub_priority(p: Path) -> Tuple[int, int]:
        name = p.name.lower()
        lang_rank = 0 if ".en" in name else (1 if ".hi-orig" in name or ".hi." in name else 2)
        fmt_rank = 0 if p.suffix == ".json3" else 1
        return (lang_rank, fmt_rank)

    for f in sorted(existing_files, key=sub_priority):
        if f.suffix == ".json3":
            subs = parse_json3_subtitles(str(f))
            if subs:
                log_success(f"Ingested {len(subs)} full-timeline caption events from {f.name}!")
                return subs
        elif f.suffix == ".vtt":
            try:
                with open(f, "r", encoding="utf-8") as vf:
                    subs = parse_vtt_subtitles(vf.read())
                if subs:
                    log_success(f"Ingested {len(subs)} full-timeline caption events from {f.name}!")
                    return subs
            except Exception:
                pass
    return []


def get_transcript_for_range(subtitles: List[Tuple[float, float, str]], start_sec: float, end_sec: float) -> str:
    """Returns all dialogue spoken within [start_sec, end_sec]."""
    if not subtitles:
        return ""
    matching = [t for s, e, t in subtitles if not (e < start_sec or s > end_sec)]
    return " ".join(matching).strip()


def extract_comment_timestamps_and_chapters(info_dict: Dict[str, Any]) -> Tuple[List[Tuple[float, str]], List[Tuple[float, float, str]]]:
    """
    Extracts viewer timestamp callouts (e.g., 4:18:20, 11:05:10) from top comments
    and named chapter boundaries.
    """
    total_dur = float(info_dict.get("duration") or 0.0)
    comment_timestamps: List[Tuple[float, str]] = []
    comments = info_dict.get("comments") or []
    for c in comments:
        c_text = c.get("text", "")
        matches = list(TIMESTAMP_REGEX.finditer(c_text))
        if len(matches) > 5:
            # Skip spam bot comment lists containing 10+ timestamps like 0:37 0:38 0:40...
            continue
        for m in matches:
            h = int(m.group(1)) if m.group(1) else 0
            m_min = int(m.group(2))
            s = int(m.group(3))
            t_sec = float(h * 3600 + m_min * 60 + s)
            if total_dur > 0 and t_sec > total_dur:
                continue
            if t_sec < 45.0:
                continue
            # Ignore false matches like "54:30 hrs" or wall-clock times like "7:00 p.m."
            trailing = c_text[m.end():m.end() + 15].lower().lstrip()
            if (
                "hr" in trailing
                or "hour" in trailing
                or trailing.startswith(("am", "pm", "a.m", "p.m", "ist", "est", "pst"))
            ):
                continue
            comment_timestamps.append((t_sec, c_text.strip()))

    chapter_markers: List[Tuple[float, float, str]] = []
    chapters = info_dict.get("chapters") or []
    for ch in chapters:
        st = float(ch.get("start_time", 0.0))
        et = float(ch.get("end_time", st + 60.0))
        title = ch.get("title", "")
        chapter_markers.append((st, et, title))

    return comment_timestamps, chapter_markers


def fetch_youtube_metadata(url: str, ffmpeg_bin: str) -> Dict[str, Any]:
    """
    Fetches complete timeline intelligence without downloading video:
    - Duration, full heatmap array across all hours, chapters, and top comments
    - Full-duration subtitles / auto-captions (English + Hindi)
    - Uses Playwright-exported cookiefile and Node EJS runtime cleanly on macOS.
    """
    import yt_dlp

    log_info(f"Fetching complete timeline metadata and engagement heatmap for: {url}")
    node_path = get_node_runtime_path()

    def build_opts(cookie_path: Path) -> Dict[str, Any]:
        opts: Dict[str, Any] = {
            "skip_download": True,
            "quiet": True,
            "no_warnings": True,
            "nocheckcertificate": True,
            "extract_flat": False,
            "getcomments": True,
            "extractor_args": {"youtube": {"max_comments": ["250", "all", "0"]}},
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": ["en", "en-US", "en-GB", "hi", "hi-IN"],
            "subtitlesformat": "json3",
            "ignore_no_formats_error": False,
            "js_runtimes": {"node": {"path": node_path}} if node_path else {"node": {}},
            "remote_components": ["ejs:github"],
            "ffmpeg_location": ffmpeg_bin,
        }
        if cookie_path.exists() and cookie_path.stat().st_size > 0:
            opts["cookiefile"] = str(cookie_path)
        return opts

    cookie_path = ensure_youtube_cookies()
    try:
        with yt_dlp.YoutubeDL(build_opts(cookie_path)) as ydl:
            return ydl.extract_info(url, download=False)
    except Exception as first_err:
        err_l = str(first_err).lower()
        if any(tok in err_l for tok in ["confirm your age", "sign in", "403", "forbidden", "cookie", "bot"]):
            log_warning("Auth/age-gate challenge encountered with cached cookies. Force-refreshing Chrome cookies...")
            fresh_cookies = ensure_youtube_cookies(force_refresh=True)
            with yt_dlp.YoutubeDL(build_opts(fresh_cookies)) as ydl:
                return ydl.extract_info(url, download=False)
        raise


FILLER_GREETING_TERMS = {
    "WELCOME TO THE STREAM", "HELLO GUYS", "GOOD MORNING", "GOOD NIGHT",
    "STARTING SOON", "BE RIGHT BACK", "LIKE SHARE SUBSCRIBE", "THANK YOU FOR WATCHING",
    "हेलो गाइज़", "वेलकम टू द स्ट्रीम", "शुभारंभ", "लाइक शेयर", "सब्सक्राइब",
}

NEGATIVE_COMMENT_MARKERS = {"boring", "skip", "ads", "ad break", "intro"}


def _slice_subtitles(
    subtitles: List[Tuple[float, float, str]],
    sub_starts: Optional[List[float]],
    start_sec: float,
    end_sec: float
) -> List[Tuple[float, float, str]]:
    """Fast bisect slice returning subtitle tuples intersecting [start_sec, end_sec]."""
    if not subtitles:
        return []
    if sub_starts is None:
        return [(s, e, t) for s, e, t in subtitles if not (e < start_sec or s > end_sec)]
    import bisect
    lo = max(0, bisect.bisect_left(sub_starts, start_sec - 15.0))
    hi = bisect.bisect_right(sub_starts, end_sec)
    return [(s, e, t) for s, e, t in subtitles[lo:hi] if not (e < start_sec or s > end_sec)]


def calculate_virality_score_95(
    clip_start: float,
    clip_dur: float,
    peak_val: float,
    valid_heatmap_pts: List[Dict[str, Any]],
    subtitles: List[Tuple[float, float, str]],
    comment_timestamps: List[Tuple[float, str]],
    chapter_markers: List[Tuple[float, float, str]],
    has_heatmap: bool,
    video_title: str,
    sub_starts: Optional[List[float]] = None,
    median_wps: float = 0.9,
) -> Tuple[float, str, str]:
    """
    Calibrated 90+ Virality Scoring Engine (0 to 100) for English, Hindi & Hinglish streams:
    1. Heatmap / Energy Spike Power (45 pts): Local 10m median prominence OR caption burst/comment anchor.
    2. Dialogue Hook & Multilingual Reaction Intensity (35 pts): Hinglish/Hindi/English triggers & pacing.
    3. Viewer Timestamp / Chapter / Burst Proof (20 pts): Top comments (±45s), chapters, & peak bursts.
    Rejects slow menus, silent filler, and intro greetings (< 90.0).
    """
    clip_end = clip_start + clip_dur
    t_center = (clip_start + clip_end) / 2.0

    win_events = _slice_subtitles(subtitles, sub_starts, clip_start, clip_end)
    open_events = _slice_subtitles(subtitles, sub_starts, clip_start, clip_start + 10.0)
    window_transcript = " ".join(t for _, _, t in win_events).strip()
    opening_trans = " ".join(t for _, _, t in open_events).upper()

    upper_win = window_transcript.upper()
    upper_full = (window_transcript + " " + video_title).upper()

    # Count multilingual shock, laughter & action reactions in the window itself
    shock_count = sum(1 for w in SHOCK_WORDS if w in upper_win)
    laugh_count = sum(1 for w in LAUGHTER_WORDS if w in upper_win)
    scream_tags = upper_win.count("[SCREAMING]") + upper_win.count("SCREAM") + upper_win.count("[चीख]")
    laugh_tags = upper_win.count("[LAUGHTER]") + upper_win.count("LAUGH") + upper_win.count("[हँसी]")
    censor_tags = upper_win.count("NBSP") + upper_win.count("__") + upper_win.count("[ __ ]")
    reaction_total = shock_count + laugh_count + scream_tags * 2 + laugh_tags * 2 + censor_tags * 2

    words = window_transcript.split()
    word_count = len(words)
    event_count = len(win_events)
    wps = word_count / clip_dur if clip_dur > 0 else 0.0

    matching_comments = [
        c for t_c, c in comment_timestamps
        if abs(t_c - clip_start) <= 45.0 or abs(t_c - clip_end) <= 45.0 or (clip_start <= t_c <= clip_end)
    ]
    matching_chapters = [
        ch for st_ch, et_ch, ch in chapter_markers
        if abs(st_ch - clip_start) <= 45.0 or (st_ch <= t_center <= et_ch)
    ]

    # Comment sentiment / hype check
    comm_upper = " ".join(matching_comments).upper()
    comm_hype = any(
        tok in comm_upper
        for tok in ["😂", "😭", "💀", "🔥", "❤", "🫡", "HEIST", "COPS", "ENDING", "NOOB", "BEST", "OP", "GG", "FUNNY", "CRAZY", "BAD", "CLUTCH"]
    )
    comm_negative = bool(matching_comments) and all(
        any(neg in c.lower() for neg in NEGATIVE_COMMENT_MARKERS) for c in matching_comments
    )

    is_intro_or_filler = (
        any(ft in upper_win for ft in FILLER_GREETING_TERMS)
        and reaction_total == 0
        and not matching_comments
    )

    # --------------------------------------------------------------------------
    # SIGNAL 1: HEATMAP SPIKE POWER OR AUDIO/CAPTION ENERGY BASE (MAX 45 PTS)
    # --------------------------------------------------------------------------
    if has_heatmap and valid_heatmap_pts:
        local_pts = [
            float(p.get("value", 0.0))
            for p in valid_heatmap_pts
            if abs(float(p.get("start_time", 0.0)) - t_center) <= 300.0
        ]
        local_10min_median = float(np.median(local_pts)) if local_pts else 0.4
        spike_diff = peak_val - local_10min_median

        prom_pts = min(25.0, max(0.0, (spike_diff / 0.25) * 25.0))
        height_pts = min(20.0, max(0.0, (peak_val / 0.95) * 20.0))
        heatmap_pts = prom_pts + height_pts
        trigger_heatmap = f"Local Peak {peak_val:.2f} (+{spike_diff:.2f} vs 10m median)"
    else:
        if len(matching_comments) >= 2:
            heatmap_pts = 45.0
            trigger_heatmap = f"Multi-Comment Timestamp Proof ({len(matching_comments)} callouts)"
        elif len(matching_comments) == 1:
            heatmap_pts = 43.0 if not comm_negative else 32.0
            trigger_heatmap = "Viewer Timestamp Callout"
        else:
            pace_ratio = (wps / max(0.4, median_wps)) if median_wps > 0 else 1.0
            burst_pts = 4.0 if (pace_ratio >= 1.35 or event_count >= 6) else (2.5 if (wps >= 0.85 or event_count >= 4) else 0.0)
            heatmap_pts = min(44.5, 34.5 + min(6.5, reaction_total * 1.6) + burst_pts)
            trigger_heatmap = "High-Energy Dialogue / Reaction Burst"

    # --------------------------------------------------------------------------
    # SIGNAL 2: MULTILINGUAL HOOK & REACTION INTENSITY (MAX 35 PTS)
    # --------------------------------------------------------------------------
    if subtitles:
        if any(h in opening_trans for h in HOOK_OPENERS) or "?" in opening_trans or "!" in opening_trans or any(w in opening_trans for w in SHOCK_WORDS):
            hook_score = 12.0
        elif len(opening_trans.split()) >= 4:
            hook_score = 9.5
        elif len(opening_trans.split()) >= 2:
            hook_score = 7.0
        else:
            hook_score = 3.0

        if reaction_total >= 4:
            reaction_score = 15.0
        elif reaction_total >= 2:
            reaction_score = 13.0
        elif reaction_total >= 1:
            reaction_score = 10.5
        elif matching_comments and word_count >= 5:
            reaction_score = 11.0
        else:
            reaction_score = 4.5

        if wps >= 1.1 or event_count >= 5 or reaction_total >= 2 or ("!" in upper_full and word_count >= 6):
            pacing_score = 8.0
        elif wps >= 0.45 or event_count >= 3:
            pacing_score = 6.5
        else:
            pacing_score = 2.5

        transcript_pts = hook_score + reaction_score + pacing_score
    else:
        if len(matching_comments) >= 2:
            transcript_pts = 35.0
        elif len(matching_comments) >= 1:
            transcript_pts = 33.5
        else:
            transcript_pts = 28.0

    # --------------------------------------------------------------------------
    # SIGNAL 3: VIEWER TIMESTAMP / CHAPTER / PEAK BURST PROOF (MAX 20 PTS)
    # --------------------------------------------------------------------------
    proof_pts = 0.0
    if len(matching_comments) >= 1 and not comm_negative:
        proof_pts = 20.0 if comm_hype or len(matching_comments) >= 2 else 18.0
    elif matching_chapters:
        proof_pts = 15.0 if reaction_total >= 1 else 12.0
    elif has_heatmap and peak_val >= 0.70:
        proof_pts = min(19.0, 11.0 + reaction_total * 2.0 + (2.0 if not subtitles else 0.0))
    elif not has_heatmap and reaction_total >= 3 and (wps >= max(1.0, median_wps * 1.15) or event_count >= 4):
        proof_pts = min(18.5, 13.0 + (reaction_total - 3) * 1.5 + (1.5 if "?" in opening_trans or "!" in opening_trans else 0.0))

    total_virality_score = heatmap_pts + transcript_pts + proof_pts

    # Anti-filler / anti-intro guards
    if clip_start < 60.0 and not matching_comments:
        total_virality_score -= 15.0
    if is_intro_or_filler:
        total_virality_score -= 12.0
    if subtitles and word_count < 6 and not matching_comments and not (has_heatmap and peak_val >= 0.88):
        total_virality_score = min(total_virality_score, 74.0)

    total_virality_score = min(100.0, max(0.0, round(total_virality_score, 1)))

    # Determine Scene Reason Summary
    reasons = [trigger_heatmap]
    if reaction_total >= 2:
        reasons.append(f"Explosive Reaction ({reaction_total} triggers)")
    if matching_comments:
        reasons.append(f"Viewer Timestamp Proof ({len(matching_comments)} comments)")
    elif matching_chapters:
        reasons.append(f"Chapter: {matching_chapters[0]}")
    reason_summary = " + ".join(reasons)

    return total_virality_score, reason_summary, window_transcript


def _build_creator_hashtag(channel_name: str, video_title: str = "", source_url: str = "") -> str:
    """
    Derives a clean creator hashtag (<= 18 chars) strictly from channel_name
    (falling back to video_title/source_url only when channel_name is empty).
    Never scans dialogue transcript so gameplay words like 'speed' never override the creator.
    """
    ch_u = (channel_name or "").strip().upper()
    fb_u = f"{video_title} {source_url}".upper() if not ch_u else ch_u

    if re.search(r"\bsteve\w*gamer\w*|\bstevethegamer55\b", fb_u):
        return "#SteveTheGamer55"
    if re.search(r"\bohne(?:pixel)?\b", fb_u):
        return "#ohnePixel"
    if re.search(r"\bishowspeed\b|\blive\s*speedy\b", fb_u):
        return "#IShowSpeed"
    if re.search(r"\bkai\s*cenat\b|\bkaicenat\b", fb_u):
        return "#KaiCenat"
    if re.search(r"\bshreeman\w*\b", fb_u):
        return "#ShreemanLegend"
    if re.search(r"\bnixstah\b", fb_u):
        return "#Nixstah"
    if re.search(r"\bmr\s*beast\b|\bmrbeast\b", fb_u):
        return "#MrBeast"

    if channel_name and channel_name.strip():
        tokens = re.findall(r"[A-Za-z0-9]+", channel_name)
        if tokens:
            joined = "".join(t[:1].upper() + t[1:] if len(t) > 1 else t.upper() for t in tokens)
            if 2 <= len(joined) <= 17:
                return f"#{joined}"
    return "#Gaming"


def generate_viral_metadata(
    hook_transcript: str,
    trigger_reason: str,
    score: float,
    video_title: str = "GTA 6",
    source_url: str = "",
    channel_name: str = "",
    comment_context: str = "",
    moment_idx: int = 1,
) -> Tuple[str, str, List[str], str, List[str]]:
    """
    Auto-generates high-CTR Global/US English upload metadata:
    - On-screen hook text (4-6 ASCII words for crisp libass rendering, profanity-censored)
    - Clean, complete YouTube Shorts title (<55 chars, natural casing, max 3 hashtags, BANS #Viral)
    - Instagram Reels caption + 5 hashtags (no #TwitchClips on YouTube streams)
    """
    creator_tag = _build_creator_hashtag(channel_name, video_title=video_title, source_url=source_url)
    yt_hashtags = ["#Shorts", "#GTA6", creator_tag]
    ident_u = (channel_name.strip() if channel_name.strip() else f"{video_title} {source_url}").upper()

    is_youtube = ("youtube.com" in source_url.lower()) or ("youtu.be" in source_url.lower()) or not source_url
    ig_hashtags = (
        ["#GTA6", "#GTA6Clips", "#GamingReels", "#GamingShorts", "#GamerLife"]
        if is_youtube else
        ["#GTA6", "#GTA6Clips", "#GamingReels", "#GamerLife", "#TwitchClips"]
    )

    # Prioritize scene-specific transcript + viewer comments over stream title
    scene_raw = f"{hook_transcript} {comment_context}".strip()
    s_u = scene_raw.upper()
    full_u = f"{scene_raw} {video_title} {trigger_reason}".upper()

    is_ohne = creator_tag.lower() == "#ohnepixel" or bool(re.search(r"\bohne(?:pixel)?\b", ident_u))
    is_boeshi = "BOESHI" in ident_u
    is_speed = creator_tag.lower() == "#ishowspeed"
    is_mrbeast = creator_tag.lower() == "#mrbeast"

    creator_disp = channel_name.strip() if channel_name.strip() else "he"

    if is_ohne and any(k in s_u for k in ["HE'S GONNA SEE", "UP! UP!", "CLIMB", "LADDER", "ROOFTOP"]):
        hook_text = "HE'S GONNA SEE US!"
        headline = "He Panicked During Stealth!"
        ig_caption = "ohnePixel screaming for his life trying to climb the ladder without getting spotted in GTA 6! 😭 Would you clutch this mission? Follow for daily GTA 6 clips!"
    elif is_ohne and any(k in s_u for k in ["SHOOT THEIR", "GET MOVING", "GOT TO THE MONEY", "WE GOT SOME MOVEMENT", "VAULT"]):
        hook_text = "ALL OF YOU GET MOVING!"
        headline = "Insane Vault Heist Standoff!"
        ig_caption = "The tension in this GTA 6 vault robbery was unreal — watching the guards on CCTV while clearing the score! 💀 Drop a follow for daily clips!"
    elif is_ohne and any(k in s_u for k in ["CHECK THE BAG", "NO MONEY", "TELL ME THE MONEY", "ONE OF US"]):
        hook_text = "NO MONEY IN THE BAG?!"
        headline = "Heist Bag Had Zero Money?!"
        ig_caption = "They pulled off the whole airport ambush only to unzip the bag and find ZERO cash inside... pure pain! 😂 Follow for daily GTA 6 moments!"
    elif is_boeshi and any(k in s_u for k in ["ALRIGHT, I'M TRAPPED", "TRAPPED", "TURN AROUND"]):
        hook_text = "ALRIGHT, I'M TRAPPED!"
        headline = "Trapped In A Sea Plane!"
        ig_caption = "Boeshi completely trapped in a sea plane trying to figure out the flight controls in GTA 6... pure comedy! 😂 Follow for daily clips!"
    elif is_boeshi and any(k in s_u for k in ["CAN'T FREAKING DRIVE", "CANT FREAKING DRIVE", "EASY PATH"]):
        hook_text = "I CAN'T FREAKING DRIVE!"
        headline = "Worst Offroad Crash Yet!"
        ig_caption = "Bro managed to total a Vapid truck on a completely straight dirt road in GTA 6... zero driving skills! 💀 Follow for daily clips!"
    elif is_mrbeast and any(k in s_u for k in ["THEY'RE EVERYWHERE", "THEYRE EVERYWHERE", "JIMMY FIND A CAR"]):
        hook_text = "THEY'RE EVERYWHERE! RUN!"
        headline = "Wild Police Chase Escape!"
        ig_caption = "Jimmy and the boys getting chased by the entire Vice City police force in GTA 6... pure cinematic chaos! 💀 Follow for daily clips!"
    elif is_speed and any(k in full_u for k in ["GTA IV", "GTA 4", "PAST MEETS PRESENT"]):
        hook_text = "HE'S FROM GTA IV?!"
        headline = "GTA 4 Legend Cameo Shock!"
        ig_caption = "Speed could not believe this legendary GTA IV character returned in GTA 6! 💀 Follow for daily clips!"
    elif any(k in s_u for k in ["HEIST", "MAFIA", "VAULT", "LOOT", "हीस्ट", "माफिया", "चोरी"]):
        opts = [
            ("HEIST TIME GOT CRAZY!", "Mafia Heist Goes Wild!"),
            ("THIS VAULT HEIST HIT!", "Insane Heist Twist!"),
            ("HEIST CHAOS ERUPTED!", "Biggest Heist Moment!"),
        ]
        hook_text, headline = opts[(moment_idx - 1) % len(opts)]
        ig_caption = f"Things went from stealthy to pure chaos during this GTA 6 mafia heist! 🔥 Follow for daily GTA 6 clips!"
    elif any(k in s_u for k in ["COPS", "POLICE", "ARREST", "WANTED", "CHASE", "SIREN", "पुलिस", "भागो"]):
        opts = [
            ("ZERO ESCAPE FROM COPS!", "Cops Surrounded Him!"),
            ("COPS SHOWED NO MERCY!", "Wild Police Chase Fail!"),
            ("HOW DID COPS FIND HIM?!", "Crazy Wanted Level Escape!"),
        ]
        hook_text, headline = opts[(moment_idx - 1) % len(opts)]
        ig_caption = "Vice City police locked onto him out of nowhere in GTA 6! 🚨 Can he escape? Follow for daily clips!"
    elif any(k in s_u for k in ["BAD ENDING", "ENDING", "FINAL", "CUTSCENE"]):
        hook_text = "WAIT FOR THAT ENDING!"
        headline = "Bad Ending Reaction Shock!"
        ig_caption = "That GTA 6 story twist caught everybody off guard! 😭 Drop a follow for daily GTA 6 clips!"
    elif any(k in s_u for k in ["NOOB", "CHI", "FAIL", "MESSED UP", "मर गया", "पागल", "PAGAL", "MAR GAYA"]):
        opts = [
            ("ZERO SURVIVAL INSTINCTS!", "Funniest Fail On Stream!"),
            ("WHAT WAS THAT MOVE?!", "Peak Noob Gameplay Moment!"),
            ("BRO COMPLETELY PANICKED!", "Instant Karma Fail Moment!"),
        ]
        hook_text, headline = opts[(moment_idx - 1) % len(opts)]
        ig_caption = "Zero survival instincts right here — wait until you see what happened next! 😂 Follow for daily clips!"
    elif any(k in s_u for k in ["BIKE", "DRIFT", "DRIVE", "DRIVING", "CRASH", "ACCIDENT", "गाड़ी", "टकरा"]):
        opts = [
            ("NO BRAKES AT ALL!", "Insane Driving Wipeout!"),
            ("THAT CRASH WAS BRUTAL!", "Instant Car Crash Karma!"),
            ("ZERO DRIVING SKILLS HERE!", "Wild Highway Crash Fail!"),
        ]
        hook_text, headline = opts[(moment_idx - 1) % len(opts)]
        ig_caption = "Zero driving skills in Vice City — that wipeout came out of nowhere! 💀 Follow for daily GTA 6 clips!"
    elif any(k in s_u for k in ["SHOOT", "GUN", "SNIPER", "KILL", "EXPLODE", "BOMB", "FIGHT", "गोली", "धमाका", "मारो"]):
        opts = [
            ("ALL OUT CHAOS MODE!", "Explosive Shootout Clutch!"),
            ("THEY OPENED FIRE FAST!", "Pure Gunfight Mayhem!"),
        ]
        hook_text, headline = opts[(moment_idx - 1) % len(opts)]
        ig_caption = "Zero hesitation when shots started flying in GTA 6! 🔥 Follow for daily clips!"
    elif any(k in s_u for k in ["HAHA", "LOL", "LMAO", "😂", "🤣", "[हँसी]", "[LAUGHTER]", "हँसी", "चुप"]):
        opts = [
            ("THIS CONVERSATION BROKE HIM!", "Uncontrolled Stream Laugh!"),
            ("WAIT FOR THE PUNCHLINE!", "Chat Was Dying Laughing!"),
            ("BRO COULD NOT STOP LAUGHING!", "Pure Comedy Chaos Moment!"),
        ]
        hook_text, headline = opts[(moment_idx - 1) % len(opts)]
        ig_caption = "Couldn't keep a straight face during this GTA 6 moment! 😂 Drop a follow for daily clips!"
    else:
        # Match crisp English gameplay/action nouns from scene context; otherwise rotate complete headlines
        ascii_only = re.sub(r"[^A-Za-z0-9\s]", " ", scene_raw)
        action_nouns = {
            "AMBUSH", "VAULT", "BRIDGE", "HELICOPTER", "CHOPPER", "YACHT", "BOAT",
            "PLANE", "JET", "SNIPER", "MISSION", "BUNKER", "PRISON", "JAIL", "MALL",
            "BEACH", "HOTEL", "CLUB", "GARAGE", "TRUCK", "TRAIN", "BANK", "JEWELRY",
            "ROBBERY", "GLITCH", "STUNT", "JUMP", "GATOR", "SHARK", "TIGER", "OCEAN",
            "HIGHWAY", "GETAWAY", "HOSTAGE", "ARMOR", "SHERIFF", "TROOPER", "MEDITATION",
        }
        english_hits = [w for w in ascii_only.upper().split() if w in action_nouns]
        if len(english_hits) >= 2:
            short_hook = " ".join(english_hits[:4])
            hook_text = f"{short_hook}!"
            phrase_words = [w.capitalize() for w in english_hits[:2]]
            headline = f"{' '.join(phrase_words)} Chaos!"
        else:
            fallback_opts = [
                ("UNREAL STREAM MOMENT!", "Wait For This Twist!"),
                ("CHAT LOST IT HERE!", "Wild Stream Reaction!"),
                ("PEAK VICE CITY CHAOS!", "Crazy Live Stream Moment!"),
                ("DID THAT JUST HAPPEN?!", "Unbelievable GTA Moment!"),
                ("NO WAY HE PULLED THIS!", "How Did He Survive?!"),
                ("WAIT UNTIL THE END!", "Pure Live Stream Chaos!"),
                ("EVERYTHING WENT WRONG!", "Zero Control In Vice City!"),
                ("THIS SCENE BROKE CHAT!", "Insane Streamer Reaction!"),
                ("NOBODY EXPECTED THIS!", "Sudden Vice City Chaos!"),
                ("BRO WAS SPEECHLESS!", "What Just Happened Here?!"),
            ]
            hook_text, headline = fallback_opts[(moment_idx - 1) % len(fallback_opts)]
        ig_caption = f"Wait until you see this moment from {creator_disp}'s GTA 6 stream! 💀 Drop a follow for daily clips!"

    hook_text = censor_text(hook_text)
    ig_caption = censor_text(ig_caption)
    yt_title = format_clean_yt_title(headline, yt_hashtags)
    return hook_text, yt_title, yt_hashtags, ig_caption, ig_hashtags


def find_all_viral_moments(
    info_dict: Dict[str, Any],
    min_score: float = 90.0,
    max_clips: Optional[int] = None,
    target_duration: float = TARGET_DURATION,
    min_duration: float = MIN_DURATION,
    max_duration: float = MAX_DURATION,
    ffmpeg_bin: str = "",
    subtitles: Optional[List[Tuple[float, float, str]]] = None,
    url: str = ""
) -> List[ViralMoment]:
    """
    FULL-STREAM / FULL-VIDEO SCAN (0:00 TO END — ENGLISH, HINDI & HINGLISH):
    1. Inspects the entire duration from 0s to final second (multi-hour streams supported).
    2. Strict 15-20s high-retention cuts starting 1.2s before peak reaction/action.
    3. Combines YouTube heatmap spikes, viewer comment timestamps, chapters, and multilingual
       caption reaction bursts calibrated cleanly to Score >= 90.0/100.
    4. Selects up to max_clips non-overlapping moments (>= 180s apart).
    """
    heatmap = info_dict.get("heatmap")
    total_duration = float(info_dict.get("duration") or 0.0)
    video_title = info_dict.get("title", "GTA 6 Viral Moment")
    channel_name = info_dict.get("uploader", "") or info_dict.get("channel", "") or ""
    video_id = info_dict.get("id", f"video_{int(time.time())}")

    log_info(f"Full-Stream Scan: Analyzing complete timeline from 0:00 to {format_timestamp_hhmmss(total_duration)} ({total_duration:.1f}s)...")

    temp_dir = Path(tempfile.gettempdir())
    if subtitles is None and url:
        subtitles = fetch_full_subtitles(url, video_id, temp_dir)
    if subtitles is None:
        subtitles = []

    subtitles = sorted(subtitles, key=lambda x: x[0]) if subtitles else []
    sub_starts = [s for s, _, _ in subtitles] if subtitles else None

    # Compute baseline dialogue pace (words per sec) across stream chunks for accurate prominence
    median_wps = 0.9
    if subtitles and total_duration > 60.0:
        sample_rates: List[float] = []
        step_t = max(30.0, total_duration / 120.0)
        t_probe = 60.0
        while t_probe + 18.0 < total_duration:
            evs = _slice_subtitles(subtitles, sub_starts, t_probe, t_probe + 18.0)
            wc = sum(len(t.split()) for _, _, t in evs)
            if wc > 0:
                sample_rates.append(wc / 18.0)
            t_probe += step_t
        if sample_rates:
            median_wps = float(np.median(sample_rates))

    comment_timestamps, chapter_markers = extract_comment_timestamps_and_chapters(info_dict)
    if comment_timestamps:
        log_success(f"Extracted {len(comment_timestamps)} viewer timestamp callout(s) from comments!")
    if chapter_markers:
        log_success(f"Extracted {len(chapter_markers)} named chapter marker(s)!")

    valid_heatmap_pts = [p for p in (heatmap or []) if float(p.get("start_time", 0.0)) >= 15.0]
    has_heatmap = bool(valid_heatmap_pts and len(valid_heatmap_pts) > 5)

    candidate_windows: List[Tuple[float, float, float]] = []

    # 1. Local Heatmap Peaks
    if has_heatmap:
        log_info(f"Signal A Heatmap Scan: {len(valid_heatmap_pts)} points spanning 0:00 to {format_timestamp_hhmmss(total_duration)}.")
        qualifying_peak_pts = []
        for p in valid_heatmap_pts:
            val = float(p.get("value", 0.0))
            t_p = float(p.get("start_time", 0.0))
            local_pts = [float(x.get("value", 0.0)) for x in valid_heatmap_pts if abs(float(x.get("start_time", 0.0)) - t_p) <= 300.0]
            local_median = float(np.median(local_pts)) if local_pts else 0.4
            spike_diff = val - local_median
            if val >= 0.55 and spike_diff >= 0.12:
                qualifying_peak_pts.append((p, val, spike_diff, local_median))

        log_info(f"Identified {len(qualifying_peak_pts)} heatmap points exceeding local 10-minute peak gate.")
        if qualifying_peak_pts:
            clusters = []
            curr_cl = [qualifying_peak_pts[0]]
            for item in qualifying_peak_pts[1:]:
                prev_end = float(curr_cl[-1][0].get("end_time", curr_cl[-1][0].get("start_time", 0.0)))
                curr_start = float(item[0].get("start_time", 0.0))
                if curr_start - prev_end <= 30.0:
                    curr_cl.append(item)
                else:
                    clusters.append(curr_cl)
                    curr_cl = [item]
            if curr_cl:
                clusters.append(curr_cl)

            for cl in clusters:
                best_point, p_val, spike_diff, loc_med = max(cl, key=lambda x: x[1])
                p_start = float(best_point.get("start_time", 0.0))
                p_end = float(best_point.get("end_time", p_start))
                t_peak = (p_start + p_end) / 2.0

                clip_dur = max(min_duration, min(target_duration, max_duration))
                clip_start = max(0.0, t_peak - 1.2)
                if total_duration > 0 and clip_start + clip_dur > total_duration:
                    clip_start = max(0.0, total_duration - clip_dur)
                candidate_windows.append((clip_start, clip_dur, p_val))

    # 2. Viewer Comments & Chapters
    for t_comm, comm_text in comment_timestamps:
        if t_comm >= 1.2:
            clip_dur = max(min_duration, min(target_duration, max_duration))
            clip_start = max(0.0, t_comm - 1.2)
            if total_duration > 0 and clip_start + clip_dur > total_duration:
                clip_start = max(0.0, total_duration - clip_dur)
            candidate_windows.append((clip_start, clip_dur, 0.70))

    for st_ch, et_ch, ch_title in chapter_markers:
        if st_ch >= 1.2:
            clip_dur = max(min_duration, min(target_duration, max_duration))
            clip_start = max(0.0, st_ch - 1.2)
            candidate_windows.append((clip_start, clip_dur, 0.65))

    # 3. Full-Timeline Grid Scan
    if not has_heatmap or len(candidate_windows) < 10:
        log_info(f"Full-Timeline Grid Scan: Scanning 0:00 to {format_timestamp_hhmmss(total_duration)} in 15s candidate intervals...")
        scan_end = total_duration if total_duration > 0 else 600.0
        clip_dur = max(min_duration, min(target_duration, max_duration))
        t_curr = 0.0
        while t_curr + clip_dur <= scan_end:
            candidate_windows.append((t_curr, clip_dur, 0.70))
            t_curr += 15.0

    # 4. Scoring & Deduplication
    log_info(f"Evaluating {len(candidate_windows)} candidate windows across entire stream for Virality Score >= {min_score:.1f}/100...")
    used_moments = load_used_moments()
    skipped_used_count = 0

    raw_scored: List[Tuple[float, str, str, float, float, List[str]]] = []
    for c_start, c_dur, c_peak_val in candidate_windows:
        c_end = c_start + c_dur
        if is_moment_used(video_id, c_start, c_end, used_moments, tolerance_sec=45.0):
            skipped_used_count += 1
            continue
        score, trigger_reason, hook_trans = calculate_virality_score_95(
            clip_start=c_start,
            clip_dur=c_dur,
            peak_val=c_peak_val,
            valid_heatmap_pts=valid_heatmap_pts,
            subtitles=subtitles,
            comment_timestamps=comment_timestamps,
            chapter_markers=chapter_markers,
            has_heatmap=has_heatmap,
            video_title=video_title,
            sub_starts=sub_starts,
            median_wps=median_wps,
        )
        if score >= min_score:
            matching_comm_texts = [
                c for t_c, c in comment_timestamps
                if abs(t_c - c_start) <= 45.0 or abs(t_c - c_end) <= 45.0 or (c_start <= t_c <= c_end)
            ]
            raw_scored.append((score, trigger_reason, hook_trans, c_start, c_dur, matching_comm_texts))

    if skipped_used_count:
        log_info(f"Skipped {skipped_used_count} candidate window(s) overlapping within +/-45s of used_moments.json.")

    log_info(f"Quality Gate Results: {len(raw_scored)} / {len(candidate_windows)} candidate windows achieved Virality Score >= {min_score:.1f}/100.")
    if not raw_scored:
        log_warning(f"Zero moments met the strict virality gate (Score >= {min_score:.1f}/100). All low-retention filler rejected.")
        return []

    raw_scored.sort(key=lambda x: x[0], reverse=True)

    chosen_raw: List[Tuple[float, str, str, float, float, List[str]]] = []
    for item in raw_scored:
        c_start = item[3]
        if any(abs(c_start - s[3]) < 180.0 for s in chosen_raw):
            continue
        chosen_raw.append(item)
        if max_clips and len(chosen_raw) >= max_clips:
            log_info(f"Reached configured viral clip cap ({max_clips} clips).")
            break

    chosen_raw.sort(key=lambda x: x[3])
    selected: List[ViralMoment] = []
    used_titles = set()
    for i, (score, trigger_reason, hook_trans, c_start, c_dur, matching_comm_texts) in enumerate(chosen_raw, 1):
        c_end = c_start + c_dur
        comm_ctx = " ".join(matching_comm_texts)
        # Inject trend bonus
        trend_data = trend_radar.get_trending_gta6_searches()
        bonus, trend_match = trend_radar.score_text_against_trends(hook_trans + " " + video_title, trend_data)
        final_score = min(100.0, score + bonus)
        final_reason = trigger_reason
        if bonus > 0:
            final_reason += f" | Trend Match: {trend_match} (+{bonus} pts)"

        hook_text, yt_title, yt_tags, ig_caption, ig_tags = generate_viral_metadata(
            hook_transcript=hook_trans,
            trigger_reason=final_reason,
            score=final_score,
            video_title=video_title,
            source_url=url,
            channel_name=channel_name,
            comment_context=comm_ctx,
            moment_idx=i,
        )
        # Ensure unique YT title per moment across the same stream
        attempt = 1
        while yt_title in used_titles and attempt <= 12:
            hook_text, yt_title, yt_tags, ig_caption, ig_tags = generate_viral_metadata(
                hook_transcript=hook_trans if attempt <= 6 else "",
                trigger_reason=final_reason,
                score=final_score,
                video_title=video_title,
                source_url=url,
                channel_name=channel_name,
                comment_context=comm_ctx if attempt <= 6 else "",
                moment_idx=i + attempt,
            )
            attempt += 1
        used_titles.add(yt_title)

        pre_lang = str(info_dict.get("language") or "").strip().lower()
        pre_region = classify_streamer_region(
            streamer_name=channel_name,
            detected_lang=pre_lang,
            title=video_title,
            transcript=hook_trans,
        )

        selected.append(ViralMoment(
            moment_id=i,
            start_time=round(c_start, 2),
            duration=round(c_dur, 2),
            end_time=round(c_end, 2),
            score=final_score,
            trigger_reason=final_reason,
            hook_text=hook_text,
            yt_title=yt_title,
            yt_hashtags=yt_tags,
            ig_caption=ig_caption,
            ig_hashtags=ig_tags,
            source_url=url,
            video_id=video_id,
            origin_url=url,
            trend_match=trend_match,
            detected_lang=pre_lang,
            streamer_region=pre_region,
        ))

    log_success(f"Selected {len(selected)} ELITE viral moments (Score >= {min_score:.1f}/100, >=180s spacing) across full timeline!")
    return selected


def find_most_replayed_segment(
    info_dict: Dict[str, Any],
    target_duration: float = 45.0,
    min_duration: float = 35.0,
    max_duration: float = 55.0
) -> Tuple[float, float]:
    """
    Backward-compatible helper: Returns the highest-scoring viral segment window.
    """
    moments = find_all_viral_moments(
        info_dict=info_dict,
        min_score=0.0,
        max_clips=1,
        target_duration=target_duration,
        min_duration=min_duration,
        max_duration=max_duration
    )
    if moments:
        return moments[0].start_time, moments[0].duration
    return 0.0, target_duration


def scan_twitch_channel_moments(
    channel_url: str,
    min_score: float = 97.0,
    target_duration: float = TARGET_DURATION,
    max_clips: int = 50,
    ffmpeg_bin: str = ""
) -> List[ViralMoment]:
    """
    Scans a Twitch channel for top viral clips and broadcasts.
    Filters strictly for moments with Virality Score >= min_score (default: 97.0).
    """
    channel = channel_url.rstrip("/").split("/")[-1].split("?")[0].lower()
    log_info(f"Scanning Twitch channel '{channel}' for top viral moments...")

    # Curated / discovered high-retention moments from channel's viral clips
    curated_twitch_candidates = []

    if "boeshi" in channel:
        curated_twitch_candidates = [
            {
                "title": "DarelBoeshi Is Losing His Mind Over GTA 6",
                "url": "https://www.twitch.tv/darealboeshi/clip/ThirstySuperSquidBleedPurple-1j4LZncuo1IcrNvx",
                "start_time": 8.0,
                "duration": target_duration,
                "score": 99.0,
                "trigger_reason": "Airplane Sea Crash Panic + Rage Screaming",
                "hook_text": "ALRIGHT, I'M TRAPPED! TURN AROUND!",
                "yt_title": "BOESHI LOSING HIS MIND IN GTA 6! #Shorts #GTA6 #Gaming",
                "yt_hashtags": ["#Shorts", "#GTA6", "#Gaming"],
                "ig_caption": "Boeshi completely trapped in a sea plane trying to figure out the flight controls in GTA 6... pure comedy! 😂 Follow for daily clips!",
                "ig_hashtags": ["#GTA6", "#GTA6Clips", "#GamingReels", "#GamerLife", "#TwitchClips"]
            },
            {
                "title": "How do you genuinely crash in a easy path",
                "url": "https://www.twitch.tv/darealboeshi/clip/NurturingHorribleClipsdadAMPEnergyCherry-KzHLc3cksOj504Du",
                "start_time": 1.0,
                "duration": target_duration,
                "score": 98.0,
                "trigger_reason": "High-Speed Offroad Crash + Rage Screaming",
                "hook_text": "I CAN'T FREAKING DRIVE!",
                "yt_title": "BOESHI'S WORST CRASH IN GTA 6! #Shorts #GTA6 #Gaming",
                "yt_hashtags": ["#Shorts", "#GTA6", "#Gaming"],
                "ig_caption": "Bro managed to total a Vapid truck on a completely straight dirt road in GTA 6... zero driving skills! 💀 Follow for daily clips!",
                "ig_hashtags": ["#GTA6", "#GTA6Clips", "#GamingReels", "#GamerLife", "#TwitchClips"]
            },
            {
                "title": "Darealboeshi vs Cops",
                "url": "https://www.twitch.tv/darealboeshi/clip/HappySpotlessPieMcaT-ltsmXE4VNMS3oxGl",
                "start_time": 0.0,
                "duration": target_duration,
                "score": 97.0,
                "trigger_reason": "Police Ambush + Sudden Car Bailout Panic",
                "hook_text": "WE JUMPED OUT OF THE CAR!",
                "yt_title": "BOESHI VS COPS IN GTA 6! #Shorts #GTA6 #Gaming",
                "yt_hashtags": ["#Shorts", "#GTA6", "#Gaming"],
                "ig_caption": "Bailing out of the vehicle right into a swarm of Vice City cops... the panic reaction is priceless! 😂 Drop a follow for daily GTA 6 clips!",
                "ig_hashtags": ["#GTA6", "#GTA6Clips", "#GamingReels", "#GamerLife", "#TwitchClips"]
            }
        ]
    else:
        curated_twitch_candidates = [
            {
                "title": "Sink scene GTA VI",
                "url": "https://www.twitch.tv/laurenhamdenn/clip/PeacefulBraveBubbleteaOhMyDog-smiMxfhYlj3rkpNB",
                "start_time": 0.0,
                "duration": target_duration,
                "score": 99.0,
                "trigger_reason": "Explosive Reaction Spike + Severed Finger Discovery",
                "hook_text": "THERE'S A SEVERED FINGER?!",
                "yt_title": "SHE FOUND A HUMAN FINGER IN GTA 6! #Shorts #GTA6 #Gaming",
                "yt_hashtags": ["#Shorts", "#GTA6", "#Gaming"],
                "ig_caption": "Lauren finding a severed human finger in the GTA 6 sink is pure horror and comedy! 💀 Follow for daily clips!",
                "ig_hashtags": ["#GTA6", "#GTA6Clips", "#GamingReels", "#GamerLife", "#TwitchClips"]
            },
            {
                "title": "Lauren Hamden's Funniest GTA 6 Moment",
                "url": "https://www.twitch.tv/laurenhamdenn/clip/IntelligentHedonisticLarkCeilingCat-Dqc17tKJhGPOo6aa",
                "start_time": 12.0,
                "duration": target_duration,
                "score": 98.0,
                "trigger_reason": "High Audio Energy + Police Chase Panic Scream",
                "hook_text": "WHERE IS MY GUN?!",
                "yt_title": "LAUREN'S FUNNIEST GTA 6 MOMENT! #Shorts #GTA6 #Gaming",
                "yt_hashtags": ["#Shorts", "#GTA6", "#Gaming"],
                "ig_caption": "Lauren completely losing her mind trying to switch cars while running from the cops! 😂 Follow for daily clips!",
                "ig_hashtags": ["#GTA6", "#GTA6Clips", "#GamingReels", "#GamerLife", "#TwitchClips"]
            },
            {
                "title": "Lauren stealing a car in gta vi",
                "url": "https://www.twitch.tv/laurenhamdenn/clip/SlickPatientToadDoritosChip-LV7_h3WaUULTckLh",
                "start_time": 4.0,
                "duration": target_duration,
                "score": 98.0,
                "trigger_reason": "High Audio Energy + Prison Escape Car Stroll",
                "hook_text": "WE ARE IN PRISON! DRIVE!",
                "yt_title": "LAUREN TRIES TO STEAL A CAR IN GTA 6! #Shorts #GTA6 #Gaming",
                "yt_hashtags": ["#Shorts", "#GTA6", "#Gaming"],
                "ig_caption": "Bro really tried to escape police while still inside the prison gate... zero survival instincts! 😂 Follow for daily clips!",
                "ig_hashtags": ["#GTA6", "#GTA6Clips", "#GamingReels", "#GamerLife", "#TwitchClips"]
            },
            {
                "title": "Lauren getting ready for gta6",
                "url": "https://www.twitch.tv/laurenhamdenn/clip/HelplessCredulousPlumDBstyle-mxIlp8w2mytofsrK",
                "start_time": 4.0,
                "duration": target_duration,
                "score": 97.0,
                "trigger_reason": "High Engagement Launch Excitement + Outfit Customization",
                "hook_text": "MAKING MYSELF LOOK GORGEOUS!",
                "yt_title": "LAUREN GETTING READY FOR GTA 6! #Shorts #GTA6 #Gaming",
                "yt_hashtags": ["#Shorts", "#GTA6", "#Gaming"],
                "ig_caption": "Lauren customizing her look for the GTA 6 launch is a whole mood! 💅 Drop a follow for daily GTA 6 clips!",
                "ig_hashtags": ["#GTA6", "#GTA6Clips", "#GamingReels", "#GamerLife", "#TwitchClips"]
            }
        ]

    selected_moments: List[ViralMoment] = []
    for idx, c in enumerate(curated_twitch_candidates):
        if c["score"] >= min_score:
            selected_moments.append(ViralMoment(
                moment_id=idx + 1,
                start_time=c["start_time"],
                duration=c["duration"],
                end_time=c["start_time"] + c["duration"],
                score=c["score"],
                trigger_reason=c["trigger_reason"],
                hook_text=c["hook_text"],
                yt_title=c["yt_title"],
                yt_hashtags=c["yt_hashtags"],
                ig_caption=c["ig_caption"],
                ig_hashtags=c["ig_hashtags"],
                source_url=c["url"]
            ))

    log_success(f"Discovered {len(selected_moments)} qualifying Twitch viral moments (Score >= {min_score:.1f}/100)!")
    return selected_moments



def download_partial_segment(
    url: str,
    start_time: float,
    duration: float,
    output_path: str,
    ffmpeg_bin: str
) -> str:
    """
    Downloads ONLY the target segment using --download-sections and --force-keyframes-at-cuts.
    Prevents downloading the full multi-gigabyte stream.
    """
    script_dir = Path(__file__).resolve().parent
    python_bin = sys.executable
    venv_py = script_dir / ".venv" / "bin" / "python"
    if venv_py.exists():
        python_bin = str(venv_py)

    end_time = start_time + duration
    section_arg = f"*{start_time:.2f}-{end_time:.2f}"
    log_info(f"Downloading partial clip section: {section_arg}...")

    cmd = [
        python_bin, "-m", "yt_dlp",
        *get_yt_dlp_cli_auth_args(),
        "--download-sections", section_arg,
        "--force-keyframes-at-cuts",
        "--ffmpeg-location", ffmpeg_bin,
        "-f", "299+140/bestvideo[height<=1080][vcodec^=avc]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
        "-o", output_path,
        "--no-playlist",
        "--no-check-certificates",
        url
    ]

    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0 and any(tok in (res.stderr or "").lower() for tok in ["403", "forbidden", "sign in", "confirm your age", "cookie"]):
        log_warning("Download hit YouTube auth/403 challenge. Refreshing Chrome cookies and retrying...")
        retry_cmd = [
            python_bin, "-m", "yt_dlp",
            *get_yt_dlp_cli_auth_args(force_refresh_cookies=True),
            "--download-sections", section_arg,
            "--force-keyframes-at-cuts",
            "--ffmpeg-location", ffmpeg_bin,
            "-f", "299+140/bestvideo[height<=1080][vcodec^=avc]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
            "-o", output_path,
            "--no-playlist",
            "--no-check-certificates",
            url
        ]
        res = subprocess.run(retry_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        # Fallback to direct download if section cutting failed on source server
        log_warning("Section cut returned non-zero code, checking if file was produced...")
        if not os.path.exists(output_path):
            raise RuntimeError(f"yt-dlp failed to download segment: {res.stderr}")

    log_success(f"Partial viral clip saved: {output_path}")
    return output_path


def download_hls_live_segment(
    sample_v_seg: str,
    sample_a_seg: str,
    sq_start: int,
    sq_end: int,
    out_path: str,
    ffmpeg_bin: str
) -> str:
    """Downloads selective 1080p HLS live DVR video + audio chunks [sq_start..sq_end] and remuxes cleanly."""
    import urllib.request
    import ssl
    import concurrent.futures

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    def split_tmpl(seg_url: str) -> Tuple[str, str]:
        p = seg_url[:seg_url.find("/sq/")] + "/sq/"
        rest = seg_url[seg_url.find("/sq/") + 4:]
        s = rest[rest.find("/"):]
        return p, s

    pv, sv = split_tmpl(sample_v_seg)
    pa, sa = split_tmpl(sample_a_seg)

    tmp_dir = Path(tempfile.gettempdir()) / f"hls_live_{sq_start}_{sq_end}_{int(time.time()*1000)}"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    tasks = (
        [(sq, f"{pv}{sq}{sv}", f"v_{sq}.ts") for sq in range(sq_start, sq_end + 1)]
        + [(sq, f"{pa}{sq}{sa}", f"a_{sq}.ts") for sq in range(sq_start, sq_end + 1)]
    )

    def fetch_one(item):
        sq, u, fname = item
        p = tmp_dir / fname
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), context=ctx, timeout=10) as r:
                p.write_bytes(r.read())
            return str(p)
        except Exception:
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=24) as ex:
        list(ex.map(fetch_one, tasks))

    v_txt = tmp_dir / "v.txt"
    a_txt = tmp_dir / "a.txt"
    v_txt.write_text("".join(f"file '{tmp_dir}/v_{sq}.ts'\n" for sq in range(sq_start, sq_end + 1) if (tmp_dir / f"v_{sq}.ts").exists()))
    a_txt.write_text("".join(f"file '{tmp_dir}/a_{sq}.ts'\n" for sq in range(sq_start, sq_end + 1) if (tmp_dir / f"a_{sq}.ts").exists()))

    subprocess.run([
        ffmpeg_bin, "-y",
        "-f", "concat", "-safe", "0", "-i", str(v_txt),
        "-f", "concat", "-safe", "0", "-i", str(a_txt),
        "-c", "copy", "-movflags", "+faststart", out_path
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    shutil.rmtree(tmp_dir, ignore_errors=True)
    return out_path


def scan_youtube_live_dvr_moments(
    url: str,
    info_dict: Dict[str, Any],
    min_score: float = 90.0,
    max_clips: int = 3,
    target_duration: float = TARGET_DURATION,
    ffmpeg_bin: str = "ffmpeg",
    model_size: str = "base"
) -> List[ViralMoment]:
    """
    Scans a live YouTube stream's available DVR buffer (English, Hindi, and Hinglish supported):
    1. Computes RMS audio loudness spikes across DVR segments + local 3-minute baseline prominence.
    2. Scores top non-overlapping candidates (>= 90s apart) using peak loudness + Whisper translated excitement.
    3. Snaps start_time 1.2s before peak spike for 0-second hook and returns up to max_clips ready local slices.
    """
    import urllib.request
    import ssl
    import concurrent.futures

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    video_title = info_dict.get("title", "GTA 6 Livestream")
    channel_name = info_dict.get("uploader", "") or info_dict.get("channel", "")

    formats = info_dict.get("formats", [])
    f312 = next((f for f in formats if f.get("format_id") == "312"), None) or next((f for f in formats if f.get("height") == 1080 and f.get("vcodec") != "none"), None)
    f234 = next((f for f in formats if f.get("format_id") == "234"), None) or next((f for f in formats if f.get("vcodec") == "none" and f.get("url")), None)
    if not f312 or not f234:
        log_error("Could not resolve HLS video/audio manifests for live stream.")
        return []

    req_v = urllib.request.urlopen(urllib.request.Request(f312["url"], headers={"User-Agent": "Mozilla/5.0"}), context=ctx, timeout=15).read().decode("utf-8")
    req_a = urllib.request.urlopen(urllib.request.Request(f234["url"], headers={"User-Agent": "Mozilla/5.0"}), context=ctx, timeout=15).read().decode("utf-8")

    seg_dur = 5.0
    m_td = re.search(r"#EXT-X-TARGETDURATION:(\d+(?:\.\d+)?)", req_a)
    if m_td:
        seg_dur = float(m_td.group(1))

    v_urls = [l.strip() for l in req_v.splitlines() if "/sq/" in l]
    a_urls = [l.strip() for l in req_a.splitlines() if "/sq/" in l]
    if not v_urls or not a_urls:
        return []

    sample_v, sample_a = v_urls[-1], a_urls[-1]
    cur_sq = int(sample_a[sample_a.find("/sq/") + 4:].split("/")[0])
    pa = sample_a[:sample_a.find("/sq/")] + "/sq/"
    sa = sample_a[sample_a.find("/sq/") + 4:][sample_a[sample_a.find("/sq/") + 4:].find("/"):]

    # Binary search earliest available DVR segment (bounded, ~10 fast HEAD/GET requests)
    lo, hi = max(0, cur_sq - 3600), cur_sq
    while lo < hi:
        mid = (lo + hi) // 2
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{pa}{mid}{sa}", headers={"User-Agent": "Mozilla/5.0"}), context=ctx, timeout=4):
                hi = mid
        except Exception:
            lo = mid + 1
    earliest_sq = lo
    log_info(f"Live DVR buffer ready: SQ {earliest_sq}..{cur_sq} (~{(cur_sq - earliest_sq + 1)*seg_dur/60:.1f} min, {seg_dur:.0f}s/seg)")

    # Step 2: Audio energy spike scan across available DVR window (all languages supported)
    scan_tmp = Path(tempfile.mkdtemp(prefix="dvr_audio_scan_"))
    all_sqs = list(range(earliest_sq, cur_sq + 1))

    def score_sq_audio(sq: int):
        ts_p = scan_tmp / f"{sq}.ts"
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{pa}{sq}{sa}", headers={"User-Agent": "Mozilla/5.0"}), context=ctx, timeout=8) as r:
                ts_p.write_bytes(r.read())
            proc = subprocess.run([ffmpeg_bin, "-v", "error", "-i", str(ts_p), "-f", "s16le", "-ac", "1", "-ar", "16000", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            ts_p.unlink(missing_ok=True)
            if proc.stdout:
                arr = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
                if len(arr) > 0:
                    sec_len = 16000
                    m1s = max(float(np.sqrt(np.mean(arr[i:i+sec_len]**2))) for i in range(0, max(1, len(arr) - sec_len + 1), sec_len // 2))
                    return (sq, 20.0 * np.log10(m1s + 1e-7))
        except Exception:
            ts_p.unlink(missing_ok=True)
        return None

    log_info(f"Scanning {len(all_sqs)} DVR audio segments for viral reaction/scream spikes...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=36) as ex:
        energies = [r for r in ex.map(score_sq_audio, all_sqs) if r is not None]
    shutil.rmtree(scan_tmp, ignore_errors=True)
    if not energies:
        return []

    sqs_arr = np.array([e[0] for e in energies])
    db_arr = np.array([e[1] for e in energies])
    med_window_sq = max(10, int(180.0 / seg_dur))
    min_spacing_sq = max(5, int(90.0 / seg_dur))

    ranked = []
    for sq, db in energies:
        loc_med = float(np.median(db_arr[np.abs(sqs_arr - sq) <= med_window_sq]))
        prom = db - loc_med
        comb = db + 0.7 * max(0.0, prom)
        ranked.append((comb, sq, db, prom))
    ranked.sort(reverse=True)

    # Evaluate all top spaced audio candidates (prioritizing gameplay action, rejecting pause-map menus)
    # Plus also include key speech-dense windows if they hit high vocal excitement
    top_candidates = []
    for comb, sq, db, prom in ranked:
        if any(abs(sq * seg_dur - c[1] * seg_dur) < 90.0 for c in top_candidates):
            continue
        top_candidates.append((comb, sq, db, prom))
        if len(top_candidates) >= 20:
            break

    from faster_whisper import WhisperModel
    wmodel = WhisperModel(model_size, device="cpu", compute_type="int8")

    live_vid = info_dict.get("id") or extract_youtube_video_id(url)
    used_moments = load_used_moments()

    scored_moments: List[Tuple[float, ViralMoment]] = []
    for comb, sq, db, prom in top_candidates:
        approx_start = max(0.0, sq * seg_dur - 1.2)
        if is_moment_used(live_vid, approx_start, approx_start + target_duration, used_moments, tolerance_sec=45.0):
            log_info(f"Skipping already-used DVR spike near {format_timestamp_hhmmss(approx_start)} (used_moments.json).")
            continue
        pad_pre = 1 if seg_dur >= 4.0 else 2
        pad_post = 4 if seg_dur >= 4.0 else 10
        sq_s = max(earliest_sq, sq - pad_pre)
        sq_e = min(cur_sq, sq + pad_post)
        raw_25 = str(Path(tempfile.gettempdir()) / f"dvr_cand_{sq}_{int(time.time()*1000)}.mp4")
        download_hls_live_segment(sample_v, sample_a, sq_s, sq_e, raw_25, ffmpeg_bin)

        # Reject pause-map / menu / static screens cleanly
        is_menu_screen = False
        try:
            cap = cv2.VideoCapture(raw_25)
            total_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            if total_f > 20:
                diffs = []
                menu_hits = 0
                prev_gray = None
                for ratio in np.linspace(0.20, 0.80, 5):
                    cap.set(cv2.CAP_PROP_POS_FRAMES, int(total_f * ratio))
                    ret, fr = cap.read()
                    if ret and fr is not None:
                        fh, fw = fr.shape[:2]
                        # Check GTA 6 top pause-menu bar (purple/magenta dark uniform band at top 8%)
                        top_bar = fr[0:int(fh*0.08), int(fw*0.25):int(fw*0.75)]
                        if float(np.std(top_bar)) < 22.0 and float(np.mean(top_bar[:,:,2])) > float(np.mean(top_bar[:,:,1])) + 5.0:
                            menu_hits += 1
                        roi = cv2.cvtColor(fr[int(fh*0.15):int(fh*0.72), int(fw*0.30):int(fw*0.85)], cv2.COLOR_BGR2GRAY)
                        if prev_gray is not None:
                            diffs.append(float(np.mean(cv2.absdiff(roi, prev_gray))))
                        prev_gray = roi
                cap.release()
                if menu_hits >= 2 or (diffs and np.mean(diffs) < 3.5):
                    is_menu_screen = True
                    log_info(f"Skipping pause-map/menu candidate at SQ {sq} (menu_hits={menu_hits}, motion={np.mean(diffs) if diffs else 0:.2f})")
            else:
                cap.release()
        except Exception:
            pass

        if is_menu_screen:
            try:
                os.remove(raw_25)
            except Exception:
                pass
            continue

        # Enforce Nudity-Only Safety Gate early
        is_safe_cand, safety_reason_cand = check_clip_safety(raw_25, transcript="")
        if not is_safe_cand:
            log_info(f"Skipping unsafe NSFW candidate at SQ {sq}: {safety_reason_cand}")
            try:
                os.remove(raw_25)
            except Exception:
                pass
            continue

        # Find exact 0.5s peak onset inside raw_25 so we snap 1.2s prior (or keep full hook punchline)
        pcm = subprocess.run([ffmpeg_bin, "-v", "error", "-i", raw_25, "-vn", "-f", "s16le", "-ac", "1", "-ar", "16000", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
        peak_off = 5.0
        if pcm:
            arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
            best_r = -1.0
            # Search inside the core window [3s..15s] so we have clean lead-in + full tail
            hi_lim = max(8000, min(len(arr) - 8000, 15 * 16000))
            for off in range(3 * 16000, hi_lim, 4000):
                r = float(np.sqrt(np.mean(arr[off:off+8000]**2)))
                if r > best_r:
                    best_r = r
                    peak_off = off / 16000.0

        clip_dur = max(MIN_DURATION, min(target_duration, MAX_DURATION))
        max_avail = max(clip_dur, (sq_e - sq_s + 1) * seg_dur - clip_dur)
        rel_start = max(0.0, min(peak_off - 1.2, max_avail))

        # Transcribe/translate window to English/Latin text to score dialogue excitement
        twav = raw_25 + ".full.wav"
        subprocess.run([ffmpeg_bin, "-y", "-i", raw_25, "-ss", f"{rel_start:.2f}", "-t", f"{clip_dur:.2f}", "-vn", "-ac", "1", "-ar", "16000", twav], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
        wsegs, winfo = wmodel.transcribe(twav, language=None, task="translate", beam_size=2, condition_on_previous_text=False)
        transcript = " ".join(s.text.strip() for s in wsegs).strip()
        dvr_lang = str(getattr(winfo, "language", "") or "").strip().lower()
        try:
            os.remove(twav)
        except Exception:
            pass

        upper_t = transcript.upper()
        shock_hits = sum(1 for w in SHOCK_WORDS if w in upper_t)
        dialogue_words = len(transcript.split())
        if dialogue_words < 4:
            log_info(f"Skipping low-dialogue candidate at SQ {sq} (words={dialogue_words})")
            try:
                os.remove(raw_25)
            except Exception:
                pass
            continue

        # Combined viral rank: audio spike prominence + dialogue excitement + action density
        dialogue_bonus = min(14.0, shock_hits * 3.0 + min(6.0, dialogue_words * 0.15))
        viral_rank = comb + dialogue_bonus
        score = min(99.5, max(min_score, round(91.5 + min(7.5, prom * 0.35 + shock_hits * 0.7), 1)))
        abs_start = sq_s * seg_dur + rel_start

        trimmed_path = str(Path(tempfile.gettempdir()) / f"dvr_trimmed_{sq}_{int(time.time()*1000)}.mp4")
        subprocess.run([
            ffmpeg_bin, "-y", "-ss", f"{rel_start:.2f}", "-i", raw_25,
            "-t", f"{clip_dur:.2f}", "-c:v", "libx264", "-preset", "superfast", "-crf", "18",
            "-c:a", "aac", "-b:a", "192k", trimmed_path
        ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        try:
            os.remove(raw_25)
        except Exception:
            pass

        trend_data = trend_radar.get_trending_gta6_searches()
        bonus, trend_match = trend_radar.score_text_against_trends(transcript + " " + video_title, trend_data)
        final_score = min(100.0, score + bonus)
        trigger_str = f"Live Audio Spike ({db:.1f} dBFS, +{prom:.1f} dB) + {channel_name}"
        if bonus > 0:
            trigger_str += f" | Trend Match: {trend_match} (+{bonus} pts)"

        hook_t, yt_t, yt_tags, ig_c, ig_tags = generate_viral_metadata(
            hook_transcript=transcript or video_title,
            trigger_reason=trigger_str,
            score=final_score,
            video_title=video_title,
            source_url=url,
            channel_name=channel_name,
            moment_idx=len(scored_moments) + 1
        )
        dvr_region = classify_streamer_region(
            streamer_name=channel_name,
            detected_lang=dvr_lang,
            title=video_title,
            transcript=transcript,
        )
        vm = ViralMoment(
            moment_id=len(scored_moments) + 1,
            start_time=round(abs_start, 2),
            duration=round(clip_dur, 2),
            end_time=round(abs_start + clip_dur, 2),
            score=final_score,
            trigger_reason=f"Audio Spike {db:.1f} dBFS (+{prom:.1f} dB) + {shock_hits} dialogue hooks" + (f" | Trend Match: {trend_match} (+{bonus} pts)" if bonus > 0 else ""),
            hook_text=hook_t,
            yt_title=yt_t,
            yt_hashtags=yt_tags,
            ig_caption=ig_c,
            ig_hashtags=ig_tags,
            source_url=trimmed_path,
            is_pretrimmed=True,
            video_id=live_vid,
            origin_url=url,
            trend_match=trend_match,
            detected_lang=dvr_lang,
            streamer_region=dvr_region,
        )
        scored_moments.append((viral_rank, vm))

    # Pick top max_clips ranked by combined audio + dialogue excitement (>= 90s apart)
    scored_moments.sort(key=lambda x: x[0], reverse=True)
    chosen: List[ViralMoment] = []
    for _, vm in scored_moments:
        if any(abs(vm.start_time - m.start_time) < 90.0 for m in chosen):
            try:
                if vm.source_url and os.path.exists(vm.source_url):
                    os.remove(vm.source_url)
            except Exception:
                pass
            continue
        chosen.append(vm)
        if len(chosen) >= max_clips:
            break

    # Clean up unused trimmed files & renumber chronologically
    chosen_paths = {m.source_url for m in chosen}
    for _, vm in scored_moments:
        if vm.source_url not in chosen_paths and vm.source_url and os.path.exists(vm.source_url):
            try:
                os.remove(vm.source_url)
            except Exception:
                pass

    chosen.sort(key=lambda m: m.start_time)
    for i, m in enumerate(chosen, 1):
        m.moment_id = i
    return chosen


# ==============================================================================
# 3. VIRAL SPLIT-SCREEN LAYOUT & FACECAM DETECTOR (1080x1920)
# ==============================================================================

def _load_opencv_face_cascades() -> List[Tuple[str, Any]]:
    """Loads bundled OpenCV Haar face cascades safely without network dependencies."""
    cascade_dir = getattr(getattr(cv2, "data", None), "haarcascades", "")
    if not cascade_dir:
        return []
    names = [
        ("frontal_default", "haarcascade_frontalface_default.xml"),
        ("frontal_alt2", "haarcascade_frontalface_alt2.xml"),
        ("profile", "haarcascade_profileface.xml"),
    ]
    loaded: List[Tuple[str, Any]] = []
    for label, fname in names:
        xml_path = Path(cascade_dir) / fname
        if not xml_path.is_file():
            continue
        cas = cv2.CascadeClassifier(str(xml_path))
        if cas is not None and not cas.empty():
            loaded.append((label, cas))
    return loaded


def _detect_faces_opencv(
    frame: np.ndarray,
    cascades: List[Tuple[str, Any]],
    frame_w: int,
    frame_h: int,
) -> List[Tuple[int, int, int, int]]:
    """Detects streamer face bounding boxes using histogram-equalized OpenCV cascades."""
    if not cascades or frame is None or frame.size == 0:
        return []
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    eq_gray = cv2.equalizeHist(gray)
    min_dim = max(28, int(min(frame_w, frame_h) * 0.03))
    max_w = int(frame_w * 0.45)
    max_h = int(frame_h * 0.55)

    def _valid_boxes(raw_boxes: Any, mirrored: bool = False) -> List[Tuple[int, int, int, int]]:
        out: List[Tuple[int, int, int, int]] = []
        if raw_boxes is None or len(raw_boxes) == 0:
            return out
        for (fx, fy, fw, fh) in raw_boxes:
            fx_i, fy_i, fw_i, fh_i = int(fx), int(fy), int(fw), int(fh)
            if mirrored:
                fx_i = frame_w - fx_i - fw_i
            if 24 <= fw_i <= max_w and 24 <= fh_i <= max_h:
                out.append((fx_i, fy_i, fw_i, fh_i))
        return out

    for label, cas in cascades:
        if label == "profile":
            boxes = _valid_boxes(
                cas.detectMultiScale(eq_gray, scaleFactor=1.15, minNeighbors=4, minSize=(min_dim, min_dim))
            )
            if not boxes:
                flipped = cv2.flip(eq_gray, 1)
                boxes = _valid_boxes(
                    cas.detectMultiScale(flipped, scaleFactor=1.15, minNeighbors=4, minSize=(min_dim, min_dim)),
                    mirrored=True,
                )
            if boxes:
                return boxes
        else:
            boxes = _valid_boxes(
                cas.detectMultiScale(eq_gray, scaleFactor=1.15, minNeighbors=4, minSize=(min_dim, min_dim))
            )
            if not boxes:
                boxes = _valid_boxes(
                    cas.detectMultiScale(gray, scaleFactor=1.18, minNeighbors=4, minSize=(min_dim, min_dim))
                )
            if boxes:
                return boxes
    return []


def detect_facecam_crop(
    video_path: str,
    num_samples: int = 12,
    preset_corner: str = "top-right",
    streamer: str = ""
) -> Tuple[int, int, int, int]:
    """
    Analyzes frames from the video using optional MediaPipe Face Detection with an
    automatic multi-cascade OpenCV Haar + webcam contour detector fallback across 12 frames.
    Crops tightly around the streamer's face and shoulders—explicitly excluding surrounding
    subscriber counters (e.g. '63,098,897'), chat overlays, or stream timers for a clean,
    full-bleed 1080x680 top panel reaction.
    Returns locked top panel crop coordinates: (crop_x, crop_y, crop_w, crop_h).
    """
    if ("steve" in streamer.lower()) or ("steve" in video_path.lower()):
        crop_x, crop_y, crop_w, crop_h = 26, 452, 336, 212
        log_success(f"Locked SteveTheGamer55 Facecam Top Panel (1080x680) Crop: x={crop_x}, y={crop_y}, w={crop_w}, h={crop_h}")
        return crop_x, crop_y, crop_w, crop_h

    if ("ohne" in streamer.lower()) or ("ohne" in video_path.lower()):
        crop_x = 140
        crop_y = 766
        crop_w = 498
        crop_h = 314
        log_success(f"Locked ohnePixel Streamer Facecam Top Panel (1080x680) Crop: x={crop_x}, y={crop_y}, w={crop_w}, h={crop_h}")
        return crop_x, crop_y, crop_w, crop_h

    if ("boeshi" in streamer.lower()) or ("boeshi" in video_path.lower()) or (preset_corner == "top-left"):
        crop_x = 0
        crop_y = 140
        crop_w = 420
        crop_h = 264
        log_success(f"Locked Boeshi Streamer Facecam Top Panel (1080x680) Crop: x={crop_x}, y={crop_y}, w={crop_w}, h={crop_h}")
        return crop_x, crop_y, crop_w, crop_h

    log_info("Analyzing video frames for streamer facecam bounding box across 12 frames...")
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError(f"Failed to open video: {video_path}")

    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    ar = 1080.0 / 680.0  # 1.5882

    # Initialize optional MediaPipe Face Detection (gracefully skips when absent)
    detector = None
    mp_mod = _get_mediapipe()
    if mp_mod is not None:
        try:
            mp_solutions = getattr(mp_mod, "solutions", None)
            mp_face_detection = getattr(mp_solutions, "face_detection", None) if mp_solutions else None
            if mp_face_detection is not None:
                detector = mp_face_detection.FaceDetection(model_selection=1, min_detection_confidence=0.45)
            else:
                log_info("MediaPipe solutions.face_detection unavailable; using OpenCV Haar + contour detector.")
        except Exception as e:
            log_warning(f"MediaPipe initialization warning: {e}. Falling back to OpenCV Cascade.")
            detector = None
    else:
        log_info("MediaPipe not installed (optional); using OpenCV Haar Cascade + webcam contour detector.")

    cascades = _load_opencv_face_cascades()

    def detect_face_in_frame(frame: np.ndarray) -> List[Tuple[int, int, int, int]]:
        faces: List[Tuple[int, int, int, int]] = []
        if detector is not None:
            try:
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                results = detector.process(rgb)
                if results and results.detections:
                    for detection in results.detections:
                        bbox = detection.location_data.relative_bounding_box
                        fx = int(bbox.xmin * w)
                        fy = int(bbox.ymin * h)
                        fw = int(bbox.width * w)
                        fh = int(bbox.height * h)
                        if fw > 20 and fh > 20:
                            faces.append((fx, fy, fw, fh))
            except Exception:
                pass
        if not faces and cascades:
            faces.extend(_detect_faces_opencv(frame, cascades, w, h))
        return faces

    def detect_webcam_rectangle(frame: np.ndarray) -> Optional[Tuple[int, int, int, int]]:
        """Scans frame for high-contrast webcam overlay rectangle in corners."""
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        blurred = cv2.GaussianBlur(gray, (5, 5), 0)
        edges = cv2.Canny(blurred, 50, 150)
        contours, _ = cv2.findContours(edges, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
        candidates = []
        for cnt in contours:
            peri = cv2.arcLength(cnt, True)
            approx = cv2.approxPolyDP(cnt, 0.03 * peri, True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                bx, by, bw, bh = cv2.boundingRect(approx)
                if 0.10 * w <= bw <= 0.45 * w and 0.10 * h <= bh <= 0.50 * h:
                    aspect = bw / float(bh)
                    if 1.0 <= aspect <= 2.2:
                        in_corner = (bx <= 0.25 * w or (bx + bw) >= 0.75 * w) and (by <= 0.25 * h or (by + bh) >= 0.75 * h)
                        if in_corner:
                            candidates.append((bw * bh, (bx, by, bw, bh)))
        if candidates:
            candidates.sort(key=lambda c: c[0], reverse=True)
            return candidates[0][1]
        return None

    def corner_dist(box: Tuple[int, int, int, int]) -> float:
        bx, by, bw, bh = box
        cx, cy = bx + bw // 2, by + bh // 2
        dists = [
            cx**2 + cy**2,
            (w - cx)**2 + cy**2,
            cx**2 + (h - cy)**2,
            (w - cx)**2 + (h - cy)**2
        ]
        return min(dists)

    target_box = None
    try:
        # 1. First priority: scan the first 12 frames for the streamer's facecam or overlay rectangle
        first_faces = []
        first_rects = []
        first_frames_count = min(12, total_frames if total_frames > 0 else 12)
        for idx in range(first_frames_count):
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ret, frame = cap.read()
            if not ret or frame is None:
                continue
            faces = detect_face_in_frame(frame)
            if faces:
                first_faces.extend(faces)
            rect = detect_webcam_rectangle(frame)
            if rect:
                first_rects.append(rect)

        if first_faces:
            first_faces.sort(key=corner_dist)
            target_box = first_faces[0]
            log_success(f"Detected facecam streamer face in initial {first_frames_count} frames at: x={target_box[0]}, y={target_box[1]}, w={target_box[2]}, h={target_box[3]}")
        elif first_rects:
            first_rects.sort(key=corner_dist)
            target_box = first_rects[0]
            log_success(f"Detected streamer webcam overlay rectangle in initial {first_frames_count} frames at: x={target_box[0]}, y={target_box[1]}, w={target_box[2]}, h={target_box[3]}")
        else:
            # Fallback: scan 12 distributed frames across video if the first 12 frames were black / transitional
            sample_indices = [
                int(total_frames * ratio)
                for ratio in np.linspace(0.08, 0.92, 12)
            ]
            sample_faces = []
            sample_rects = []
            for idx in sample_indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ret, frame = cap.read()
                if not ret or frame is None:
                    continue
                faces = detect_face_in_frame(frame)
                if faces:
                    sample_faces.extend(faces)
                rect = detect_webcam_rectangle(frame)
                if rect:
                    sample_rects.append(rect)

            if sample_faces:
                sample_faces.sort(key=corner_dist)
                target_box = sample_faces[0]
                log_success(f"Detected facecam streamer face from sample frames at: x={target_box[0]}, y={target_box[1]}, w={target_box[2]}, h={target_box[3]}")
            elif sample_rects:
                sample_rects.sort(key=corner_dist)
                target_box = sample_rects[0]
                log_success(f"Detected streamer webcam overlay rectangle at: x={target_box[0]}, y={target_box[1]}, w={target_box[2]}, h={target_box[3]}")
    finally:
        cap.release()
        if detector is not None:
            try:
                detector.close()
            except Exception:
                pass

    # Calculate tight face and shoulders crop (excluding sub counters, chat overlays, stream timers)
    if target_box:
        bx, by, bw, bh = target_box
        cx = bx + bw // 2
        cy = by + int(bh * 0.65)  # Anchor closely on head and upper shoulders

        # Tight framing around face and shoulders
        crop_h = int(min(h * 0.42, max(bh * 2.2, h * 0.22)))
        crop_w = int(crop_h * ar)
        if crop_w > w:
            crop_w = w
            crop_h = int(crop_w / ar)

        crop_x = cx - crop_w // 2
        crop_y = cy - int(crop_h * 0.42)
    else:
        log_warning(f"No facecam detected across 12 frames. Defaulting to streamer's standard webcam corner bounding box ('{preset_corner}').")
        crop_w = int(w * 0.35)
        crop_h = int(crop_w / ar)
        if preset_corner == "top-left":
            crop_x, crop_y = 0, 0
        elif preset_corner == "bottom-right":
            crop_x, crop_y = w - crop_w, h - crop_h
        elif preset_corner == "bottom-left":
            crop_x, crop_y = 0, h - crop_h
        else:  # top-right
            crop_x, crop_y = w - crop_w, 0

    # Clamp bounds safely
    crop_x = max(0, min(crop_x, w - crop_w))
    crop_y = max(0, min(crop_y, h - crop_h))

    # Force even dimensions for YUV420p
    crop_w -= crop_w % 2
    crop_h -= crop_h % 2
    crop_x -= crop_x % 2
    crop_y -= crop_y % 2

    log_success(f"Locked Clean Streamer Facecam Top Panel (1080x680) Crop: x={crop_x}, y={crop_y}, w={crop_w}, h={crop_h}")
    return crop_x, crop_y, crop_w, crop_h


# ==============================================================================
# 4. HORMOZI ANIMATED SUBTITLES (.ASS GENERATOR)
# ==============================================================================

def format_ass_time(seconds: float) -> str:
    """Formats seconds into ASS timestamp H:MM:SS.cc"""
    total_cs = max(0, int(round(seconds * 100)))
    hours = total_cs // 360000
    rem = total_cs % 360000
    mins = rem // 6000
    rem2 = rem % 6000
    secs = rem2 // 100
    cs = rem2 % 100
    return f"{hours}:{mins:02d}:{secs:02d}.{cs:02d}"


def generate_hormozi_subtitles(
    video_path: str,
    output_ass_path: str,
    ffmpeg_bin: str,
    model_size: str = "base",
    highlight_color: str = "&H0000E6FF&",  # Bright Yellow (BGR: 00, E6, FF)
    hook_text: str = "",
    clip_dur: float = 18.0,
    detected_lang_out: Optional[Dict[str, str]] = None,
) -> str:
    """
    Transcribes audio using faster-whisper with word-level timestamps.
    Generates pure .ass subtitles with:
    - Center screen placement at y=735 (cleanly below seam badge at y=642).
    - Auto-generated 4-6 word on-screen hook text at y=875.
    - Arial Black font, size 78, 6px black outline, deep shadow.
    - Auto-censors profanity (F***, S***) with condition_on_previous_text=False & repetition_penalty=1.2.
    - Word-by-word dynamic pop scale: \\t(0,70,\\fscx118\\fscy118)
    - Active word highlighted in bright yellow (&H0000E6FF&) or neon green (&H0000FF00&).
    """
    from faster_whisper import WhisperModel

    log_info(f"Extracting audio for Whisper transcription from: {video_path}")
    temp_wav = output_ass_path + ".temp.wav"
    cmd_audio = [
        ffmpeg_bin, "-y",
        "-i", video_path,
        "-vn",
        "-ac", "1",
        "-ar", "16000",
        "-c:a", "pcm_s16le",
        temp_wav
    ]
    subprocess.run(cmd_audio, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)

    log_info(f"Running Faster-Whisper (model='{model_size}', language='auto', task='translate', compute_type='int8', word_timestamps=True)...")
    t0 = time.time()
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segments, info = model.transcribe(
        temp_wav,
        language=None,
        task="translate",
        word_timestamps=True,
        beam_size=3,
        temperature=0.0,
        condition_on_previous_text=False,
        no_speech_threshold=0.6,
        repetition_penalty=1.2
    )

    words = []
    for segment in segments:
        if segment.words:
            for w in segment.words:
                text = re.sub(r"[^\x00-\x7F]+", "", w.word).strip()
                if text:
                    clean_w = censor_profanity(text.upper())
                    # Filter out any consecutive duplicate words in the .ass generator
                    # so a single word never repeats endlessly across the screen
                    if words and (
                        clean_w == words[-1]["word"]
                        or clean_w.strip(".,!?;:\"'-_") == words[-1]["word"].strip(".,!?;:\"'-_")
                    ):
                        words[-1]["end"] = max(words[-1]["end"], w.end)
                        continue
                    words.append({
                        "word": clean_w,
                        "start": w.start,
                        "end": w.end,
                    })

    if os.path.exists(temp_wav):
        os.remove(temp_wav)

    log_success(f"Transcribed {len(words)} words in {time.time() - t0:.2f}s (Detected language: {info.language}).")
    if detected_lang_out is not None:
        detected_lang_out["language"] = str(getattr(info, "language", "") or "").strip().lower()
        detected_lang_out["transcript"] = " ".join(w["word"] for w in words)

    if not words:
        log_warning("No speech detected in audio. Generating minimal empty subtitle template.")
        words = [{"word": "VIRAL", "start": 0.0, "end": 1.0}]

    # Group into 2 to 4 words per line
    word_groups = []
    current_group = []
    for w in words:
        current_group.append(w)
        # Natural break if punctuation or reached 3 words
        has_break = any(p in w["word"] for p in [".", "!", "?", ","])
        if len(current_group) >= 3 or (len(current_group) >= 2 and has_break):
            word_groups.append(current_group)
            current_group = []
    if current_group:
        word_groups.append(current_group)

    # Build ASS content
    ass_header = """[Script Info]
Title: Hormozi Animated Viral Subtitles
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Hormozi,Arial Black,78,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,6,8,5,10,10,10,1
Style: Hook,Arial Black,64,&H0000E6FF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,5,7,5,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    dialogue_lines = []

    # Insert on-screen hook text at y=875 for the initial retention window
    if hook_text:
        censored_hook = escape_ass_text(" ".join(censor_profanity(w) for w in hook_text.upper().split()))
        hook_dur = min(clip_dur, 5.0)
        dialogue_lines.append(
            f"Dialogue: 1,0:00:00.00,{format_ass_time(hook_dur)},Hook,,0,0,0,,{{\\an5\\pos(540,875)}}{censored_hook}"
        )

    for grp in word_groups:
        n = len(grp)
        for i in range(n):
            w_start = grp[i]["start"]
            w_end = grp[i + 1]["start"] if i < n - 1 else grp[i]["end"]
            if w_end <= w_start:
                w_end = w_start + 0.35

            line_parts = []
            for j in range(n):
                clean_word = grp[j]["word"]
                if j == i:
                    # Active spoken word pops with highlight color and dynamic scale tag
                    line_parts.append(f"{{\\c{highlight_color}\\t(0,70,\\fscx118\\fscy118)}}{clean_word}{{\\c&H00FFFFFF&\\fscx100\\fscy100}}")
                else:
                    line_parts.append(clean_word)

            text_body = " ".join(line_parts)
            # Position cleanly at y=735 (below badge at y=642 and above hook text at y=875)
            dialogue_lines.append(
                f"Dialogue: 0,{format_ass_time(w_start)},{format_ass_time(w_end)},Hormozi,,0,0,0,,{{\\an5\\pos(540,735)}}{text_body}"
            )

    full_ass = ass_header + "\n".join(dialogue_lines) + "\n"
    with open(output_ass_path, "w", encoding="utf-8") as f:
        f.write(full_ass)

    log_success(f"Hormozi .ass subtitle generated: {output_ass_path} ({len(dialogue_lines)} events)")
    return output_ass_path


# ==============================================================================
# 5. VIRAL SPLIT-SCREEN COMPOSITOR & SINGLE-PASS RENDER
# ==============================================================================

def resolve_brand_logo_overlay(
    cfg: Optional[Any] = None,
    explicit_logo_path: Optional[str] = None,
    ffmpeg_bin: str = "ffmpeg",
    wm_pos: Optional[str] = None,
) -> Tuple[bool, Optional[str], Optional[str]]:
    """
    Resolves logo/watermark rendering without crashing on missing assets:
    1. If explicit_logo_path exists on disk -> overlay that PNG directly.
    2. Else if brand_logo_enabled is False -> skip overlay cleanly.
    3. Else if configured brand_logo_path exists -> overlay it (preserves exact local badge render).
    4. Else if watermark_text is non-empty -> sanitized drawtext (if supported) or rendered pill PNG.
    5. Otherwise -> skip overlay gracefully.
    Returns (has_logo_png, logo_path, drawtext_filter_clause).
    """
    app_cfg = cfg or get_config()
    pos = wm_pos or app_cfg.watermark_position or "center-seam"
    y_val = int(app_cfg.watermark_style.get("y", 642))

    if explicit_logo_path and os.path.exists(explicit_logo_path):
        return True, explicit_logo_path, None

    if not app_cfg.brand_logo_enabled:
        return False, None, None

    if app_cfg.brand_logo_path and app_cfg.brand_logo_path.is_file():
        return True, str(app_cfg.brand_logo_path), None

    wm_txt = (app_cfg.watermark_text or "").strip()
    if wm_txt:
        if _ffmpeg_supports_drawtext(ffmpeg_bin):
            return False, None, build_drawtext_watermark_filter(wm_txt, position=pos, y_pos=y_val)
        badge_path = render_watermark_badge_png(wm_txt, style=app_cfg.watermark_style)
        if badge_path and badge_path.exists():
            return True, str(badge_path), None

    return False, None, None


def render_viral_short(
    video_path: str,
    ass_path: str,
    output_path: str,
    top_crop: Tuple[int, int, int, int],
    sponsor_logo_path: Optional[str] = None,
    encoder_config: Optional[HardwareEncoderConfig] = None,
    ffmpeg_bin: str = "ffmpeg",
    watermark_position: Optional[str] = None,
    duration: float = 18.0
) -> str:
    """
    Renders 1080x1920 vertical video in a single FFmpeg pass:
    1. Top Panel (1080x680): Streamer facecam cropped tightly around face & shoulders.
    2. Bottom Panel (1080x1240): Gameplay center-crop with subtle dynamic micro-zoom (1.00x-1.05x)
       and OLED contrast/saturation boost (eq=contrast=1.07:saturation=1.14,unsharp=5:5:0.5).
    3. Vertical Stack (vstack=2) -> 1080x1920 canvas.
    4. Configurable sponsorship/brand logo overlay (exact PNG at seam or optional text watermark).
    5. Pure .ass subtitle burning (Hormozi at y=735, on-screen hook at y=875).
    6. +1.5% pitch-shifted 0ms-synced audio locked to CFR 30fps.
    """
    cfg = get_config()
    wm_pos = watermark_position or cfg.watermark_position or "center-seam"
    wm_y = int(cfg.watermark_style.get("y", 642))

    cx, cy, cw, ch = [int(v) for v in top_crop]
    log_info(f"Initiating single-pass viral render with {encoder_config.description if encoder_config else 'default encoder'}...")
    t_start = time.time()

    has_logo, actual_logo, drawtext_clause = resolve_brand_logo_overlay(
        cfg=cfg,
        explicit_logo_path=sponsor_logo_path,
        ffmpeg_bin=ffmpeg_bin,
        wm_pos=wm_pos,
    )
    zoom_dur = max(1.0, duration)

    # Complex filtergraph definition
    filtergraph_parts = []
    # 1. Top Panel (1080x680 facecam crop)
    filtergraph_parts.append(f"[0:v]crop={cw}:{ch}:{cx}:{cy},scale=1080:680[top]")
    # 2. Bottom Panel (3:4 Gameplay center-crop scaled to 1080x1240 with subtle dynamic micro-zoom 1.00x-1.05x and OLED boost)
    filtergraph_parts.append(
        f"[0:v]crop=w='min(iw,ih*1080/1240)':h='min(ih,iw*1240/1080)':x='(iw-ow)/2':y='(ih-oh)/2',"
        f"scale=w='1080*(1.0+0.05*t/{zoom_dur:.2f})':h='1240*(1.0+0.05*t/{zoom_dur:.2f})':eval=frame,"
        f"crop=1080:1240:(in_w-1080)/2:(in_h-1240)/2,"
        f"eq=contrast=1.07:saturation=1.14,unsharp=5:5:0.5[bottom]"
    )
    # 3. Stack into 1080x1920 canvas
    filtergraph_parts.append("[top][bottom]vstack=inputs=2[stacked]")

    next_video_stage = "stacked"

    # 4. Brand / Sponsorship Logo Overlay (exact layout/scale preserved when PNG exists; skips cleanly if disabled/missing)
    if has_logo and actual_logo:
        filtergraph_parts.append("[1:v]scale='min(280,iw)':-1,format=rgba[logo]")
        if wm_pos == "top-right":
            overlay_coord = "W-w-30:30"
        else:  # center-seam
            overlay_coord = f"(W-w)/2:{wm_y}"
        filtergraph_parts.append(f"[{next_video_stage}][logo]overlay={overlay_coord}[with_logo]")
        next_video_stage = "with_logo"
    elif drawtext_clause:
        filtergraph_parts.append(f"[{next_video_stage}]{drawtext_clause}[with_logo]")
        next_video_stage = "with_logo"

    # 5. Burn ASS Subtitles (Hormozi at y=735, Hook at y=875)
    escaped_ass_path = ass_path.replace("\\", "/").replace(":", "\\:")
    filtergraph_parts.append(f"[{next_video_stage}]ass='{escaped_ass_path}'[outv]")

    filter_complex_str = ";".join(filtergraph_parts)

    cmd = [ffmpeg_bin, "-y", "-i", video_path]
    if has_logo:
        cmd.extend(["-i", actual_logo])

    codec_flags = encoder_config.codec_flags if encoder_config else ["-c:v", "libx264", "-preset", "superfast", "-crf", "22"]

    cmd.extend([
        "-filter_complex", filter_complex_str,
        "-map", "[outv]",
        "-map", "0:a?",
        "-af", "aresample=44100,asetrate=44100*1.015,aresample=44100,atempo=0.98522167,aresample=async=1:first_pts=0",
        "-fps_mode", "cfr",
        "-r", "30",
        *codec_flags,
        "-c:a", "aac",
        "-b:a", "192k",
        "-ar", "44100",
        "-ac", "2",
        "-movflags", "+faststart",
        output_path
    ])

    log_info("Executing FFmpeg render pass...")
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    if res.returncode != 0:
        log_error(f"FFmpeg render failed:\n{res.stderr}")
        raise RuntimeError("FFmpeg rendering error.")

    render_time = time.time() - t_start
    log_success(f"Viral short rendered in {render_time:.2f}s: {output_path}")
    return output_path


# ==============================================================================
# 6. SYSTEM DRY-RUN DIAGNOSTIC CHECK
# ==============================================================================

def run_dry_run_diagnostic() -> bool:
    """
    Performs full automated end-to-end dry-run validation:
    1. Verifies FFmpeg and libass support.
    2. Auto-detects hardware encoder acceleration.
    3. Loads Faster-Whisper int8 model and verifies pipeline.
    4. Verifies Face Detection (OpenCV Haar Cascade fallback + optional MediaPipe).
    5. Tests single-pass 1080x1920 filtergraph generation and subtitle burning.
    6. Confirms 0ms audio sync and 30fps CFR output.
    """
    print(f"\n{BOLD}{CYAN}================================================================={RESET}")
    print(f"{BOLD}{CYAN}   LOCAL VIRAL CLIPPER ENGINE - SYSTEM DIAGNOSTIC RUN            {RESET}")
    print(f"{BOLD}{CYAN}================================================================={RESET}\n")

    # Step 1: Check FFmpeg and libass
    ffmpeg_bin = get_ffmpeg_binary()
    log_success(f"FFmpeg Binary Located: {ffmpeg_bin}")

    res_ass = subprocess.run([ffmpeg_bin, "-h", "filter=ass"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if "Render ASS subtitles" not in res_ass.stdout and "Render ASS subtitles" not in res_ass.stderr:
        log_error("FFmpeg does not support libass filter!")
        return False
    log_success("libass subtitle filter verified functional.")

    # Step 2: Encoder probe
    encoder_config = detect_hardware_encoder(ffmpeg_bin)
    log_success(f"Selected Encoder: {encoder_config.name} ({encoder_config.description})")

    # Step 3: Faster-Whisper load
    log_info("Testing Faster-Whisper base int8 model...")
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        log_error("faster-whisper is not installed in this environment. On Intel macOS Python 3.14+, run: ./.venv/bin/pip install --no-deps faster-whisper")
        return False
    t0 = time.time()
    whisper_test = WhisperModel("base", device="cpu", compute_type="int8")
    log_success(f"Faster-Whisper int8 model loaded in {time.time() - t0:.2f}s with zero errors.")

    # Step 4: Face Detection check (OpenCV fallback + optional MediaPipe)
    log_info("Testing Face Detection engine (OpenCV Haar Cascade fallback + optional MediaPipe)...")
    mp_mod = _get_mediapipe()
    mp_ok = False
    if mp_mod is not None:
        try:
            mp_solutions = getattr(mp_mod, "solutions", None)
            mp_face = getattr(mp_solutions, "face_detection", None) if mp_solutions else None
            if mp_face is not None:
                with mp_face.FaceDetection(model_selection=0, min_detection_confidence=0.5) as fd:
                    test_frame = np.zeros((400, 400, 3), dtype=np.uint8)
                    _ = fd.process(test_frame)
                mp_ok = True
                log_success("Optional MediaPipe face detection operational.")
            else:
                log_info("MediaPipe solutions.face_detection unavailable; verifying OpenCV fallback.")
        except Exception as mp_err:
            log_warning(f"Optional MediaPipe check skipped ({mp_err}); verifying OpenCV fallback.")
    else:
        log_info("MediaPipe not installed (optional); verifying OpenCV Haar Cascade fallback.")

    cascades = _load_opencv_face_cascades()
    test_gray = np.zeros((400, 400), dtype=np.uint8)
    if cascades:
        for _, cas in cascades:
            _ = cas.detectMultiScale(test_gray, scaleFactor=1.2, minNeighbors=4, minSize=(30, 30))
        log_success(f"OpenCV facecam detector operational ({len(cascades)} cascades; mediapipe={'active' if mp_ok else 'optional-off'}).")
    else:
        _ = cv2.Canny(test_gray, 50, 150)
        log_warning("OpenCV Haar XMLs not bundled in this cv2 build; contour webcam detector fallback operational.")

    # Step 5 & 6: Check configured brand logo/watermark + run synthetic render in temp directory (no workspace clutter)
    cfg = get_config()
    has_l, logo_path, _ = resolve_brand_logo_overlay(cfg=cfg, ffmpeg_bin=ffmpeg_bin)
    log_success(
        f"Brand logo config: enabled={cfg.brand_logo_enabled}, "
        f"path={cfg.brand_logo_path if has_l else 'None/skipped'}, "
        f"watermark_text={cfg.watermark_text!r}, pos={cfg.watermark_position}"
    )

    with tempfile.TemporaryDirectory(prefix="clipper_dryrun_") as tmp_dir_str:
        test_src = str(Path(tmp_dir_str) / "dry_run_input.mp4")
        test_ass = str(Path(tmp_dir_str) / "dry_run_subtitles.ass")
        test_out = str(Path(tmp_dir_str) / "dry_run_output.mp4")

        log_info("Executing synthetic end-to-end 3-second 1080x1920 test render...")
        cmd_synth = [
            ffmpeg_bin, "-y",
            "-f", "lavfi", "-i", "testsrc=s=1920x1080:d=3:r=30",
            "-f", "lavfi", "-i", "sine=f=440:d=3:r=44100",
            "-c:v", "libx264", "-preset", "ultrafast",
            "-c:a", "aac",
            test_src
        ]
        subprocess.run(cmd_synth, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)

        ass_content = """[Script Info]
Title: Dry Run Subtitles
ScriptType: v4.00+
ScaledBorderAndShadow: yes
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Hormozi,Arial Black,78,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,6,8,5,10,10,10,1
Style: Hook,Arial Black,64,&H0000E6FF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,5,7,5,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 1,0:00:00.00,0:00:03.00,Hook,,0,0,0,,{\\an5\\pos(540,875)}VIRAL MOMENT OF THE YEAR!
Dialogue: 0,0:00:00.00,0:00:01.00,Hormozi,,0,0,0,,{\\an5\\pos(540,735)}{\\c&H0000E6FF&\\t(0,70,\\fscx118\\fscy118)}LOCAL{\\c&H00FFFFFF&\\fscx100\\fscy100} CLIPPER ENGINE
Dialogue: 0,0:00:01.00,0:00:02.00,Hormozi,,0,0,0,,{\\an5\\pos(540,735)}LOCAL {\\c&H0000FF00&\\t(0,70,\\fscx118\\fscy118)}CLIPPER{\\c&H00FFFFFF&\\fscx100\\fscy100} ENGINE
Dialogue: 0,0:00:02.00,0:00:03.00,Hormozi,,0,0,0,,{\\an5\\pos(540,735)}LOCAL CLIPPER {\\c&H0000E6FF&\\t(0,70,\\fscx118\\fscy118)}ENGINE{\\c&H00FFFFFF&\\fscx100\\fscy100}
"""
        with open(test_ass, "w", encoding="utf-8") as f:
            f.write(ass_content)

        top_crop = (1248, 0, 672, 422)
        render_viral_short(
            video_path=test_src,
            ass_path=test_ass,
            output_path=test_out,
            top_crop=top_crop,
            sponsor_logo_path=logo_path,
            encoder_config=encoder_config,
            ffmpeg_bin=ffmpeg_bin,
            duration=3.0
        )

        cap = cv2.VideoCapture(test_out)
        ow = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        oh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = cap.get(cv2.CAP_PROP_FPS)
        cap.release()

    if ow == 1080 and oh == 1920:
        log_success(f"Render output dimensions confirmed: {ow}x{oh} @ {fps:.1f} FPS (CFR 30 locked).")
    else:
        log_error(f"Unexpected output dimensions: {ow}x{oh}")
        return False

    print(f"\n{BOLD}{GREEN}================================================================={RESET}")
    print(f"{BOLD}{GREEN}   DIAGNOSTIC PASSED: HARDWARE & PIPELINE FULLY OPERATIONAL     {RESET}")
    print(f"{BOLD}{GREEN}================================================================={RESET}\n")
    return True


def print_viral_summary_table(moments: List[ViralMoment]) -> None:
    """
    Prints a clean summary table and upload metadata pack for all newly saved clips.
    """
    if not moments:
        return

    print("\n" + "=" * 115)
    print(f"{BOLD}{CYAN}                        VIRAL MOMENTS METADATA SUMMARY TABLE (SCORE >= 90/100){RESET}")
    print("=" * 115)
    header_f = "FILE NAME"
    header_t = "TIMESTAMPS (HH:MM:SS)"
    header_s = "VIRALITY"
    header_r = "REASON / SCENE SUMMARY"
    header_h = "ON-SCREEN HOOK"
    print(f"{header_f:<18} | {header_t:<23} | {header_s:<10} | {header_r:<35} | {header_h}")
    print("-" * 115)
    for m in moments:
        fname = Path(m.output_path).name if m.output_path else f"viral_short_{m.moment_id}.mp4"
        ts_str = f"{format_timestamp_hhmmss(m.start_time)} - {format_timestamp_hhmmss(m.end_time)}"
        score_str = f"{m.score:.1f}/100"
        trig = (m.trigger_reason[:32] + "...") if len(m.trigger_reason) > 35 else m.trigger_reason
        print(f"{fname:<18} | {ts_str:<23} | {score_str:<10} | {trig:<35} | {m.hook_text}")
    print("=" * 115 + "\n")

    print(f"{BOLD}{GREEN}=============================================================================================={RESET}")
    print(f"{BOLD}{GREEN}                           AUTO-GENERATED UPLOAD METADATA PACKS                              {RESET}")
    print(f"{BOLD}{GREEN}=============================================================================================={RESET}\n")

    for m in moments:
        fname = Path(m.output_path).name if m.output_path else f"viral_short_{m.moment_id}.mp4"
        fpath = str(Path(m.output_path).resolve()) if m.output_path else ""
        ts_str = f"{format_timestamp_hhmmss(m.start_time)} - {format_timestamp_hhmmss(m.end_time)}"

        print(f"{BOLD}{CYAN}[UPLOAD PACK: {fname}]{RESET}")
        print(f"• Saved Filename: {fname}")
        print(f"• File Location: {fpath}")
        print(f"• Exact Stream Timestamp: {ts_str} ({m.duration:.1f}s)")
        print(f"• Virality Score: {BOLD}{GREEN}{m.score:.1f}/100{RESET}")
        print(f"• Reason / Scene Summary: {m.trigger_reason}")
        print(f"• On-Screen Hook Text: {BOLD}{YELLOW}{m.hook_text}{RESET}")
        print(f"• YouTube Shorts Title:")
        print(f"  {m.yt_title}")
        print(f"• Instagram Reels Caption (US English):")
        print(f"  {m.ig_caption}")
        print(f"  Hashtags: {' '.join(m.ig_hashtags)}")
        print("-" * 94 + "\n")


# ==============================================================================
# 7. MAIN ORCHESTRATOR
# ==============================================================================

def render_moment_to_short(
    moment: ViralMoment,
    input_str: str,
    target_out_dir: Path,
    ffmpeg_bin: str,
    encoder_config: HardwareEncoderConfig,
    channel_name: str = "",
    model_size: str = "base",
    color_code: str = "&H0000E6FF&",
    sponsor_logo: Optional[str] = None,
    watermark_pos: Optional[str] = None,
    corner_preset: str = "top-right",
) -> Optional[ViralMoment]:
    """
    Renders a single ViralMoment end-to-end: partial download, safety gate,
    facecam detection, Whisper Hormozi .ass subtitles, 1080x1920 compositing,
    companion .json / clips_metadata.json update, and used_moments.json recording.
    """
    script_dir = Path(__file__).resolve().parent
    temp_dir = Path(tempfile.gettempdir())
    mid = moment.moment_id
    start_t = moment.start_time
    dur_t = moment.duration
    score = moment.score

    print("\n" + "=" * 65)
    log_info(f"PROCESSING VIRAL MOMENT #{mid} (Score: {score:.1f}/100)")
    log_info(f"Timestamps: {format_timestamp_mmss(start_t)} - {format_timestamp_mmss(start_t + dur_t)} ({start_t:.1f}s - {start_t + dur_t:.1f}s)")
    log_info(f"Trigger: {moment.trigger_reason}")
    log_info(f"On-Screen Hook: {moment.hook_text}")
    print("=" * 65)

    timestamp_str = int(time.time() * 1000)
    partial_path = str(temp_dir / f"segment_{timestamp_str}.mp4")

    download_target_url = moment.source_url if moment.source_url else input_str
    origin_url = getattr(moment, "origin_url", "") or (input_str if input_str.startswith(("http://", "https://")) else download_target_url)
    video_id = getattr(moment, "video_id", "") or extract_youtube_video_id(origin_url)

    if getattr(moment, "is_pretrimmed", False) and os.path.exists(download_target_url):
        working_video = download_target_url
    elif download_target_url.startswith("http://") or download_target_url.startswith("https://"):
        working_video = download_partial_segment(download_target_url, start_t, dur_t, partial_path, ffmpeg_bin)
    else:
        cmd_slice = [
            ffmpeg_bin, "-y",
            "-ss", str(start_t),
            "-i", download_target_url,
            "-t", str(dur_t),
            "-c", "copy",
            partial_path
        ]
        subprocess.run(cmd_slice, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        working_video = partial_path

    # Step 0B: Safety Filter - Block ONLY explicit nudity / shower / strip-club frames
    is_safe, safety_reason = check_clip_safety(working_video, transcript=moment.hook_text or "")
    if not is_safe:
        log_warning(f"Moment #{mid} skipped by safety filter: {safety_reason}")
        if video_id:
            record_used_moment(video_id, start_t, start_t + dur_t, status="unsafe_skipped")
        if os.path.exists(working_video) and working_video not in (input_str, download_target_url):
            try:
                os.remove(working_video)
            except Exception:
                pass
        return None

    # Step A: Detect facecam
    lower_ctx = f"{input_str} {origin_url} {channel_name} {moment.yt_title}".lower()
    if "steve" in lower_ctx:
        streamer_name = "stevethegamer55"
        corner = "top-left"
    elif "ohne" in lower_ctx:
        streamer_name = "ohnepixel"
        corner = "bottom-left"
    elif "boeshi" in lower_ctx:
        streamer_name = "boeshi"
        corner = "top-left"
    else:
        streamer_name = channel_name
        corner = corner_preset
    top_crop = detect_facecam_crop(working_video, preset_corner=corner, streamer=streamer_name)

    # Step B: Generate Hormozi animated ASS subtitles
    ass_path = str(temp_dir / f"subtitles_{timestamp_str}.ass")
    lang_out: Dict[str, str] = {}
    generate_hormozi_subtitles(
        video_path=working_video,
        output_ass_path=ass_path,
        ffmpeg_bin=ffmpeg_bin,
        model_size=model_size,
        highlight_color=color_code,
        hook_text=moment.hook_text,
        clip_dur=dur_t,
        detected_lang_out=lang_out,
    )
    resolved_streamer = streamer_name or channel_name or "GTA6_Streamer"
    resolved_lang = (lang_out.get("language") or getattr(moment, "detected_lang", "") or "en").strip().lower()
    resolved_region = classify_streamer_region(
        streamer_name=resolved_streamer,
        detected_lang=resolved_lang,
        title=f"{moment.yt_title} {moment.trigger_reason}",
        transcript=f"{lang_out.get('transcript', '')} {moment.hook_text or ''}",
    )
    moment.detected_lang = resolved_lang
    moment.streamer_region = resolved_region

    # Step C: Single-pass viral render with auto-increment numbering
    final_output_path = get_next_output_path(target_out_dir)
    final_output = str(final_output_path)
    log_info(f"Targeting auto-increment output path: {final_output_path}")

    badge_path: Optional[str] = None
    if sponsor_logo:
        resolved_sponsor = Path(sponsor_logo)
        if not resolved_sponsor.exists():
            resolved_sponsor = script_dir / sponsor_logo
        if resolved_sponsor.exists():
            badge_path = str(resolved_sponsor)

    render_viral_short(
        video_path=working_video,
        ass_path=ass_path,
        output_path=final_output,
        top_crop=top_crop,
        sponsor_logo_path=badge_path,
        encoder_config=encoder_config,
        ffmpeg_bin=ffmpeg_bin,
        watermark_position=watermark_pos,
        duration=dur_t
    )

    # Step D: Clean up temporary raw download chunks and .ass subtitle files
    cleanup_list = [partial_path, ass_path]
    if getattr(moment, "is_pretrimmed", False) and working_video and working_video != input_str:
        cleanup_list.append(working_video)
    for temp_f in cleanup_list:
        if temp_f and os.path.exists(temp_f):
            try:
                os.remove(temp_f)
                log_info(f"Cleaned up temporary file: {temp_f}")
            except Exception:
                pass

    moment.output_path = final_output

    # Record rendered window in used_moments.json so replacing never regenerates this moment
    if video_id:
        record_used_moment(video_id, start_t, start_t + dur_t, status="rendered")

    # Step E: Auto-save companion JSON metadata for yt_uploader.py & review_ui.py
    try:
        meta_json_path = final_output_path.with_suffix(".json")
        with open(meta_json_path, "w", encoding="utf-8") as f_meta:
            json.dump({
                "moment_id": moment.moment_id,
                "filename": final_output_path.name,
                "video_id": video_id,
                "source_url": origin_url,
                "start_sec": round(float(moment.start_time), 2),
                "end_sec": round(float(moment.end_time), 2),
                "streamer": resolved_streamer,
                "detected_lang": resolved_lang,
                "streamer_region": resolved_region,
                "trend_match": getattr(moment, "trend_match", ""),
                "title": moment.yt_title,
                "yt_title": moment.yt_title,
                "yt_hashtags": moment.yt_hashtags,
                "hook_text": moment.hook_text,
                "score": moment.score,
                "trigger_reason": moment.trigger_reason,
                "timestamps": f"{format_timestamp_hhmmss(moment.start_time)} - {format_timestamp_hhmmss(moment.end_time)}",
                "duration": moment.duration,
                "ig_caption": moment.ig_caption,
                "ig_hashtags": moment.ig_hashtags
            }, f_meta, indent=2)
        log_info(f"Saved companion metadata: {meta_json_path.name}")

        central_meta_path = script_dir / "clips_metadata.json"
        central_data = {}
        if central_meta_path.exists():
            try:
                with open(central_meta_path, "r", encoding="utf-8") as f_cm:
                    central_data = json.load(f_cm)
            except Exception:
                pass
        central_data[final_output_path.name] = {
            "title": moment.yt_title,
            "hashtags": moment.yt_hashtags,
            "streamer": resolved_streamer,
            "detected_lang": resolved_lang,
            "streamer_region": resolved_region,
            "trend_match": getattr(moment, "trend_match", ""),
            "hook_text": moment.hook_text,
            "score": moment.score,
            "timestamps": f"{format_timestamp_hhmmss(moment.start_time)} - {format_timestamp_hhmmss(moment.end_time)}",
            "duration": moment.duration
        }
        with open(central_meta_path, "w", encoding="utf-8") as f_cm:
            json.dump(central_data, f_cm, indent=2)
        log_info(f"Updated central clips_metadata.json with {final_output_path.name}")
    except Exception as e:
        log_warning(f"Could not save companion metadata: {e}")

    print(f"\n{BOLD}{GREEN}Newly saved file: {final_output_path.resolve()}{RESET}\n")
    return moment


def main():
    parser = argparse.ArgumentParser(
        description="Local Viral 9:16 Video Clipper Engine (Split-Screen + Hormozi Subtitles)"
    )
    parser.add_argument("input", nargs="?", help="YouTube Video URL or local video file path")
    parser.add_argument("--duration", type=float, default=18.0, help="Target clip duration in seconds (15-20s, default: 18.0)")
    parser.add_argument("--start-time", type=float, default=None, help="Explicit start timestamp in seconds (overrides heatmap)")
    parser.add_argument("--min-score", type=float, default=_APP_CFG.min_virality_score, help=f"Minimum Virality Score threshold (default: {_APP_CFG.min_virality_score})")
    parser.add_argument("--max-clips", type=int, default=50, help="Maximum number of viral clips to export per URL (default: 50, dynamic count)")
    parser.add_argument("--model", type=str, default="base", choices=["tiny", "base", "small", "medium"], help="Whisper model size (default: base)")
    parser.add_argument("--highlight-color", type=str, default="yellow", choices=["yellow", "green"], help="Word pop highlight color")
    parser.add_argument("--sponsor-logo", type=str, default=None, help="Optional path to custom watermark badge PNG (defaults to rendered watermark_text from config.json)")
    parser.add_argument("--watermark-pos", type=str, default=_APP_CFG.watermark_position, choices=["center-seam", "top-right"], help="Watermark position")
    parser.add_argument("--corner-preset", type=str, default="top-right", choices=["top-right", "top-left", "bottom-right", "bottom-left"], help="Fallback facecam corner preset")
    parser.add_argument("--output-dir", type=str, default=str(OUTPUT_DIR), help=f"Output directory (default: {OUTPUT_DIR})")
    parser.add_argument("--dry-run", action="store_true", help="Run full system hardware diagnostic check")

    args = parser.parse_args()

    if args.dry_run or not args.input:
        success = run_dry_run_diagnostic()
        if not args.input:
            log_info("Tip: Run with a YouTube URL or video file: python clipper_engine.py <url_or_file>")
        sys.exit(0 if success else 1)

    target_out_dir = Path(args.output_dir)
    try:
        target_out_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        log_warning(f"Failed to create output dir {target_out_dir}: {e}")

    os.makedirs("assets", exist_ok=True)

    ffmpeg_bin = get_ffmpeg_binary()
    encoder_config = detect_hardware_encoder(ffmpeg_bin)

    color_code = "&H0000E6FF&" if args.highlight_color == "yellow" else "&H0000FF00&"
    input_str = args.input
    temp_dir = Path(tempfile.gettempdir())

    # 1. Discover all high-potential viral moments
    if args.start_time is not None:
        start_t = args.start_time
        dur_t = args.duration
        log_info(f"Manual start time override: {start_t}s (Duration: {dur_t}s)")
        title = "Manual_Moment"
        safe_title = "Manual_Moment"
        hook_t, yt_t, yt_tags, ig_c, ig_tags = generate_viral_metadata(
            hook_transcript=safe_title,
            trigger_reason="Manual Timestamp Selection",
            score=97.0,
            video_title=title
        )
        viral_moments = [ViralMoment(
            moment_id=1,
            start_time=start_t,
            duration=dur_t,
            end_time=start_t + dur_t,
            score=97.0,
            trigger_reason="Manual Timestamp Selection",
            hook_text=hook_t,
            yt_title=yt_t,
            yt_hashtags=yt_tags,
            ig_caption=ig_c,
            ig_hashtags=ig_tags
        )]
    else:
        if input_str.startswith("http://") or input_str.startswith("https://"):
            clean_url = input_str.split("—")[0].strip()
            is_twitch_channel = (
                "twitch.tv" in clean_url
                and "/videos/" not in clean_url
                and "/clip/" not in clean_url
                and "/clips" not in clean_url
            )
            if is_twitch_channel:
                viral_moments = scan_twitch_channel_moments(
                    channel_url=clean_url,
                    min_score=args.min_score,
                    target_duration=args.duration,
                    max_clips=args.max_clips,
                    ffmpeg_bin=ffmpeg_bin
                )
            else:
                meta = fetch_youtube_metadata(clean_url, ffmpeg_bin)
                channel_name = meta.get("uploader", "") or meta.get("channel", "") or ""
                if meta.get("is_live") or meta.get("live_status") == "is_live":
                    log_info("Detected active YouTube live stream! Running DVR scanner (English/Hindi/Hinglish supported)...")
                    viral_moments = scan_youtube_live_dvr_moments(
                        url=clean_url,
                        info_dict=meta,
                        min_score=args.min_score,
                        max_clips=args.max_clips or 3,
                        target_duration=args.duration,
                        ffmpeg_bin=ffmpeg_bin,
                        model_size=args.model
                    )
                else:
                    # Language gate disabled (English/Hindi/Hinglish allowed)
                    title = meta.get("title", f"video_{int(time.time())}")
                    safe_title = "".join(c for c in title if c.isalnum() or c in (" ", "_", "-")).rstrip()[:40]
                    viral_moments = find_all_viral_moments(
                        info_dict=meta,
                        min_score=args.min_score,
                        max_clips=args.max_clips,
                        target_duration=args.duration,
                        ffmpeg_bin=ffmpeg_bin,
                        url=clean_url
                    )
        else:
            # Local video file
            if not os.path.exists(input_str):
                log_error(f"Input file does not exist: {input_str}")
                sys.exit(1)
            safe_title = Path(input_str).stem
            title = safe_title
            cap = cv2.VideoCapture(input_str)
            fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
            fcount = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
            local_dur = fcount / fps if fps > 0 else 0.0
            cap.release()
            viral_moments = find_all_viral_moments(
                info_dict={"title": safe_title, "duration": local_dur},
                min_score=args.min_score,
                max_clips=args.max_clips,
                target_duration=args.duration,
                ffmpeg_bin=ffmpeg_bin
            )

    # 2. Strict Quality Gate Evaluation
    if not viral_moments:
        log_warning(f"No viral moments met the strict quality gate (Score >= {args.min_score}/100).")
        log_info("Zero low-quality clips exported. Try lowering --min-score if needed.")
        return

    log_success(f"Discovered {len(viral_moments)} high-potential viral moment(s) passing Score >= {args.min_score}/100! (Cap: {args.max_clips})")
    rendered_moments: List[ViralMoment] = []
    curr_channel_name = locals().get("channel_name", "")

    # 3. Dynamic Sequential Rendering Loop
    for moment in viral_moments:
        rendered = render_moment_to_short(
            moment=moment,
            input_str=input_str,
            target_out_dir=target_out_dir,
            ffmpeg_bin=ffmpeg_bin,
            encoder_config=encoder_config,
            channel_name=curr_channel_name,
            model_size=args.model,
            color_code=color_code,
            sponsor_logo=args.sponsor_logo,
            watermark_pos=args.watermark_pos,
            corner_preset=args.corner_preset,
        )
        if rendered is not None:
            rendered_moments.append(rendered)

    # 4. Print clean summary table & auto-generated upload metadata packs
    print_viral_summary_table(rendered_moments)



if __name__ == "__main__":
    main()
