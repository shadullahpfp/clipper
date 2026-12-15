#!/usr/bin/env python3
"""
daily_autopilot.py — Terminal-Invoked 24h->48h Viral Shorts Autopilot.

Rules & Guardrails:
1. Terminal-only execution (background LaunchAgent spam timers disabled).
2. Evaluates strict 24h->48h adaptive gate via `performance_gate.py` at startup
   (WAIT_24H and VIRAL_HOLD_48H exit cleanly without generating or uploading).
3. Generates 1 elite 90+ Short into configured `output_dir` plus backup clips
   strictly isolated in `<output_dir>/backups/` (never visible to yt_uploader).
4. Computes audience-aware publish slot AFTER clip generation/selection:
   - Indian / Hindi streamers (`region == "IN"`): Daytime IST (configured `in_slots`).
   - English / Global streamers (`region == "EN"`): Late Night configured `en_slots` window.
   Always strictly >= max(now + lead, last_published_at + 24h).
5. Always invokes `yt_uploader.py --bg-silent --only-file <filename> --max-uploads 1`.
"""

import argparse
import fcntl
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import clipper_engine as ce
import performance_gate as pg
import stream_finder as sf
from config_loader import get_config

_APP_CFG = get_config()
CHANNEL_NAME = _APP_CFG.channel_name

BASE_DIR = Path(__file__).resolve().parent
VENV_PYTHON = BASE_DIR / ".venv" / "bin" / "python"
LOGS_DIR = BASE_DIR / "logs"
LOG_FILE = LOGS_DIR / "autopilot.log"
LOCK_FILE = BASE_DIR / "autopilot.lock"
UPLOAD_LOCK_FILE = BASE_DIR / "upload.lock"
STATE_FILE = BASE_DIR / "autopilot_state.json"
PENDING_REVIEW_FILE = BASE_DIR / "pending_review.json"
UPLOADED_LOG_FILE = BASE_DIR / "uploaded_log.json"
BACKUPS_DIR = _APP_CFG.backups_dir
REVIEW_UI_SCRIPT = BASE_DIR / "review_ui.py"
YT_UPLOADER_SCRIPT = BASE_DIR / "yt_uploader.py"

IST = _APP_CFG.tz

CLIPS_PER_BATCH = 1
BACKUP_CLIPS = _APP_CFG.backup_clips_count


class TeeLogger:
    """Writes log lines to both stdout and logs/autopilot.log."""

    def __init__(self, log_path: Path = LOG_FILE):
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._ansi_re = re.compile(r"\x1b\[[0-9;]*m")

    def log(self, msg: str, level: str = "INFO") -> None:
        ts = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        clean_msg = self._ansi_re.sub("", str(msg))
        line = f"[{ts}] [{level}] {clean_msg}"
        print(line, flush=True)
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


logger = TeeLogger()


def _python_bin() -> str:
    return str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable


