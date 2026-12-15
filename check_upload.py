#!/usr/bin/env python3
"""check_upload.py (`gta6up` Terminal command) — Hard single-Short upload helper."""

import json
import pathlib
import subprocess
import sys
from datetime import datetime, timedelta

import clipper_engine as ce
import daily_autopilot as da
from config_loader import get_config
from performance_gate import IST, evaluate_publish_gate


def main() -> int:
    cfg = get_config()
    now_ist = datetime.now(IST)
    print(f"=== UPLOAD STATUS CHECK ({now_ist.strftime('%Y-%m-%d %I:%M %p IST')}) ===")

    # 1. Check active upload/browser processes
    prof_pat = cfg.chrome_profile_dir.name
    ps = subprocess.run(
        ["pgrep", "-fl", f"yt_uploader|run-pending-upload|{prof_pat}"],
        capture_output=True,
        text=True,
    )
    procs = [l for l in ps.stdout.strip().splitlines() if "pgrep" not in l and "check_upload.py" not in l]

    log_p = pathlib.Path("logs/autopilot.log")
    recent_logs = log_p.read_text(encoding="utf-8", errors="replace").splitlines()[-10:] if log_p.exists() else []

    if procs:
        joined = "\n".join(procs)
        mode = "SILENT (--bg-silent)" if "--bg-silent" in joined or "--headless" in joined else "VISIBLE CHROME"
        print(f"[RUNNING] Upload active | Mode: {mode}")
        for p in procs:
            print(f"  -> {p}")
        if recent_logs:
            print("\n--- Live Log (Last 10 lines) ---")
            print("\n".join(recent_logs))
        return 0

    print("[STOPPED] No active upload process running.")

    st_p = pathlib.Path("autopilot_state.json")
    state = json.loads(st_p.read_text(encoding="utf-8")) if st_p.exists() else {}

    gate = evaluate_publish_gate(state=state, now_ist=now_ist, force_refresh=False)
    print(f"\n=== PERFORMANCE GATE ===")
    print(f"Decision : {gate.decision}")
    print(f"Message  : {gate.message}")

    pr_p = pathlib.Path("pending_review.json")
    if not pr_p.exists():
        print(f"\n[NO PENDING FILE] No pending_review.json | Last Status: {state.get('last_status')} | Last Published: {state.get('last_published_at')}")
        if state.get("last_error"):
            print("Last Error:", state.get("last_error"))
        return 0

    pdata = json.loads(pr_p.read_text(encoding="utf-8"))
    raw_clips = pdata.get("clips") or []
    if not raw_clips:
        print("\n[EMPTY] pending_review.json contains no primary clip.")
        return 0

    target_clip = dict(raw_clips[0])
    target_filename = target_clip.get("filename", "")
    if not target_filename:
        print("\n[ERROR] Missing filename in pending_review.json.")
        return 1

    ul_p = pathlib.Path("uploaded_log.json")
    ul_data = json.loads(ul_p.read_text(encoding="utf-8")) if ul_p.exists() else {"uploaded_clips": {}}
    logged = ul_data.get("uploaded_clips") or {}
    if isinstance(logged.get(target_filename), dict) and logged[target_filename].get("status") == "scheduled":
        print(f"\n[ALREADY SCHEDULED] {target_filename} already in uploaded_log.json. Cleaning up backups & pending file...")
        da.cleanup_unused_backups(pdata.get("backup_clips") or [])
        pr_p.unlink(missing_ok=True)
        return 0

    if gate.decision in {"WAIT_24H", "VIRAL_HOLD_48H"}:
        print(f"\n[BLOCKED] Gate decision is {gate.decision}; refusing upload until {gate.next_allowed_at.strftime('%Y-%m-%d %I:%M %p IST')}.")
        return 0

    # Recompute/validate audience-aware region slot for the locked 1 clip
    region = target_clip.get("streamer_region") or ce.classify_streamer_region(
        streamer_name=target_clip.get("streamer", ""),
        detected_lang=target_clip.get("detected_lang", ""),
        title=target_clip.get("yt_title", ""),
        transcript=target_clip.get("hook_text", ""),
    )
    slot, disp = da.compute_region_schedule_slot(region, gate.last_published_at, now_ist=now_ist)
    existing_slot = str(target_clip.get("schedule_slot") or "").strip()
    if existing_slot:
        try:
            ex_dt = datetime.strptime(existing_slot, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
            cooldown_ok = (gate.last_published_at is None) or (ex_dt >= gate.last_published_at + timedelta(hours=cfg.gate_min_hours))
            lead_ok = ex_dt >= now_ist + timedelta(minutes=25)
            in_ok = (region == "IN" and (ex_dt.hour, ex_dt.minute) in set(cfg.in_slots))
            en_ok = (region == "EN" and ex_dt.hour == int(cfg.en_slots.get("window_start_hour", 1)))
            if cooldown_ok and lead_ok and (in_ok or en_ok):
                slot = existing_slot
                disp = ex_dt.strftime("%Y-%m-%d %I:%M %p IST")
        except Exception:
            pass

    target_clip["streamer_region"] = region
    target_clip["schedule_slot"] = slot
    target_clip["schedule_display"] = disp
    da._update_companion_clip_metadata(target_clip)

    print(f"\n[LOCKED SINGLE UPLOAD] File: {target_filename} | Region: {region} | Slot: {slot} ({disp})")
    cmd = [
        "./.venv/bin/python",
        "yt_uploader.py",
        "--bg-silent",
        "--only-file",
        target_filename,
        "--max-uploads",
        "1",
        "--schedule-slots",
        slot,
    ]
    res = subprocess.run(cmd)
    ul_data = json.loads(ul_p.read_text(encoding="utf-8")) if ul_p.exists() else {"uploaded_clips": {}}
    entry = (ul_data.get("uploaded_clips") or {}).get(target_filename)
    if res.returncode == 0 and isinstance(entry, dict) and entry.get("status") == "scheduled":
        sched_dt = datetime.strptime(slot, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        state["last_published_at"] = sched_dt.isoformat()
        state["last_run_ist_date"] = now_ist.strftime("%Y-%m-%d")
        state["last_target_date"] = slot.split()[0]
        state["last_status"] = "scheduled"
        state["last_scheduled_at"] = now_ist.isoformat()
        state.pop("last_error", None)
        state.setdefault("scheduled_batches", []).append({
            "target_date": slot.split()[0],
            "slots": [slot],
            "clips": [target_filename],
            "region": region,
            "scheduled_at": now_ist.isoformat(),
        })
        st_p.write_text(json.dumps(state, indent=2), encoding="utf-8")
        da.cleanup_unused_backups(pdata.get("backup_clips") or [])
        pr_p.unlink(missing_ok=True)
        print(f"\n[SUCCESS] Scheduled {target_filename} ({region}) for {disp}; cleaned up backups.")
        return 0

    print(f"\n[ERROR] Upload did not confirm for {target_filename}. Check logs/autopilot.log or upload_error.png.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
