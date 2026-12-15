"""
performance_gate.py - Zero-API YouTube Shorts View-Performance Gating

Uses yt-dlp to inspect the channel's Shorts shelf, fetches the latest ~15 Shorts,
and evaluates whether we should publish now under the strict 24h -> 48h adaptive cadence:
- Hard 24h minimum gap from max(local_last_published_at, live_youtube_latest_short_timestamp).
- Never allows a stale or failed YouTube fetch to bypass the 24h cooldown.
- Between 24h and 48h: holds (VIRAL_HOLD_48H) if latest Short views >= max(baseline * 2.0, 1000).
- At >= 48h: always unlocks (READY_48H_CAP).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config_loader import get_config

_APP_CFG = get_config()

CHANNEL_SHORTS_URL = _APP_CFG.youtube_channel_url
VIRAL_MULTIPLIER = _APP_CFG.gate_viral_multiplier
MIN_BASELINE_VIEWS = _APP_CFG.gate_min_baseline_views
MIN_VIRAL_VIEWS = float(_APP_CFG.gate_min_viral_views)
GATE_MIN_HOURS = float(_APP_CFG.gate_min_hours)
GATE_HOLD_HOURS = float(_APP_CFG.gate_viral_hold_hours)
YTDLP_TIMEOUT = 30
CACHE_FILE = Path(__file__).resolve().parent / "performance_gate_cache.json"
CACHE_TTL_SECONDS = 300  # 5 min short cache (never hides fresh same-day uploads)
AUTOPILOT_STATE_FILE = Path(__file__).resolve().parent / "autopilot_state.json"
UPLOADED_LOG_FILE = Path(__file__).resolve().parent / "uploaded_log.json"

IST = _APP_CFG.tz


@dataclass
class ShortMetadata:
    video_id: str
    title: str
    view_count: int
    release_timestamp: Optional[datetime]  # UTC


@dataclass
class GateDecision:
    decision: str  # WAIT_24H, VIRAL_HOLD_48H, READY_24H, READY_48H_CAP
    last_published_at: Optional[datetime]  # IST
    hours_since_last: float
    next_check_at: datetime  # IST
    next_allowed_at: datetime  # IST (alias of next_check_at)
    latest_views: Optional[int] = None
    baseline_views: Optional[int] = None
    ratio: Optional[float] = None
    message: str = ""
    viral_hold_until: Optional[datetime] = None  # IST
    shorts_fetched: int = 0
    source: str = "live"
    local_last_published_at: Optional[datetime] = None
    yt_last_published_at: Optional[datetime] = None


def _python_bin() -> str:
    venv_py = Path(__file__).resolve().parent / ".venv" / "bin" / "python"
    return str(venv_py) if venv_py.exists() else sys.executable


def _parse_ist_dt(raw: Any) -> Optional[datetime]:
    if not raw:
        return None
    if isinstance(raw, datetime):
        dt = raw
    else:
        s = str(raw).strip()
        if not s:
            return None
        dt = None
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = datetime.strptime(s, fmt).replace(tzinfo=IST)
                break
            except ValueError:
                continue
        if dt is None:
            try:
                dt = datetime.fromisoformat(s)
            except ValueError:
                return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def _load_autopilot_state(path: Path = AUTOPILOT_STATE_FILE) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _load_uploaded_log(path: Path = UPLOADED_LOG_FILE) -> Dict[str, Any]:
    if not path.exists():
        return {"uploaded_clips": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"uploaded_clips": {}}
    except Exception:
        return {"uploaded_clips": {}}


def _load_cached_shorts(max_age_seconds: Optional[float] = CACHE_TTL_SECONDS) -> Optional[List[ShortMetadata]]:
    if not CACHE_FILE.exists():
        return None
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        cached_at = float(data.get("timestamp", 0))
        if max_age_seconds is not None and (time.time() - cached_at > max_age_seconds):
            return None
        shorts: List[ShortMetadata] = []
        for item in data.get("shorts", []):
            ts_raw = item.get("release_timestamp")
            rel_dt = None
            if ts_raw:
                rel_dt = datetime.fromisoformat(ts_raw)
                if rel_dt.tzinfo is None:
                    rel_dt = rel_dt.replace(tzinfo=timezone.utc)
            shorts.append(
                ShortMetadata(
                    video_id=item["video_id"],
                    title=item.get("title", ""),
                    view_count=int(item.get("view_count") or 0),
                    release_timestamp=rel_dt,
                )
            )
        return shorts
    except Exception:
        return None


def _save_cached_shorts(shorts: List[ShortMetadata]) -> None:
    try:
        tmp_path = CACHE_FILE.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(
                {
                    "timestamp": time.time(),
                    "shorts": [
                        {
                            "video_id": s.video_id,
                            "title": s.title,
                            "view_count": s.view_count,
                            "release_timestamp": s.release_timestamp.isoformat() if s.release_timestamp else None,
                        }
                        for s in shorts
                    ],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        tmp_path.replace(CACHE_FILE)
    except Exception:
        pass


def _resolve_single_short(video_id: str) -> Optional[ShortMetadata]:
    """Resolve full metadata (exact release_timestamp + view_count) for one Short."""
    url = f"https://www.youtube.com/shorts/{video_id}"
    cmd = [
        _python_bin(),
        "-m",
        "yt_dlp",
        "--skip-download",
        "--dump-single-json",
        "--no-warnings",
        "--no-check-certificates",
        url,
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=20)
    except Exception:
        return None
    if res.returncode != 0 or not res.stdout.strip():
        return None
    try:
        d = json.loads(res.stdout)
    except json.JSONDecodeError:
        return None
    title = d.get("title") or ""
    view_count = int(d.get("view_count") or 0)
    release_ts = d.get("release_timestamp") or d.get("timestamp")
    dt = None
    if release_ts:
        try:
            dt = datetime.fromtimestamp(int(release_ts), tz=timezone.utc)
        except Exception:
            pass
    return ShortMetadata(
        video_id=video_id,
        title=title,
        view_count=view_count,
        release_timestamp=dt,
    )


def _fetch_shorts_via_ytdlp(limit: int = 15) -> Tuple[List[ShortMetadata], bool]:
    """
    Fetch latest Shorts metadata using yt-dlp flat playlist extraction,
    and resolve full timestamp/views for the #1 newest Short if missing.
    Returns (shorts_list, fetch_ok).
    """
    if not CHANNEL_SHORTS_URL:
        return [], False

    cmd = [
        _python_bin(),
        "-m",
        "yt_dlp",
        "--flat-playlist",
        "--playlist-end",
        str(limit),
        "--dump-single-json",
        "--no-warnings",
        CHANNEL_SHORTS_URL,
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=YTDLP_TIMEOUT)
    except Exception:
        return [], False

    if res.returncode != 0 or not res.stdout.strip():
        return [], False

    try:
        payload = json.loads(res.stdout)
    except json.JSONDecodeError:
        return [], False

    entries = payload.get("entries") or []
    shorts: List[ShortMetadata] = []
    for entry in entries:
        vid = entry.get("id")
        if not vid:
            continue
        title = entry.get("title") or ""
        view_count = int(entry.get("view_count") or 0)
        release_ts = entry.get("release_timestamp") or entry.get("timestamp")
        dt = None
        if release_ts:
            try:
                dt = datetime.fromtimestamp(int(release_ts), tz=timezone.utc)
            except Exception:
                pass
        shorts.append(
            ShortMetadata(
                video_id=vid,
                title=title,
                view_count=view_count,
                release_timestamp=dt,
            )
        )

    # Always resolve newest Short's exact timestamp + live view count if timestamp omitted
    if shorts and shorts[0].release_timestamp is None:
        resolved = _resolve_single_short(shorts[0].video_id)
        if resolved is not None:
            if resolved.view_count == 0 and shorts[0].view_count > 0:
                resolved.view_count = shorts[0].view_count
            shorts[0] = resolved

    return shorts, True


def get_local_last_published_at(
    state: Optional[Dict[str, Any]] = None,
    uploaded_log: Optional[Dict[str, Any]] = None,
) -> Optional[datetime]:
    """
    Computes the latest local publish/scheduled timestamp in IST across
    autopilot_state.json and uploaded_log.json (ignoring legacy/backup entries).
    """
    candidates: List[datetime] = []

    st = _load_autopilot_state() if state is None else state
    dt_state = _parse_ist_dt(st.get("last_published_at"))
    if dt_state is not None:
        candidates.append(dt_state)

    for batch in st.get("scheduled_batches") or []:
        if isinstance(batch, dict):
            for s in batch.get("slots") or []:
                dt_s = _parse_ist_dt(s)
                if dt_s is not None:
                    candidates.append(dt_s)

    ul = _load_uploaded_log() if uploaded_log is None else uploaded_log
    dt_last_iso = _parse_ist_dt(ul.get("last_scheduled_iso"))
    if dt_last_iso is not None:
        candidates.append(dt_last_iso)

    for entry in (ul.get("uploaded_clips") or {}).values():
        if not isinstance(entry, dict):
            continue
        if entry.get("status") not in {"scheduled", "uploaded"}:
            continue
        dt_e = _parse_ist_dt(entry.get("scheduled_iso")) or _parse_ist_dt(entry.get("uploaded_at"))
        if dt_e is not None:
            candidates.append(dt_e)

    return max(candidates) if candidates else None


def _compute_baseline_and_ratio(shorts_sorted: List[ShortMetadata]) -> Tuple[int, int, float]:
    """Computes (latest_views, baseline_views, ratio) using median of previous 10 Shorts (floor 500)."""
    latest_views = int(shorts_sorted[0].view_count)
    previous = shorts_sorted[1:11]
    if previous:
        view_counts = sorted(int(s.view_count) for s in previous)
        mid = len(view_counts) // 2
        if len(view_counts) % 2 == 0:
            median_val = (view_counts[mid - 1] + view_counts[mid]) / 2.0
        else:
            median_val = float(view_counts[mid])
    else:
        median_val = float(MIN_BASELINE_VIEWS)

    baseline_views = max(int(median_val), MIN_BASELINE_VIEWS)
    ratio = (latest_views / baseline_views) if baseline_views > 0 else 0.0
    return latest_views, baseline_views, ratio


def _format_remaining(td: timedelta) -> str:
    total_mins = max(0, int((td.total_seconds() + 59) // 60))
    hrs, mins = divmod(total_mins, 60)
    return f"{hrs}h {mins:02d}m"


def evaluate_publish_gate(
    state: Optional[Dict[str, Any]] = None,
    now_ist: Optional[datetime] = None,
    force_refresh: bool = False,
    live_shorts: Optional[List[ShortMetadata]] = None,
    uploaded_log: Optional[Dict[str, Any]] = None,
    yt_fetch_ok: Optional[bool] = None,
) -> GateDecision:
    """
    Evaluates the strict 24h -> 48h adaptive YouTube Shorts publishing gate.

    Rules:
    - last_published_at = max(local_last_published_at, live_youtube_latest_short_timestamp) in IST.
    - Never allow a stale or failed YouTube fetch to bypass the 24h cooldown.
    - Case 1 (hours_since_last < 24.0): WAIT_24H until last_published_at + 24h.
    - Case 2 (24.0 <= hours_since_last < 48.0): VIRAL_HOLD_48H if latest_views >= max(baseline*2, 1000), else READY_24H.
    - Case 3 (hours_since_last >= 48.0): READY_48H_CAP.
    """
    now = (now_ist or datetime.now(IST)).astimezone(IST)
    st = _load_autopilot_state() if state is None else state
    ul = _load_uploaded_log() if uploaded_log is None else uploaded_log

    local_last = get_local_last_published_at(state=st, uploaded_log=ul)

    # Fetch live YouTube data (with short 5m cache unless force_refresh or caller-injected)
    source = "live_youtube"
    if live_shorts is not None:
        shorts = list(live_shorts)
        fetch_ok = True if yt_fetch_ok is None else bool(yt_fetch_ok)
        source = "injected"
    else:
        cached = None if force_refresh else _load_cached_shorts(max_age_seconds=CACHE_TTL_SECONDS)
        if cached is not None:
            shorts = cached
            fetch_ok = True
            source = "short_cache"
        else:
            shorts, fetch_ok = _fetch_shorts_via_ytdlp(limit=15)
            if fetch_ok:
                _save_cached_shorts(shorts)
            else:
                stale = _load_cached_shorts(max_age_seconds=None)
                shorts = stale or []
                source = "offline_fallback"

    # Sort timestamped Shorts newest-first while preserving original shelf order for flat entries
    with_ts = sorted(
        [s for s in shorts if s.release_timestamp is not None],
        key=lambda s: s.release_timestamp,
        reverse=True,
    )
    without_ts = [s for s in shorts if s.release_timestamp is None]
    shorts_sorted = with_ts + without_ts

    yt_last: Optional[datetime] = None
    for s in with_ts:
        cand = s.release_timestamp.astimezone(IST) if s.release_timestamp.tzinfo else s.release_timestamp.replace(tzinfo=timezone.utc).astimezone(IST)
        if yt_last is None or cand > yt_last:
            yt_last = cand

    candidates_last = [dt for dt in (local_last, yt_last) if dt is not None]
    last_published_at = max(candidates_last) if candidates_last else None

    latest_views: Optional[int] = None
    baseline_views: Optional[int] = None
    ratio: Optional[float] = None
    if shorts_sorted:
        latest_views, baseline_views, ratio = _compute_baseline_and_ratio(shorts_sorted)

    # Safety: if YouTube fetch failed AND we have no local timestamp at all, fail closed!
    if last_published_at is None:
        if not fetch_ok:
            retry_at = now + timedelta(hours=1)
            return GateDecision(
                decision="WAIT_24H",
                last_published_at=None,
                hours_since_last=0.0,
                next_check_at=retry_at,
                next_allowed_at=retry_at,
                latest_views=latest_views,
                baseline_views=baseline_views,
                ratio=ratio,
                shorts_fetched=len(shorts_sorted),
                source=source,
                local_last_published_at=local_last,
                yt_last_published_at=yt_last,
                message="BLOCKED: YouTube fetch failed and no local last_published_at found; refusing to bypass 24h cooldown.",
            )
        return GateDecision(
            decision="READY_48H_CAP",
            last_published_at=now - timedelta(hours=48),
            hours_since_last=48.0,
            next_check_at=now,
            next_allowed_at=now,
            latest_views=latest_views,
            baseline_views=baseline_views,
            ratio=ratio,
            shorts_fetched=len(shorts_sorted),
            source=source,
            local_last_published_at=local_last,
            yt_last_published_at=yt_last,
            message="No prior Shorts published; ready to publish.",
        )

    hours_since = (now - last_published_at).total_seconds() / 3600.0

    # Case 1: Hard minimum gap (< gate_min_hours, default 24.0h)
    if hours_since < GATE_MIN_HOURS:
        next_allowed = last_published_at + timedelta(hours=GATE_MIN_HOURS)
        rem_str = _format_remaining(next_allowed - now)
        return GateDecision(
            decision="WAIT_24H",
            last_published_at=last_published_at,
            hours_since_last=hours_since,
            next_check_at=next_allowed,
            next_allowed_at=next_allowed,
            latest_views=latest_views,
            baseline_views=baseline_views,
            ratio=ratio,
            shorts_fetched=len(shorts_sorted),
            source=source,
            local_last_published_at=local_last,
            yt_last_published_at=yt_last,
            message=(
                f"WAIT {rem_str} ({hours_since:.1f}h / {GATE_MIN_HOURS:.1f}h elapsed). "
                f"Last Short: {last_published_at.strftime('%Y-%m-%d %H:%M IST')}. "
                f"Next allowed: {next_allowed.strftime('%Y-%m-%d %H:%M IST')}."
            ),
        )

    # Case 3: >= gate_viral_hold_hours (default 48.0h) hard cap reached -> always unlock
    if hours_since >= GATE_HOLD_HOURS:
        views_txt = f" Latest Short: {latest_views:,} views." if latest_views is not None else ""
        return GateDecision(
            decision="READY_48H_CAP",
            last_published_at=last_published_at,
            hours_since_last=hours_since,
            next_check_at=now,
            next_allowed_at=now,
            latest_views=latest_views,
            baseline_views=baseline_views,
            ratio=ratio,
            shorts_fetched=len(shorts_sorted),
            source=source,
            local_last_published_at=local_last,
            yt_last_published_at=yt_last,
            message=f"{int(GATE_HOLD_HOURS)}h cap reached ({hours_since:.1f}h since last).{views_txt} Ready to publish.",
        )

    # Case 2: gate_min_hours <= hours_since < gate_viral_hold_hours -> evaluate viral momentum
    if latest_views is not None and baseline_views is not None:
        viral_threshold = max(baseline_views * VIRAL_MULTIPLIER, MIN_VIRAL_VIEWS)
        if latest_views >= viral_threshold:
            hold_until = last_published_at + timedelta(hours=GATE_HOLD_HOURS)
            rem_str = _format_remaining(hold_until - now)
            return GateDecision(
                decision="VIRAL_HOLD_48H",
                last_published_at=last_published_at,
                hours_since_last=hours_since,
                next_check_at=hold_until,
                next_allowed_at=hold_until,
                latest_views=latest_views,
                baseline_views=baseline_views,
                ratio=ratio,
                viral_hold_until=hold_until,
                shorts_fetched=len(shorts_sorted),
                source=source,
                local_last_published_at=local_last,
                yt_last_published_at=yt_last,
                message=(
                    f"VIRAL HOLD {int(GATE_HOLD_HOURS)}h ({rem_str} left): Latest Short ({latest_views:,} views) "
                    f"is {ratio:.2f}x baseline ({baseline_views:,} views, >= {int(viral_threshold):,}). "
                    f"Next allowed: {hold_until.strftime('%Y-%m-%d %H:%M IST')}."
                ),
            )
        return GateDecision(
            decision="READY_24H",
            last_published_at=last_published_at,
            hours_since_last=hours_since,
            next_check_at=now,
            next_allowed_at=now,
            latest_views=latest_views,
            baseline_views=baseline_views,
            ratio=ratio,
            shorts_fetched=len(shorts_sorted),
            source=source,
            local_last_published_at=local_last,
            yt_last_published_at=yt_last,
            message=(
                f"24h elapsed ({hours_since:.1f}h). Latest Short ({latest_views:,} views) "
                f"below 2x threshold ({int(viral_threshold):,} vs {baseline_views:,} baseline). Ready to publish."
            ),
        )

    # 24-48h elapsed with confirmed local timestamp, but offline / zero live view data
    return GateDecision(
        decision="READY_24H",
        last_published_at=last_published_at,
        hours_since_last=hours_since,
        next_check_at=now,
        next_allowed_at=now,
        latest_views=None,
        baseline_views=MIN_BASELINE_VIEWS,
        ratio=None,
        shorts_fetched=0,
        source=source,
        local_last_published_at=local_last,
        yt_last_published_at=yt_last,
        message=f"24h elapsed ({hours_since:.1f}h; YouTube view data unavailable offline). Ready to publish.",
    )


def get_effective_last_published_at(force_refresh: bool = False) -> Optional[datetime]:
    """Convenience helper for secondary upload-time safety guards (max of local & live YouTube)."""
    st = _load_autopilot_state()
    ul = _load_uploaded_log()
    local_last = get_local_last_published_at(state=st, uploaded_log=ul)

    shorts = None if force_refresh else _load_cached_shorts(max_age_seconds=CACHE_TTL_SECONDS)
    if shorts is None:
        shorts, ok = _fetch_shorts_via_ytdlp(limit=15)
        if ok:
            _save_cached_shorts(shorts)
        else:
            shorts = _load_cached_shorts(max_age_seconds=None) or []

    yt_last: Optional[datetime] = None
    for s in shorts:
        if s.release_timestamp is not None:
            cand = s.release_timestamp.astimezone(IST) if s.release_timestamp.tzinfo else s.release_timestamp.replace(tzinfo=timezone.utc).astimezone(IST)
            if yt_last is None or cand > yt_last:
                yt_last = cand

    cands = [dt for dt in (local_last, yt_last) if dt is not None]
    return max(cands) if cands else None


def sync_autopilot_state_with_youtube(force_refresh: bool = True) -> GateDecision:
    """Fetches live channel /shorts and syncs autopilot_state.json last_published_at."""
    decision = evaluate_publish_gate(force_refresh=force_refresh)
    state = _load_autopilot_state()
    if decision.last_published_at is not None:
        state["last_published_at"] = decision.last_published_at.isoformat()
        state["last_status"] = "cooldown_wait_24h" if decision.decision == "WAIT_24H" else decision.decision.lower()
        state.pop("last_error", None)
        tmp = AUTOPILOT_STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(AUTOPILOT_STATE_FILE)
    return decision


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Evaluate YouTube Shorts 24h -> 48h publishing gate")
    parser.add_argument("--force-refresh", action="store_true", help="Bypass 5-minute cache and query live YouTube")
    parser.add_argument("--now", type=str, help="Simulate current time in IST (ISO format)")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    parser.add_argument("--sync-state", action="store_true", help="Sync autopilot_state.json with live channel latest Short timestamp")
    args = parser.parse_args()

    if args.sync_state:
        decision = sync_autopilot_state_with_youtube(force_refresh=True)
    else:
        now = datetime.now(IST)
        if args.now:
            now = _parse_ist_dt(args.now) or now
        decision = evaluate_publish_gate(now_ist=now, force_refresh=args.force_refresh)

    if args.json:
        print(
            json.dumps(
                {
                    "decision": decision.decision,
                    "last_published_at": decision.last_published_at.isoformat() if decision.last_published_at else None,
                    "local_last_published_at": decision.local_last_published_at.isoformat() if decision.local_last_published_at else None,
                    "yt_last_published_at": decision.yt_last_published_at.isoformat() if decision.yt_last_published_at else None,
                    "hours_since_last": round(decision.hours_since_last, 2),
                    "next_check_at": decision.next_check_at.isoformat(),
                    "next_allowed_at": decision.next_allowed_at.isoformat(),
                    "shorts_fetched": decision.shorts_fetched,
                    "latest_views": decision.latest_views,
                    "baseline_views": decision.baseline_views,
                    "ratio": round(decision.ratio, 2) if decision.ratio is not None else None,
                    "viral_hold_until": decision.viral_hold_until.isoformat() if decision.viral_hold_until else None,
                    "source": decision.source,
                    "message": decision.message,
                },
                indent=2,
            )
        )
    else:
        print(f"Decision: {decision.decision} (source={decision.source}, fetched={decision.shorts_fetched} Shorts)")
        if decision.last_published_at:
            print(f"Last Published: {decision.last_published_at.strftime('%Y-%m-%d %H:%M %Z')} ({decision.hours_since_last:.2f}h ago)")
        print(f"Next Allowed At: {decision.next_allowed_at.strftime('%Y-%m-%d %H:%M %Z')}")
        if decision.latest_views is not None:
            print(f"Latest Views: {decision.latest_views:,} | Baseline (median prev 10): {decision.baseline_views:,} | Ratio: {decision.ratio:.2f}x")
        print(f"Message: {decision.message}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