def _clean_ansi(s: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", s)


def acquire_lock(lock_path: Path = LOCK_FILE):
    """Acquires non-blocking exclusive flock on autopilot.lock; exits gracefully if already locked."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fp = open(lock_path, "w", encoding="utf-8")
    try:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fp.close()
        return None
    fp.write(f"{os.getpid()}\n")
    fp.flush()
    return fp


def release_lock(fp) -> None:
    if fp is None:
        return
    try:
        fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        fp.close()
    except Exception:
        pass


def wait_for_wifi_connection(max_wait_seconds: int = 90) -> bool:
    """Waits up to max_wait_seconds for network/YouTube reachability."""
    deadline = time.time() + max_wait_seconds
    attempt = 0
    while True:
        for host, port in [("www.youtube.com", 443), ("1.1.1.1", 53)]:
            try:
                with socket.create_connection((host, port), timeout=3.0):
                    if attempt > 0:
                        logger.log(f"Network connection ready via {host}:{port}.")
                    return True
            except OSError:
                continue
        if time.time() >= deadline:
            logger.log(f"Timed out after {max_wait_seconds}s waiting for Wi-Fi / internet.", "ERROR")
            return False
        if attempt == 0:
            logger.log(f"Waiting up to {max_wait_seconds}s for Wi-Fi / internet connection...")
        attempt += 1
        time.sleep(5)


def load_autopilot_state(path: Path = STATE_FILE) -> Dict[str, Any]:
    if not path.exists():
        return {"scheduled_batches": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"scheduled_batches": []}
    except Exception:
        return {"scheduled_batches": []}


def save_autopilot_state(state: Dict[str, Any], path: Path = STATE_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(path)


def compute_region_schedule_slot(
    streamer_region: str,
    last_published: Optional[datetime],
    now_ist: Optional[datetime] = None,
) -> Tuple[str, str]:
    """
    Computes the earliest valid publish slot in IST strictly satisfying BOTH:
    - Cooldown: >= last_published + 24 hours (if last_published is known)
    - Lead time & audience region window:
      * Region 'IN' (Indian/Hindi): Daytime IST -> 13:30 IST (preferred) or 17:30 IST,
        requiring >= now_ist + 30 min. Never schedules in 1-2 AM IST.
      * Region 'EN' (English/Global): Late Night 1:00-2:00 AM IST -> default 01:30 IST
        (or 01:15-01:55 IST in 5-min steps when inside 1-2 AM and >= now_ist + 25 min,
        or >= last_published + 24h inside that hour). Never schedules in Indian afternoon.
    Returns (slot_str "YYYY-MM-DD HH:MM", display_str "YYYY-MM-DD HH:MM AM/PM IST").
    """
    cfg = get_config()
    now = (now_ist or datetime.now(IST)).astimezone(IST)
    region = (streamer_region or "EN").strip().upper()
    cooldown_floor = (last_published.astimezone(IST) + timedelta(hours=cfg.gate_min_hours)) if last_published else now
    in_slots = cfg.in_slots or [(13, 30), (17, 30)]
    en_cfg = cfg.en_slots or {}
    en_start_hr = int(en_cfg.get("window_start_hour", 1))
    en_end_hr = int(en_cfg.get("window_end_hour", 2))
    def_t_parts = str(en_cfg.get("default_time", "01:30")).split(":")
    en_def_hr, en_def_mn = int(def_t_parts[0]), int(def_t_parts[1])
    en_min_m = int(en_cfg.get("min_minute", 15))
    en_max_m = int(en_cfg.get("max_minute", 55))
    en_step_m = max(1, int(en_cfg.get("step_minutes", 5)))

    for day_offset in range(0, 10):
        cand_date = now.date() + timedelta(days=day_offset)

        if region == "IN":
            min_lead = now + timedelta(minutes=30)
            floor_dt = max(min_lead, cooldown_floor)
            for hr, mn in in_slots:
                cand_dt = datetime(cand_date.year, cand_date.month, cand_date.day, hr, mn, tzinfo=IST)
                if cand_dt >= floor_dt:
                    return cand_dt.strftime("%Y-%m-%d %H:%M"), cand_dt.strftime("%Y-%m-%d %I:%M %p IST")
        else:
            in_late_night_window = (now.date() == cand_date) and (en_start_hr <= now.hour < en_end_hr)
            min_lead = now + timedelta(minutes=25 if in_late_night_window else 30)
            floor_dt = max(min_lead, cooldown_floor)

            default_dt = datetime(cand_date.year, cand_date.month, cand_date.day, en_def_hr, en_def_mn, tzinfo=IST)
            if default_dt >= floor_dt:
                return default_dt.strftime("%Y-%m-%d %H:%M"), default_dt.strftime("%Y-%m-%d %I:%M %p IST")

            for mn in range(en_min_m, en_max_m + 1, en_step_m):
                cand_dt = datetime(cand_date.year, cand_date.month, cand_date.day, en_start_hr, mn, tzinfo=IST)
                if cand_dt >= floor_dt:
                    return cand_dt.strftime("%Y-%m-%d %H:%M"), cand_dt.strftime("%Y-%m-%d %I:%M %p IST")

    # Fallback (unreachable in normal 24h cycle)
    fallback = max(now + timedelta(hours=1), cooldown_floor)
    return fallback.strftime("%Y-%m-%d %H:%M"), fallback.strftime("%Y-%m-%d %I:%M %p IST")


def _update_companion_clip_metadata(clip_entry: Dict[str, Any]) -> None:
    """Persists streamer_region, detected_lang, and computed schedule_slot into companion .json."""
    jp_raw = clip_entry.get("json_path")
    if not jp_raw and clip_entry.get("file_path"):
        jp_raw = str(Path(clip_entry["file_path"]).with_suffix(".json"))
    if not jp_raw:
        return
    jp = Path(jp_raw)
    if not jp.exists():
        return
    try:
        sc = json.loads(jp.read_text(encoding="utf-8"))
        for k in ("streamer_region", "detected_lang", "schedule_slot", "schedule_display", "trend_match"):
            if k in clip_entry and clip_entry[k] is not None:
                sc[k] = clip_entry[k]
        jp.write_text(json.dumps(sc, indent=2), encoding="utf-8")
    except Exception:
        pass


def move_clip_files_to_dir(clip_entry: Dict[str, Any], target_dir: Path) -> Dict[str, Any]:
    """Moves clip .mp4 and companion .json into target_dir and updates paths in clip_entry."""
    target_dir.mkdir(parents=True, exist_ok=True)
    updated = dict(clip_entry)
    for key in ("file_path", "json_path"):
        raw = updated.get(key)
        if not raw:
            continue
        src = Path(raw)
        if not src.exists():
            continue
        if src.parent.resolve() == target_dir.resolve():
            continue
        dst = target_dir / src.name
        if dst.exists():
            dst = target_dir / f"{src.stem}_{int(time.time())}{src.suffix}"
        shutil.move(str(src), str(dst))
        updated[key] = str(dst.resolve())
        if key == "file_path":
            updated["filename"] = dst.name
    return updated


def cleanup_unused_backups(
    backup_clips: List[Dict[str, Any]],
    uploaded_log_path: Path = UPLOADED_LOG_FILE,
) -> None:
    """
    Moves unused backup .mp4/.json files cleanly into the configured backups directory
    and records them as ignored_backup in uploaded_log.json + removes from clips_metadata.json.
    """
    if not backup_clips:
        return

    log_data: Dict[str, Any] = {"uploaded_clips": {}, "last_scheduled_iso": None}
    if uploaded_log_path.exists():
        try:
            log_data = json.loads(uploaded_log_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    uploaded_map = log_data.setdefault("uploaded_clips", {})

    central_meta_path = BASE_DIR / "clips_metadata.json"
    central_meta: Dict[str, Any] = {}
    if central_meta_path.exists():
        try:
            central_meta = json.loads(central_meta_path.read_text(encoding="utf-8"))
        except Exception:
            central_meta = {}

    now_iso = datetime.now(IST).isoformat()
    for b in backup_clips:
        moved = move_clip_files_to_dir(b, BACKUPS_DIR)
        fname = moved.get("filename") or b.get("filename")
        if fname:
            if fname not in uploaded_map:
                uploaded_map[fname] = {
                    "filename": fname,
                    "filepath": moved.get("file_path", ""),
                    "status": "ignored_backup",
                    "reason": "Unused backup clip moved to backups/ after approved Short scheduled",
                    "logged_at": now_iso,
                }
            if isinstance(central_meta, dict) and fname in central_meta:
                del central_meta[fname]

    try:
        tmp = uploaded_log_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(log_data, indent=2), encoding="utf-8")
        tmp.replace(uploaded_log_path)
    except Exception:
        pass
    if isinstance(central_meta, dict) and central_meta_path.exists():
        try:
            central_meta_path.write_text(json.dumps(central_meta, indent=2), encoding="utf-8")
        except Exception:
            pass


def send_macos_notification(title: str, message: str) -> None:
    """Sends a macOS notification banner using osascript."""
    safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
    safe_msg = message.replace("\\", "\\\\").replace('"', '\\"')
    script = f'display notification "{safe_msg}" with title "{safe_title}" sound name "Glass"'
    try:
        subprocess.run(["osascript", "-e", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=15)
    except Exception as e:
        logger.log(f"Notification note: {e}", "WARNING")


def prompt_interactive_dialog(target_slot_display: str, region: str) -> str:
    """
    Displays interactive macOS dialog with buttons {"Later", "Schedule Short", "Review Clip"}
    (10-minute timeout). Returns "Review Clip", "Schedule Short", or "Later".
    """
    region_lbl = "India Daytime" if region == "IN" else "Global Late Night"
    msg = f"1 Elite Short ({region_lbl}) ready for {target_slot_display}."
    safe_msg = msg.replace("\\", "\\\\").replace('"', '\\"')
    safe_title = f"{get_config().channel_name} Autopilot".replace("\\", "\\\\").replace('"', '\\"')
    apple_script = (
        'tell application "System Events"\n'
        '    activate\n'
        f'    set res to display dialog "{safe_msg}" '
        f'with title "{safe_title}" '
        'buttons {"Later", "Schedule Short", "Review Clip"} '
        'default button "Review Clip" '
        'giving up after 600\n'
        '    if gave up of res then return "Later"\n'
        '    return button returned of res\n'
        'end tell'
    )
    try:
        proc = subprocess.run(
            ["osascript", "-e", apple_script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=620,
        )
        choice = (proc.stdout or "").strip()
        if choice in {"Review Clip", "Schedule Short", "Later"}:
            return choice
        if proc.returncode != 0:
            logger.log(f"osascript dialog returned {proc.returncode}: {proc.stderr.strip()}", "WARNING")
    except Exception as e:
        logger.log(f"Dialog warning (defaulting to Later): {e}", "WARNING")
    return "Later"


def harvest_fresh_clips(
    target_count: int = 1,
    preferred_urls: Optional[List[str]] = None,
    min_score: float = 90.0,
    output_dir: Path = ce.OUTPUT_DIR,
    model_size: str = "base",
    backup_count: int = BACKUP_CLIPS,
) -> List[Dict[str, Any]]:
    """
    Finds and renders up to `target_count + backup_count` fresh 90+ vertical clips.
    The primary clip(s) stay in `output_dir`, and any extra backup swaps are
    immediately isolated in `output_dir / 'backups'` so `yt_uploader.py` never sees them.
    """
    ffmpeg_bin = ce.get_ffmpeg_binary()
    encoder_config = ce.detect_hardware_encoder(ffmpeg_bin)
    output_dir.mkdir(parents=True, exist_ok=True)

    ordered_urls: List[str] = []
    seen_vids = set()

    for u in (preferred_urls or []):
        vid = ce.extract_youtube_video_id(u)
        if u and vid and vid not in seen_vids:
            ordered_urls.append(u)
            seen_vids.add(vid)

    for stream in sf.find_candidate_streams(min_duration_sec=1200.0, max_age_days=7, limit=15):
        vid = stream["video_id"]
        if vid not in seen_vids:
            ordered_urls.append(stream["url"])
            seen_vids.add(vid)

    exhausted_ids = sf.get_exhausted_video_ids()
    all_rendered: List[Dict[str, Any]] = []
    desired_total = max(1, target_count + max(0, backup_count))

    caff_proc = None
    try:
        try:
            caff_proc = subprocess.Popen(
                ["caffeinate", "-i", "-w", str(os.getpid())],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            caff_proc = None

        for stream_url in ordered_urls:
            if len(all_rendered) >= desired_total:
                break

            vid = ce.extract_youtube_video_id(stream_url)
            if vid in exhausted_ids and stream_url not in (preferred_urls or []):
                continue

            needed = desired_total - len(all_rendered)
            logger.log(f"Inspecting stream {stream_url} for up to {needed} fresh 90+ moment(s)...")

            try:
                meta = ce.fetch_youtube_metadata(stream_url, ffmpeg_bin)
            except Exception as err:
                logger.log(f"Failed metadata fetch for {stream_url}: {err}", "WARNING")
                continue

            channel_name = meta.get("uploader", "") or meta.get("channel", "") or ""
            is_live = bool(meta.get("is_live") or meta.get("live_status") == "is_live")

            if is_live:
                moments = ce.scan_youtube_live_dvr_moments(
                    url=stream_url,
                    info_dict=meta,
                    min_score=min_score,
                    max_clips=needed,
                    target_duration=ce.TARGET_DURATION,
                    ffmpeg_bin=ffmpeg_bin,
                    model_size=model_size,
                )
            else:
                moments = ce.find_all_viral_moments(
                    info_dict=meta,
                    min_score=min_score,
                    max_clips=needed,
                    target_duration=ce.TARGET_DURATION,
                    ffmpeg_bin=ffmpeg_bin,
                    url=stream_url,
                )

            if not moments:
                logger.log(f"Stream {vid} has zero remaining unused 90+ moments; marking exhausted in processed_streams.json.")
                sf.mark_stream_exhausted(vid, reason="no_unused_90plus_moments")
                exhausted_ids.add(vid)
                continue

            rendered_from_stream = 0
            for m in moments:
                if len(all_rendered) >= desired_total:
                    break
                result_m = ce.render_moment_to_short(
                    moment=m,
                    input_str=stream_url,
                    target_out_dir=output_dir,
                    ffmpeg_bin=ffmpeg_bin,
                    encoder_config=encoder_config,
                    channel_name=channel_name,
                    model_size=model_size,
                )
                if result_m is None or not result_m.output_path:
                    continue

                rendered_from_stream += 1
                mp4_path = Path(result_m.output_path)
                json_path = mp4_path.with_suffix(".json")
                sidecar: Dict[str, Any] = {}
                if json_path.exists():
                    try:
                        sidecar = json.loads(json_path.read_text(encoding="utf-8"))
                    except Exception:
                        sidecar = {}

                resolved_streamer = sidecar.get("streamer") or channel_name or "GTA6_Streamer"
                detected_lang = sidecar.get("detected_lang") or getattr(result_m, "detected_lang", "") or "en"
                streamer_region = sidecar.get("streamer_region") or getattr(result_m, "streamer_region", "") or ce.classify_streamer_region(
                    streamer_name=resolved_streamer,
                    detected_lang=detected_lang,
                    title=result_m.yt_title,
                    transcript=result_m.hook_text or "",
                )

                entry: Dict[str, Any] = {
                    "filename": mp4_path.name,
                    "file_path": str(mp4_path.resolve()),
                    "json_path": str(json_path.resolve()),
                    "video_id": sidecar.get("video_id") or vid,
                    "source_url": sidecar.get("source_url") or stream_url,
                    "start_sec": round(float(result_m.start_time), 2),
                    "end_sec": round(float(result_m.end_time), 2),
                    "duration": round(float(result_m.duration), 2),
                    "score": round(float(result_m.score), 1),
                    "streamer": resolved_streamer,
                    "detected_lang": detected_lang,
                    "streamer_region": streamer_region,
                    "yt_title": result_m.yt_title,
                    "hook_text": result_m.hook_text,
                    "trend_match": getattr(result_m, "trend_match", ""),
                    "timestamps": ce.format_timestamp_hhmmss(result_m.start_time) + " - " + ce.format_timestamp_hhmmss(result_m.end_time),
                }

                # Sort order later picks highest-scoring for slot 0; move extras to backups/ after selection
                all_rendered.append(entry)

            if (not is_live) and len(moments) < needed and rendered_from_stream == len(moments):
                logger.log(f"Stream {vid} has no additional unused 90+ candidates remaining; marking exhausted.")
                sf.mark_stream_exhausted(vid, reason="all_candidates_consumed")
                exhausted_ids.add(vid)
    finally:
        if caff_proc is not None:
            try:
                caff_proc.terminate()
            except Exception:
                pass

    # Rank highest virality score first so index 0 is genuinely the #1 elite clip
    all_rendered.sort(key=lambda x: float(x.get("score") or 0.0), reverse=True)

    # Isolate backups into configured backups directory immediately
    backups_dir = output_dir / "backups"
    final_items: List[Dict[str, Any]] = []
    for idx, item in enumerate(all_rendered):
        if idx >= target_count:
            final_items.append(move_clip_files_to_dir(item, backups_dir))
        else:
            final_items.append(item)

    return final_items


def build_pending_review_payload(
    primary_clip: Dict[str, Any],
    backup_clips: List[Dict[str, Any]],
    last_published: Optional[datetime],
    gate_decision: Optional[pg.GateDecision] = None,
    now_ist: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Computes audience-aware slot from primary_clip's streamer_region and builds pending_review.json."""
    region = primary_clip.get("streamer_region") or ce.classify_streamer_region(
        streamer_name=primary_clip.get("streamer", ""),
        detected_lang=primary_clip.get("detected_lang", ""),
        title=primary_clip.get("yt_title", ""),
        transcript=primary_clip.get("hook_text", ""),
    )
    slot, display = compute_region_schedule_slot(region, last_published, now_ist=now_ist)

    entry = dict(primary_clip)
    entry["streamer_region"] = region
    entry["slot_index"] = 0
    entry["schedule_slot"] = slot
    entry["schedule_display"] = display
    _update_companion_clip_metadata(entry)

    payload: Dict[str, Any] = {
        "target_date": slot.split()[0],
        "schedule_slots": [slot],
        "schedule_slots_display": [display],
        "streamer_region": region,
        "detected_lang": entry.get("detected_lang", "en"),
        "created_at": datetime.now(IST).isoformat(),
        "clips": [entry],
        "backup_clips": backup_clips,
    }
    if gate_decision:
        payload["gate_decision"] = gate_decision.decision
        payload["gate_message"] = gate_decision.message
        if gate_decision.latest_views is not None:
            payload["latest_views"] = gate_decision.latest_views
        if gate_decision.baseline_views is not None:
            payload["baseline_views"] = gate_decision.baseline_views
        if gate_decision.ratio is not None:
            payload["ratio"] = round(gate_decision.ratio, 2)
    return payload


def _verify_clips_in_uploaded_log(filenames: List[str], uploaded_log_path: Path = UPLOADED_LOG_FILE) -> Tuple[int, List[str]]:
    """Verifies every clip filename is present in uploaded_log.json with status == 'scheduled'."""
    if not uploaded_log_path.exists():
        return 0, list(filenames)
    try:
        data = json.loads(uploaded_log_path.read_text(encoding="utf-8"))
        logged = data.get("uploaded_clips") or {}
    except Exception:
        return 0, list(filenames)

    missing: List[str] = []
    verified = 0
    for fn in filenames:
        entry = logged.get(fn)
        if isinstance(entry, dict) and entry.get("status") == "scheduled":
            verified += 1
        else:
            missing.append(fn)
    return verified, missing


def schedule_pending_clips_now(pending: Dict[str, Any], inherited_lock_fd: Optional[int] = None) -> bool:
    """
    Runs yt_uploader.py --bg-silent --only-file <filename> --max-uploads 1
    on the single approved clip in pending_review.json.
    Never uploads backup/stray clips; enforces 24h gate + cleans backups after success.
    """
    clips = pending.get("clips") or []
    if not clips:
        return False
    target_clip = dict(clips[0])

    lock_fp = None
    if inherited_lock_fd is not None:
        lock_fp = os.fdopen(inherited_lock_fd, "w", encoding="utf-8")
    else:
        lock_fp = acquire_lock(UPLOAD_LOCK_FILE)
        if lock_fp is None:
            logger.log("Another YouTube upload is already running (upload.lock busy). Skipping duplicate launch.", "WARNING")
            return False

    try:
        now_ist = datetime.now(IST)
        gate = pg.evaluate_publish_gate(now_ist=now_ist, force_refresh=True)
        if gate.decision in {"WAIT_24H", "VIRAL_HOLD_48H"}:
            logger.log(f"[BLOCKED] Performance Gate returned {gate.decision}: {gate.message}", "ERROR")
            return False

        region = target_clip.get("streamer_region") or ce.classify_streamer_region(
            streamer_name=target_clip.get("streamer", ""),
            detected_lang=target_clip.get("detected_lang", ""),
            title=target_clip.get("yt_title", ""),
            transcript=target_clip.get("hook_text", ""),
        )
        slot, display = compute_region_schedule_slot(region, gate.last_published_at, now_ist=now_ist)
        # Preserve stored slot only if it still matches region window AND respects min_lead + 24h cooldown
        existing_slot = str(target_clip.get("schedule_slot") or "").strip()
        if existing_slot:
            try:
                ex_dt = datetime.strptime(existing_slot, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
                cfg_slots = get_config()
                cooldown_ok = (gate.last_published_at is None) or (ex_dt >= gate.last_published_at + timedelta(hours=cfg_slots.gate_min_hours))
                lead_ok = ex_dt >= now_ist + timedelta(minutes=25)
                in_ok = (region == "IN" and (ex_dt.hour, ex_dt.minute) in set(cfg_slots.in_slots))
                en_ok = (region == "EN" and ex_dt.hour == int(cfg_slots.en_slots.get("window_start_hour", 1)))
                if cooldown_ok and lead_ok and (in_ok or en_ok):
                    slot = existing_slot
                    display = ex_dt.strftime("%Y-%m-%d %I:%M %p IST")
            except Exception:
                pass

        target_clip["streamer_region"] = region
        target_clip["schedule_slot"] = slot
        target_clip["schedule_display"] = display
        _update_companion_clip_metadata(target_clip)

        pending["clips"] = [target_clip]
        pending["target_date"] = slot.split()[0]
        pending["schedule_slots"] = [slot]
        pending["schedule_slots_display"] = [display]
        PENDING_REVIEW_FILE.write_text(json.dumps(pending, indent=2), encoding="utf-8")

        target_filename = target_clip["filename"]
        target_date = pending["target_date"]

        cmd = [
            _python_bin(),
            str(YT_UPLOADER_SCRIPT),
            "--bg-silent",
            "--only-file",
            target_filename,
            "--max-uploads",
            "1",
            "--schedule-slots",
            slot,
        ]
        logger.log(f"Running hard-locked single-Short uploader: {' '.join(cmd)}")
        res = subprocess.run(cmd, cwd=str(BASE_DIR), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        err_lines: List[str] = []
        if res.stdout:
            for line in res.stdout.splitlines():
                cleaned_line = _clean_ansi(line)
                logger.log(cleaned_line)
                if "[ERROR]" in cleaned_line or "FAILED" in cleaned_line or "Exception" in cleaned_line:
                    err_lines.append(cleaned_line)

        verified_count, missing = _verify_clips_in_uploaded_log([target_filename])
        ok = (res.returncode == 0) and (verified_count == 1)

        state = load_autopilot_state()
        now_done_ist = datetime.now(IST)
        if ok:
            scheduled_time = datetime.strptime(slot, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
            state["last_published_at"] = scheduled_time.isoformat()
            state["last_scheduled_at"] = now_done_ist.isoformat()
            state["last_status"] = "scheduled"
            state["last_target_date"] = target_date
            state["last_run_ist_date"] = now_done_ist.strftime("%Y-%m-%d")
            state.pop("last_error", None)
            state.setdefault("scheduled_batches", []).append({
                "target_date": target_date,
                "slots": [slot],
                "clips": [target_filename],
                "region": region,
                "scheduled_at": now_done_ist.isoformat(),
            })
            save_autopilot_state(state)

            cleanup_unused_backups(pending.get("backup_clips") or [])
            PENDING_REVIEW_FILE.unlink(missing_ok=True)
            send_macos_notification(
                f"{CHANNEL_NAME} Scheduled!",
                f"Scheduled {target_filename} ({region}) for {display}.",
            )
        else:
            err_detail = err_lines[-1] if err_lines else f"yt_uploader exited {res.returncode}; missing from uploaded_log: {missing}"
            logger.log(f"Upload verification failed ({verified_count}/1): {err_detail}", "ERROR")
            state["last_status"] = "failed"
            state["last_error"] = err_detail
            save_autopilot_state(state)
            send_macos_notification(
                CHANNEL_NAME,
                f"Upload failed for {target_filename} — check autopilot.log",
            )
        return ok
    finally:
        release_lock(lock_fp)


def run_dry_run(today_ist: str, gate: Optional[pg.GateDecision]) -> int:
    logger.log("[DRY-RUN] Checking cookies, stream discovery, region classification, and schedule slot (NO .mp4 export, NO upload).")
    cookie_path = ce.ensure_youtube_cookies(max_age_hours=24.0)
    logger.log(f"[DRY-RUN] Cookie file ready: {cookie_path} ({cookie_path.stat().st_size if cookie_path.exists() else 0} bytes)")

    streams = sf.find_candidate_streams(min_duration_sec=1200.0, max_age_days=7, limit=10)
    last_pub = gate.last_published_at if gate else None
    print("\n" + "=" * 96)
    print(f"DRY-RUN AUTOPILOT PLAN | Run IST Date: {today_ist} | Gate: {gate.decision if gate else 'FORCED'}")
    print("=" * 96)

    print(f"\nDiscovered {len(streams)} candidate GTA 6 stream(s) (>= 20m, last 7 days, all languages):")
    for i, s in enumerate(streams[:5], 1):
        reg = ce.classify_streamer_region(streamer_name=s["channel"], title=s["title"])
        slot, disp = compute_region_schedule_slot(reg, last_pub)
        dur_lbl = "LIVE" if s["is_live"] else f"{int(s['duration'] // 60)}m"
        print(f"  [{i}] {reg} -> {disp:<22} | {s['upload_date']} | {dur_lbl:>5} | {s['view_count']:>9,} views | {s['channel']} — {s['title'][:40]}")
    print("=" * 96 + "\n")
    logger.log("[SUCCESS] [DRY-RUN] Completed cleanly with zero .mp4 files generated and zero live uploads.")
    return 0


def main() -> int:
    cfg = get_config()
    parser = argparse.ArgumentParser(description=f"Terminal-invoked 24h->48h Viral Shorts Autopilot for {cfg.channel_name}.")
    parser.add_argument("--dry-run", action="store_true", help="Verify cookies, stream discovery, and schedule slots without rendering or uploading")
    parser.add_argument("--force-now", action="store_true", help="Bypass 24h/48h performance gate explicitly (never used automatically)")
    parser.add_argument("--review-only", action="store_true", help="Open review_ui.py for existing pending_review.json")
    args = parser.parse_args()

    if args.review_only:
        if not PENDING_REVIEW_FILE.exists():
            logger.log("No pending_review.json found. Run `gta6` when the Performance Gate is READY.", "ERROR")
            return 1
        now_ist = datetime.now(IST)
        gate_check = pg.evaluate_publish_gate(now_ist=now_ist, force_refresh=True)
        if gate_check.decision in {"WAIT_24H", "VIRAL_HOLD_48H"} and not args.force_now:
            logger.log(f"[BLOCKED] Cannot open review during {gate_check.decision}: {gate_check.message}", "WARNING")
            return 0
        logger.log("Opening Review UI for existing pending_review.json...")
        subprocess.run([_python_bin(), str(REVIEW_UI_SCRIPT)], cwd=str(BASE_DIR), check=False)
        return 0

    lock_fp = acquire_lock()
    if lock_fp is None:
        logger.log("Another daily_autopilot.py instance holds autopilot.lock. Exiting cleanly.", "WARNING")
        return 0

    try:
        now_ist = datetime.now(IST)
        today_ist = now_ist.strftime("%Y-%m-%d")
        state = load_autopilot_state()

        if not args.force_now:
            logger.log("Evaluating strict 24h -> 48h adaptive publishing gate...")
            gate_decision = pg.evaluate_publish_gate(state=state, now_ist=now_ist, force_refresh=True)
            logger.log(f"Gate Decision: {gate_decision.decision} | {gate_decision.message}")

            if gate_decision.decision == "WAIT_24H":
                logger.log(gate_decision.message)
                return 0

            if gate_decision.decision == "VIRAL_HOLD_48H":
                state["last_status"] = "viral_hold_48h"
                state["viral_hold_until"] = gate_decision.viral_hold_until.isoformat() if gate_decision.viral_hold_until else None
                state["latest_views"] = gate_decision.latest_views
                state["baseline_views"] = gate_decision.baseline_views
                state["last_run_ist_date"] = today_ist
                save_autopilot_state(state)

                if state.get("last_viral_hold_notified_for") != (gate_decision.viral_hold_until.isoformat() if gate_decision.viral_hold_until else today_ist):
                    send_macos_notification(
                        f"{cfg.channel_name} Viral Hold",
                        f"Latest Short outperforms baseline {gate_decision.ratio:.2f}x! Holding until {gate_decision.viral_hold_until.strftime('%m/%d %H:%M IST')}.",
                    )
                    state["last_viral_hold_notified_for"] = gate_decision.viral_hold_until.isoformat() if gate_decision.viral_hold_until else today_ist
                    save_autopilot_state(state)
                return 0

            gate = gate_decision
        else:
            logger.log("--force-now explicitly passed: bypassing performance gate.")
            gate = pg.evaluate_publish_gate(state=state, now_ist=now_ist, force_refresh=False)

        if not wait_for_wifi_connection(max_wait_seconds=90):
            return 1

        if args.dry_run:
            return run_dry_run(today_ist, gate)

        ce.ensure_youtube_cookies(max_age_hours=24.0)

        logger.log(f"Generating 1 elite {cfg.min_virality_score:.0f}+ Short (backups in {BACKUPS_DIR})...")
        clips = harvest_fresh_clips(target_count=CLIPS_PER_BATCH, min_score=cfg.min_virality_score, backup_count=BACKUP_CLIPS)
        if not clips:
            logger.log(f"No {cfg.min_virality_score:.0f}+ moments found.", "WARNING")
            send_macos_notification(f"{cfg.channel_name} Autopilot", "No qualifying viral moments found today.")
            return 1

        primary_clip = clips[0]
        backup_clips = clips[1:]
        last_pub = gate.last_published_at if gate else None

        pending = build_pending_review_payload(
            primary_clip=primary_clip,
            backup_clips=backup_clips,
            last_published=last_pub,
            gate_decision=gate,
            now_ist=now_ist,
        )
        PENDING_REVIEW_FILE.write_text(json.dumps(pending, indent=2), encoding="utf-8")

        state["last_run_ist_date"] = today_ist
        state["last_run_at"] = now_ist.isoformat()
        state["last_target_date"] = pending["target_date"]
        state["last_status"] = "pending_review"
        save_autopilot_state(state)

        clip_entry = pending["clips"][0]
        send_macos_notification(
            f"{cfg.channel_name} Autopilot",
            f"1 Elite Short ({clip_entry['streamer_region']}) ready for {clip_entry['schedule_display']}.",
        )
        choice = prompt_interactive_dialog(clip_entry["schedule_display"], clip_entry["streamer_region"])
        logger.log(f"User dialog choice: {choice}")

        if choice == "Review Clip":
            subprocess.run([_python_bin(), str(REVIEW_UI_SCRIPT)], cwd=str(BASE_DIR), check=False)
        elif choice == "Schedule Short":
            schedule_pending_clips_now(pending)
        else:
            logger.log("Deferred scheduling ('Later'). pending_review.json preserved; run `gta6` anytime.")

        return 0
    finally:
        release_lock(lock_fp)


if __name__ == "__main__":
    raise SystemExit(main())
