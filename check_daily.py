#!/usr/bin/env python3
"""check_daily.py (`gta6` Terminal command) — Status dashboard & gated trigger."""

import json
import pathlib
import subprocess
from datetime import datetime

from config_loader import get_config
from performance_gate import IST, evaluate_publish_gate


def _format_countdown(target_dt: datetime, now_dt: datetime) -> str:
    secs = max(0, int((target_dt - now_dt).total_seconds()))
    hrs, rem = divmod(secs, 3600)
    mins = rem // 60
    return f"{hrs}h {mins:02d}m"


def main() -> int:
    cfg = get_config()
    now_ist = datetime.now(IST)
    print(f"=== {cfg.niche_name.upper()} AUTOPILOT ({now_ist.strftime('%Y-%m-%d %I:%M %p IST')}) ===")

    # 1. Active jobs
    ps = subprocess.run(
        ["pgrep", "-fl", "daily_autopilot|clipper_engine|yt_uploader|review_ui"],
        capture_output=True,
        text=True,
    )
    running = [l for l in ps.stdout.strip().splitlines() if "pgrep" not in l]
    print(f"Active jobs: {len(running)}")
    for r in running:
        print(f"  -> {r}")

    # 2. Local state + live 24h -> 48h Performance Gate check
    state_p = pathlib.Path("autopilot_state.json")
    state = json.loads(state_p.read_text(encoding="utf-8")) if state_p.exists() else {}
    gate = evaluate_publish_gate(state=state, now_ist=now_ist, force_refresh=False)

    last_pub_str = (
        f"{gate.last_published_at.strftime('%Y-%m-%d %I:%M %p IST')} ({gate.hours_since_last:.1f}h ago)"
        if gate.last_published_at
        else "Unknown"
    )
    if gate.latest_views is not None and gate.baseline_views is not None:
        ratio_str = f"{gate.ratio:.2f}x" if gate.ratio is not None else "-"
        views_str = f"{gate.latest_views:,} views vs {gate.baseline_views:,} median baseline ({ratio_str})"
    else:
        views_str = "Unavailable offline"

    print("\n--- PERFORMANCE GATE DASHBOARD ---")
    print(f"Last Published Short : {last_pub_str}")
    print(f"Gate Decision        : {gate.decision} (source={gate.source}, fetched={gate.shorts_fetched})")
    print(f"Latest vs Baseline   : {views_str}")
    print(f"Next Allowed Window  : {gate.next_allowed_at.strftime('%Y-%m-%d %I:%M %p IST')}")
    print(f"Details              : {gate.message}")

    log_p = pathlib.Path("logs/autopilot.log")
    if log_p.exists():
        print("\n--- Last 6 Log Lines ---")
        for l in log_p.read_text(encoding="utf-8", errors="replace").splitlines()[-6:]:
            print(l)

    pending_p = pathlib.Path("pending_review.json")
    print("\n--- Action ---")
    if any("daily_autopilot" in r or "clipper_engine" in r or "review_ui" in r for r in running):
        log_abs = pathlib.Path(__file__).resolve().parent / "logs" / "autopilot.log"
        print(f"[RUNNING] Autopilot/Review UI active -> tail -f {log_abs}")
        return 0

    if gate.decision in {"WAIT_24H", "VIRAL_HOLD_48H"}:
        countdown = _format_countdown(gate.next_allowed_at, now_ist)
        print(f"[{gate.decision}] Cooldown active — {countdown} remaining until {gate.next_allowed_at.strftime('%Y-%m-%d %I:%M %p IST')}.")
        print("[SKIPPED] Zero clip generation and zero uploads triggered.")
        return 0

    if pending_p.exists():
        try:
            pdata = json.loads(pending_p.read_text(encoding="utf-8"))
            clips = pdata.get("clips") or []
            if clips and pathlib.Path(clips[0].get("file_path", "")).exists():
                print("[READY] Opening Review UI for pending Short...")
                return subprocess.run(["./.venv/bin/python", "daily_autopilot.py", "--review-only"]).returncode
        except Exception:
            pass

    print(f"[{gate.decision}] Launching daily_autopilot.py to prepare 1 elite trend-boosted Short...")
    return subprocess.run(["./.venv/bin/python", "daily_autopilot.py"]).returncode


if __name__ == "__main__":
    raise SystemExit(main())
