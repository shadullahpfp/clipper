#!/usr/bin/env python3
"""
stream_finder.py — Discovers fresh GTA 6 gameplay streams & VODs on YouTube
using `.venv/bin/python -m yt_dlp` with `youtube_cookies.txt` and Node JS runtime.

Filters:
- Duration >= 20 minutes (1200s) or active live DVR stream (excluding upcoming premieres)
- Uploaded within the last 7 days
- All languages allowed (English, Hindi, Hinglish, etc.)
- Excludes exhausted video IDs recorded in `processed_streams.json`

Ranks candidates by view count + recency and returns ordered stream entries/URLs.
"""

import argparse
import concurrent.futures
import json
import math
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import clipper_engine as ce
import trend_radar
from config_loader import get_config

_APP_CFG = get_config()
BASE_DIR = Path(__file__).resolve().parent
VENV_PYTHON = BASE_DIR / ".venv" / "bin" / "python"
PROCESSED_STREAMS_FILE = BASE_DIR / "processed_streams.json"

SEARCH_QUERIES = list(_APP_CFG.niche_search_queries)


def _get_python_bin() -> str:
    return str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable


def load_processed_streams(path: Path = PROCESSED_STREAMS_FILE) -> Dict[str, Any]:
    """Loads `processed_streams.json` storing exhausted video IDs."""
    if not path.exists():
        return {"exhausted": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {"exhausted": {str(v): {"reason": "exhausted"} for v in data}}
        if isinstance(data, dict):
            if "exhausted" in data and isinstance(data["exhausted"], dict):
                return data
            if "exhausted_ids" in data and isinstance(data["exhausted_ids"], list):
                return {"exhausted": {str(v): {"reason": "exhausted"} for v in data["exhausted_ids"]}}
            return {"exhausted": data}
    except Exception:
        pass
    return {"exhausted": {}}


def get_exhausted_video_ids(path: Path = PROCESSED_STREAMS_FILE) -> Set[str]:
    data = load_processed_streams(path)
    return set(data.get("exhausted", {}).keys())


def mark_stream_exhausted(
    video_id: str,
    reason: str = "no_unused_90plus_moments",
    path: Path = PROCESSED_STREAMS_FILE,
) -> None:
    """Marks a video_id as exhausted in `processed_streams.json`."""
    vid = ce.extract_youtube_video_id(video_id)
    if not vid:
        return
    data = load_processed_streams(path)
    exhausted = data.setdefault("exhausted", {})
    exhausted[vid] = {
        "reason": reason,
        "marked_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp_path.replace(path)


def _compute_rank_score(
    view_count: int,
    upload_date: str,
    duration_sec: float,
    is_live: bool,
    now_utc: datetime,
) -> float:
    """Combines log10(views) popularity with 7-day recency boost."""
    view_score = math.log10(max(10, int(view_count)) + 1) * 10.0

    age_days = 7.0
    if upload_date and len(upload_date) == 8:
        try:
            dt = datetime.strptime(upload_date, "%Y%m%d").replace(tzinfo=timezone.utc)
            age_days = max(0.0, min(7.0, (now_utc - dt).total_seconds() / 86400.0))
        except ValueError:
            pass
    recency_score = max(0.0, (7.0 - age_days)) * 6.0

    # Prefer VODs with full caption/heatmap timeline slightly ahead of partial live DVR
    vod_bonus = 4.0 if (not is_live and duration_sec >= 1200) else 0.0
    return round(view_score + recency_score + vod_bonus, 2)


def _flat_search_query(query: str, auth_args: List[str], python_bin: str) -> List[Dict[str, Any]]:
    """Runs flat yt-dlp search query and returns raw candidate entries."""
    cmd = [
        python_bin, "-m", "yt_dlp",
        *auth_args,
        "--flat-playlist",
        "--dump-single-json",
        "--no-warnings",
        query,
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
    if res.returncode != 0 or not res.stdout.strip():
        ce.log_warning(f"Search query failed ({query}): {res.stderr.strip()[-200:]}")
        return []
    try:
        payload = json.loads(res.stdout)
        return payload.get("entries") or []
    except json.JSONDecodeError:
        return []


def _resolve_video_metadata(vid: str, auth_args: List[str], python_bin: str) -> Optional[Dict[str, Any]]:
    """Resolves full upload_date, duration, view_count, and channel for one YouTube ID."""
    url = f"https://www.youtube.com/watch?v={vid}"
    cmd = [
        python_bin, "-m", "yt_dlp",
        *auth_args,
        "--skip-download",
        "--dump-single-json",
        "--no-warnings",
        "--no-check-certificates",
        url,
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=35)
    except Exception:
        return None
    if res.returncode != 0 or not res.stdout.strip():
        return None
    try:
        d = json.loads(res.stdout)
    except json.JSONDecodeError:
        return None

    live_status = str(d.get("live_status") or "").lower()
    if live_status == "is_upcoming":
        return None

    return {
        "video_id": vid,
        "url": url,
        "title": d.get("title") or f"{get_config().niche_name} Stream",
        "channel": d.get("uploader") or d.get("channel") or "Unknown",
        "duration": float(d.get("duration") or 0.0),
        "view_count": int(d.get("view_count") or 0),
        "upload_date": str(d.get("upload_date") or ""),
        "is_live": bool(d.get("is_live") or live_status == "is_live"),
        "live_status": live_status,
    }


def find_candidate_streams(
    min_duration_sec: float = 1200.0,
    max_age_days: int = 7,
    limit: int = 15,
    processed_path: Path = PROCESSED_STREAMS_FILE,
) -> List[Dict[str, Any]]:
    """
    Discovers, filters, and ranks fresh GTA 6 gameplay streams/VODs from YouTube.
    Returns an ordered list of stream metadata dicts (highest rank first).
    """
    python_bin = _get_python_bin()
    auth_args = ce.get_yt_dlp_cli_auth_args()
    exhausted_ids = get_exhausted_video_ids(processed_path)

    niche_label = get_config().niche_name
    ce.log_info(f"Searching YouTube for fresh {niche_label} streams & full VODs...")
    
    # Mix top 2-3 live search phrases from trend_radar into candidate queries
    queries = list(SEARCH_QUERIES)
    try:
        trends = trend_radar.get_trending_searches()
        top_phrases = trends.get("top_phrases", [])
        for phrase in top_phrases[:3]:
            phrase_clean = phrase.strip()
            if phrase_clean:
                queries.append(f"ytsearch10:{phrase_clean}")
    except Exception as e:
        ce.log_warning(f"Failed to pull trend_radar queries: {e}")

    raw_by_id: Dict[str, Dict[str, Any]] = {}
    for q in queries:
        for entry in _flat_search_query(q, auth_args, python_bin):
            vid = str(entry.get("id") or "").strip()
            if not vid or vid in raw_by_id:
                continue
            if vid in exhausted_ids:
                continue
            live_status = str(entry.get("live_status") or "").lower()
            if live_status == "is_upcoming":
                continue
            flat_dur = entry.get("duration")
            if flat_dur is not None and live_status != "is_live":
                try:
                    if float(flat_dur) < min_duration_sec:
                        continue
                except (TypeError, ValueError):
                    pass
            raw_by_id[vid] = entry

    candidate_ids = list(raw_by_id.keys())
    ce.log_info(
        f"Collected {len(candidate_ids)} unique pre-filtered candidates "
        f"(excluded {len(exhausted_ids)} exhausted). Resolving upload dates..."
    )

    resolved_items: List[Dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
        futures = {executor.submit(_resolve_video_metadata, vid, auth_args, python_bin): vid for vid in candidate_ids}
        for fut in concurrent.futures.as_completed(futures):
            item = fut.result()
            if item is not None:
                resolved_items.append(item)

    now_utc = datetime.now(timezone.utc)
    cutoff_date = (now_utc - timedelta(days=max_age_days)).strftime("%Y%m%d")

    qualified: List[Dict[str, Any]] = []
    for item in resolved_items:
        up_date = item["upload_date"]
        dur = item["duration"]
        is_live = item["is_live"]

        if not up_date or up_date < cutoff_date:
            continue
        if (not is_live) and dur < min_duration_sec:
            continue

        item["rank_score"] = _compute_rank_score(
            view_count=item["view_count"],
            upload_date=up_date,
            duration_sec=dur,
            is_live=is_live,
            now_utc=now_utc,
        )
        qualified.append(item)

    qualified.sort(key=lambda x: x["rank_score"], reverse=True)
    ce.log_success(
        f"Found {len(qualified)} fresh {niche_label} streams/VODs (>= {int(min_duration_sec // 60)}m, last {max_age_days} days)."
    )
    return qualified[:limit] if limit > 0 else qualified


def find_candidate_urls(
    min_duration_sec: float = 1200.0,
    max_age_days: int = 7,
    limit: int = 15,
    processed_path: Path = PROCESSED_STREAMS_FILE,
) -> List[str]:
    """Returns ordered list of candidate YouTube URLs ranked by views + recency."""
    return [
        item["url"]
        for item in find_candidate_streams(
            min_duration_sec=min_duration_sec,
            max_age_days=max_age_days,
            limit=limit,
            processed_path=processed_path,
        )
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Find fresh GTA 6 streams/VODs for daily clipping.")
    parser.add_argument("--limit", type=int, default=10, help="Maximum ranked candidates to return")
    parser.add_argument("--min-minutes", type=int, default=20, help="Minimum VOD duration in minutes (default: 20)")
    parser.add_argument("--max-days", type=int, default=7, help="Maximum upload age in days (default: 7)")
    parser.add_argument("--json", action="store_true", help="Output JSON array")
    args = parser.parse_args()

    streams = find_candidate_streams(
        min_duration_sec=float(args.min_minutes * 60),
        max_age_days=args.max_days,
        limit=args.limit,
    )
    if args.json:
        print(json.dumps(streams, indent=2))
    else:
        for i, s in enumerate(streams, 1):
            dur_label = "LIVE" if s["is_live"] else f"{int(s['duration'] // 60)}m"
            print(
                f"[{i}] {s['upload_date']} | {dur_label:>5} | {s['view_count']:>10,} views | "
                f"rank={s['rank_score']:.1f} | {s['channel']} — {s['title'][:50]} ({s['url']})"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
