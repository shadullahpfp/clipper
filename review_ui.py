#!/usr/bin/env python3
"""
review_ui.py — Local interactive Chrome app popup to preview 1 pending 9:16
GTA 6 Short, edit title, swap rejected clips cleanly via backups/ or used_moments.json
(with automatic IN/EN timezone slot recalculation), or approve & schedule silently
using yt_uploader.py --only-file.
"""

import argparse
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse

import clipper_engine as ce
import daily_autopilot as da
import performance_gate as pg
from config_loader import get_config

_APP_CFG = get_config()
BASE_DIR = Path(__file__).resolve().parent
REJECTED_DIR = _APP_CFG.rejected_dir
HOST = "127.0.0.1"
PORT = 8765
IDLE_TIMEOUT_SECONDS = 1800  # auto-close orphaned server after 30 min inactivity

HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>__CHANNEL_NAME__ · Review Short</title>
<style>
  :root {
    --bg: #0b0d12;
    --card: #141822;
    --border: #252b3b;
    --text: #eef1f7;
    --muted: #8b95ad;
    --accent: #f5b932;
    --accent2: #2dd4bf;
    --danger: #ef4444;
    --ok: #22c55e;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", sans-serif;
    padding: 18px 22px 88px;
  }
  header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 14px;
    border-bottom: 1px solid var(--border);
    padding-bottom: 12px;
    gap: 12px;
  }
  header h1 {
    font-size: 18px;
    margin: 0;
    font-weight: 700;
    letter-spacing: -0.2px;
  }
  .badge-date {
    background: rgba(45, 212, 191, 0.14);
    color: var(--accent2);
    border: 1px solid rgba(45, 212, 191, 0.35);
    padding: 5px 12px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 600;
    white-space: nowrap;
  }
  .gate-banner {
    background: rgba(245, 185, 50, 0.12);
    color: var(--accent);
    border: 1px solid rgba(245, 185, 50, 0.35);
    padding: 8px 12px;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 600;
    max-width: 520px;
    margin: 0 auto 12px;
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .gate-banner.wait { background: rgba(239, 68, 68, 0.12); color: var(--danger); border-color: rgba(239, 68, 68, 0.35); }
  .gate-banner.viral { background: rgba(34, 197, 94, 0.12); color: var(--ok); border-color: rgba(34, 197, 94, 0.35); }
  .grid {
    display: grid;
    grid-template-columns: 1fr;
    max-width: 520px;
    margin: 0 auto;
  }
  .card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 12px;
    display: flex;
    flex-direction: column;
    gap: 10px;
    position: relative;
  }
  .card-top {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    color: var(--muted);
  }
  .badge-row {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
  }
  .slot-pill {
    background: rgba(245, 185, 50, 0.14);
    color: var(--accent);
    padding: 3px 9px;
    border-radius: 999px;
    font-weight: 600;
  }
  .score-pill {
    background: rgba(34, 197, 94, 0.14);
    color: var(--ok);
    padding: 3px 9px;
    border-radius: 999px;
    font-weight: 700;
  }
  .region-badge {
    padding: 3px 9px;
    border-radius: 999px;
    font-weight: 600;
    font-size: 11px;
  }
  .region-badge.in {
    background: rgba(249, 115, 22, 0.16);
    color: #fb923c;
    border: 1px solid rgba(249, 115, 22, 0.35);
  }
  .region-badge.en {
    background: rgba(56, 189, 248, 0.14);
    color: #38bdf8;
    border: 1px solid rgba(56, 189, 248, 0.35);
  }
  .trend-badge {
    background: rgba(255, 107, 107, 0.14);
    color: #ff6b6b;
    padding: 3px 9px;
    border-radius: 999px;
    font-weight: 600;
    font-size: 11px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 210px;
  }
  .video-wrap {
    position: relative;
    width: 100%;
    aspect-ratio: 9 / 16;
    max-height: 440px;
    background: #000;
    border-radius: 10px;
    overflow: hidden;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  video {
    width: 100%;
    height: 100%;
    object-fit: contain;
    background: #000;
  }
  .spinner-overlay {
    position: absolute;
    inset: 0;
    background: rgba(11, 13, 18, 0.84);
    display: none;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 10px;
    z-index: 5;
    text-align: center;
    padding: 16px;
  }
  .spinner-overlay.active { display: flex; }
  .spinner {
    width: 34px;
    height: 34px;
    border: 3px solid rgba(255,255,255,0.2);
    border-top-color: var(--accent);
    border-radius: 50%;
    animation: spin 0.8s linear infinite;
  }
  @keyframes spin { to { transform: rotate(360deg); } }
  .meta-line {
    font-size: 12px;
    color: var(--muted);
    display: flex;
    justify-content: space-between;
    gap: 8px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .meta-line strong { color: var(--text); font-weight: 600; }
  .title-box { display: flex; flex-direction: column; gap: 4px; }
  .title-header {
    display: flex;
    justify-content: space-between;
    font-size: 11px;
    color: var(--muted);
  }
  .char-count.over { color: var(--danger); font-weight: 700; }
  input.title-input {
    width: 100%;
    background: #0d1018;
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 8px 10px;
    font-size: 12.5px;
    outline: none;
  }
  input.title-input:focus { border-color: var(--accent2); }
  button {
    cursor: pointer;
    border: none;
    border-radius: 8px;
    font-weight: 600;
    font-size: 13px;
    padding: 9px 14px;
    transition: opacity 0.15s ease, transform 0.08s ease;
  }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  .btn-change {
    background: #232a3b;
    color: var(--text);
    border: 1px solid #353f57;
    width: 100%;
  }
  .btn-change:hover:not(:disabled) { background: #2d364d; }
  footer.bottom-bar {
    position: fixed;
    left: 0;
    right: 0;
    bottom: 0;
    background: rgba(16, 20, 30, 0.96);
    backdrop-filter: blur(10px);
    border-top: 1px solid var(--border);
    padding: 12px 24px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    z-index: 20;
  }
  .status-msg { font-size: 13px; color: var(--muted); }
  .actions { display: flex; gap: 10px; }
  .btn-cancel {
    background: transparent;
    color: var(--muted);
    border: 1px solid var(--border);
  }
  .btn-approve {
    background: var(--accent);
    color: #111;
    padding: 10px 20px;
  }
</style>
</head>
<body>
  <header>
    <h1>__CHANNEL_NAME__ · Short Review</h1>
    <div class="badge-date" id="headerSlot">Slot: __TARGET_SLOT__</div>
  </header>

  <div class="gate-banner" id="gateBanner" style="display:none;"></div>

  <main class="grid" id="grid"></main>

  <footer class="bottom-bar">
    <div class="status-msg" id="statusMsg">Preview Short, edit title (&lt;55 chars), or swap clip.</div>
    <div class="actions">
      <button class="btn-cancel" id="cancelBtn" onclick="cancelReview()">Cancel / Decide Later</button>
      <button class="btn-approve" id="approveBtn" onclick="approveAll()">Approve &amp; Schedule Short</button>
    </div>
  </footer>

<script>
let batchData = __INITIAL_JSON__;
let reviewHandled = false;

function escapeHtml(s) {
  return String(s || "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
}

function updateCounter(idx) {
  const inp = document.getElementById("title-" + idx);
  const cnt = document.getElementById("count-" + idx);
  if (!inp || !cnt) return;
  const len = inp.value.length;
  cnt.textContent = len + " / 54";
  cnt.className = "char-count" + (len > 54 || len === 0 ? " over" : "");
}

function renderGateBanner() {
  const banner = document.getElementById("gateBanner");
  if (!batchData.gate_decision) {
    banner.style.display = "none";
    return;
  }
  const decision = batchData.gate_decision;
  const latestStr = batchData.latest_views !== undefined && batchData.latest_views !== null ? Number(batchData.latest_views).toLocaleString() : "?";
  const baseStr = batchData.baseline_views !== undefined && batchData.baseline_views !== null ? Number(batchData.baseline_views).toLocaleString() : "500";
  let text = "";
  let cls = "";
  if (decision === "READY_24H") {
    text = `Gate: READY_24H · Latest Short ${latestStr} views vs baseline ${baseStr}`;
    cls = "viral";
  } else if (decision === "READY_48H_CAP") {
    text = `Gate: READY_48H_CAP · 48h cap reached · Latest Short ${latestStr} views vs baseline ${baseStr}`;
    cls = "viral";
  } else if (decision === "WAIT_24H") {
    text = `Gate: WAIT_24H · Cooldown active (latest ${latestStr} views vs ${baseStr})`;
    cls = "wait";
  } else if (decision === "VIRAL_HOLD_48H") {
    text = `Gate: VIRAL_HOLD_48H · Outperforming (${latestStr} vs ${baseStr} baseline)`;
    cls = "viral";
  }
  banner.textContent = text;
  banner.className = "gate-banner " + cls;
  banner.style.display = "flex";
}

function cardMarkup(clip) {
  const idx = clip.slot_index;
  const bust = Date.now();
  const isIn = (clip.streamer_region || "").toUpperCase() === "IN";
  const regionBadge = isIn
    ? `<span class="region-badge in">🇮🇳 Indian Streamer → Daytime IST</span>`
    : `<span class="region-badge en">🌍 English Streamer → 1:00–2:00 AM IST</span>`;
  const trendBadge = clip.trend_match
    ? `<span class="trend-badge">🔥 ${escapeHtml(clip.trend_match)}</span>`
    : ``;
  return `
    <div class="card" id="card-${idx}">
      <div class="card-top">
        <span class="slot-pill">${escapeHtml(clip.schedule_display)}</span>
        <span class="score-pill">${Number(clip.score).toFixed(1)}/100</span>
      </div>
      <div class="badge-row">
        ${regionBadge}
        ${trendBadge}
      </div>
      <div class="video-wrap">
        <video controls preload="metadata" src="/clips/${encodeURIComponent(clip.filename)}?t=${bust}"></video>
        <div class="spinner-overlay" id="spin-${idx}">
          <div class="spinner"></div>
          <div style="font-size:12px;color:#e2e8f0">Swapping clip &amp; recalculating timezone slot...</div>
        </div>
      </div>
      <div class="meta-line">
        <span><strong>${escapeHtml(clip.filename)}</strong></span>
        <span>${escapeHtml(clip.streamer)} · ${escapeHtml(clip.timestamps || "")}</span>
      </div>
      <div class="title-box">
        <div class="title-header">
          <span>YouTube Shorts Title (max 54 chars)</span>
          <span class="char-count" id="count-${idx}">0 / 54</span>
        </div>
        <input class="title-input" id="title-${idx}" maxlength="54"
               value="${escapeHtml(clip.yt_title)}"
               oninput="updateCounter(${idx})" />
      </div>
      <button class="btn-change" id="replace-${idx}" onclick="replaceClip(${idx})">Change Clip</button>
    </div>
  `;
}

function renderAll() {
  const grid = document.getElementById("grid");
  const clips = batchData.clips || [];
  grid.innerHTML = clips.map(cardMarkup).join("");
  clips.forEach(c => updateCounter(c.slot_index));
  if (clips.length > 0) {
    document.getElementById("headerSlot").textContent = "Slot: " + (clips[0].schedule_display || "");
  }
  renderGateBanner();
}

async function replaceClip(idx) {
  const spin = document.getElementById("spin-" + idx);
  const btn = document.getElementById("replace-" + idx);
  const approve = document.getElementById("approveBtn");
  spin.classList.add("active");
  btn.disabled = true;
  approve.disabled = true;
  document.getElementById("statusMsg").textContent = "Swapping clip and updating schedule window...";

  try {
    const res = await fetch("/api/replace", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({slot_index: idx})
    });
    const payload = await res.json();
    if (!res.ok || !payload.ok) {
      throw new Error(payload.error || "Failed to generate replacement clip");
    }
    const oldPos = batchData.clips.findIndex(c => c.slot_index === idx);
    if (oldPos >= 0) batchData.clips[oldPos] = payload.clip;
    renderAll();
    document.getElementById("statusMsg").textContent = "Loaded " + payload.clip.filename + " (" + payload.clip.schedule_display + ")";
  } catch (err) {
    alert("Change Clip failed: " + err.message);
    spin.classList.remove("active");
    btn.disabled = false;
    document.getElementById("statusMsg").textContent = "Replacement error: " + err.message;
  } finally {
    approve.disabled = false;
  }
}

async function approveAll() {
  const titles = (batchData.clips || []).map(c => {
    const inp = document.getElementById("title-" + c.slot_index);
    return {slot_index: c.slot_index, yt_title: inp ? inp.value.trim() : c.yt_title};
  });
  for (const t of titles) {
    if (!t.yt_title || t.yt_title.length > 54) {
      alert("Title must be 1..54 characters.");
      return;
    }
  }
  document.getElementById("approveBtn").disabled = true;
  document.getElementById("statusMsg").textContent = "Saving title & starting single-Short silent uploader...";
  try {
    reviewHandled = true;
    const res = await fetch("/api/approve", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({titles})
    });
    const payload = await res.json();
    if (!res.ok || !payload.ok) {
      reviewHandled = false;
      throw new Error(payload.error || "Approve failed");
    }
    document.getElementById("statusMsg").textContent = "Scheduling single Short silently! Closing window...";
    setTimeout(() => window.close(), 900);
  } catch (err) {
    alert("Approve failed: " + err.message);
    document.getElementById("approveBtn").disabled = false;
  }
}

async function cancelReview() {
  reviewHandled = true;
  try {
    await fetch("/api/cancel", {method: "POST"});
  } catch (_) {}
  window.close();
}

window.addEventListener("beforeunload", () => {
  if (!reviewHandled && navigator.sendBeacon) {
    navigator.sendBeacon("/api/cancel", "{}");
  }
});

renderAll();
</script>
</body>
</html>
"""

REPLACE_LOCK = threading.Lock()
APPROVE_LOCK = threading.Lock()
APPROVE_IN_PROGRESS = False
LAST_ACTIVITY_TS = time.time()


def _touch_activity() -> None:
    global LAST_ACTIVITY_TS
    LAST_ACTIVITY_TS = time.time()


def _load_pending_review() -> Dict[str, Any]:
    if not da.PENDING_REVIEW_FILE.exists():
        raise FileNotFoundError(f"Pending review batch not found: {da.PENDING_REVIEW_FILE}")
    return json.loads(da.PENDING_REVIEW_FILE.read_text(encoding="utf-8"))


def _save_pending_review(data: Dict[str, Any]) -> None:
    tmp = da.PENDING_REVIEW_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(da.PENDING_REVIEW_FILE)


def _move_to_rejected(clip_entry: Dict[str, Any]) -> None:
    REJECTED_DIR.mkdir(parents=True, exist_ok=True)
    for key in ["file_path", "json_path"]:
        raw = clip_entry.get(key)
        if not raw:
            continue
        src = Path(raw)
        if not src.exists():
            continue
        dst = REJECTED_DIR / src.name
        if dst.exists():
            dst = REJECTED_DIR / f"{src.stem}_{int(time.time())}{src.suffix}"
        shutil.move(str(src), str(dst))

    meta_path = BASE_DIR / "clips_metadata.json"
    fname = clip_entry.get("filename")
    if fname and meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(meta, dict) and fname in meta:
                del meta[fname]
                meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        except Exception:
            pass


def _replace_clip_at_slot(slot_index: int) -> Dict[str, Any]:
    with REPLACE_LOCK:
        pending = _load_pending_review()
        clips = pending.get("clips") or []
        pos = next((i for i, c in enumerate(clips) if c.get("slot_index") == slot_index), None)
        if pos is None:
            raise ValueError(f"Invalid slot_index: {slot_index}")

        old_clip = dict(clips[pos])
        vid = old_clip.get("video_id") or ce.extract_youtube_video_id(old_clip.get("source_url", ""))
        if vid and old_clip.get("start_sec") is not None and old_clip.get("end_sec") is not None:
            ce.record_used_moment(
                vid,
                float(old_clip["start_sec"]),
                float(old_clip["end_sec"]),
                status="rejected",
            )

        _move_to_rejected(old_clip)

        # Pop pre-rendered isolated backup from ~/Downloads/gta6/backups/ first if available
        backups = pending.get("backup_clips") or []
        new_clip: Optional[Dict[str, Any]] = None
        while backups:
            cand = backups.pop(0)
            cp = Path(cand.get("file_path") or "")
            if cp.exists():
                new_clip = da.move_clip_files_to_dir(cand, ce.OUTPUT_DIR)
                break

        if new_clip is None:
            preferred_urls: List[str] = []
            if old_clip.get("source_url"):
                preferred_urls.append(old_clip["source_url"])
            replacements = da.harvest_fresh_clips(
                target_count=1,
                preferred_urls=preferred_urls,
                min_score=90.0,
                backup_count=0,
            )
            if not replacements:
                raise RuntimeError("No fresh 90+ replacement clip found across available GTA 6 streams.")
            new_clip = dict(replacements[0])

        # Recompute region & schedule slot for swapped clip
        now_ist = datetime.now(da.IST)
        gate = pg.evaluate_publish_gate(now_ist=now_ist, force_refresh=False)
        region = new_clip.get("streamer_region") or ce.classify_streamer_region(
            streamer_name=new_clip.get("streamer", ""),
            detected_lang=new_clip.get("detected_lang", ""),
            title=new_clip.get("yt_title", ""),
            transcript=new_clip.get("hook_text", ""),
        )
        slot, disp = da.compute_region_schedule_slot(region, gate.last_published_at, now_ist=now_ist)

        new_clip["slot_index"] = slot_index
        new_clip["streamer_region"] = region
        new_clip["schedule_slot"] = slot
        new_clip["schedule_display"] = disp
        da._update_companion_clip_metadata(new_clip)

        clips[pos] = new_clip
        pending["clips"] = clips
        pending["backup_clips"] = backups
        pending["target_date"] = slot.split()[0]
        pending["schedule_slots"] = [slot]
        pending["schedule_slots_display"] = [disp]
        pending["streamer_region"] = region
        _save_pending_review(pending)
        return new_clip


def _apply_edited_titles_and_approve(edited_titles: List[Dict[str, Any]]) -> Dict[str, Any]:
    pending = _load_pending_review()
    clips = pending.get("clips") or []
    title_map = {int(t["slot_index"]): str(t.get("yt_title") or "").strip() for t in edited_titles}

    central_meta_path = BASE_DIR / "clips_metadata.json"
    central_meta = {}
    if central_meta_path.exists():
        try:
            central_meta = json.loads(central_meta_path.read_text(encoding="utf-8"))
        except Exception:
            central_meta = {}

    for c in clips[:1]:
        idx = int(c.get("slot_index", -1))
        if idx in title_map and title_map[idx]:
            raw_t = ce.censor_text(re.sub(r"\s+", " ", title_map[idx]).strip())
            if len(raw_t) > 54 or "#viral" in raw_t.lower():
                headline = raw_t.split("#")[0].strip()
                tags = [w for w in raw_t.split() if w.startswith("#") and w.lower() != "#viral"]
                niche_tag = "#" + (re.sub(r"[^A-Za-z0-9]", "", get_config().niche_name) or "Gaming")
                final_t = ce.format_clean_yt_title(headline, tags or ["#Shorts", niche_tag, "#Clips"])
            else:
                final_t = raw_t
            c["yt_title"] = final_t

            jp = Path(c.get("json_path") or (Path(c["file_path"]).with_suffix(".json")))
            if jp.exists():
                try:
                    sc = json.loads(jp.read_text(encoding="utf-8"))
                    sc["yt_title"] = final_t
                    sc["title"] = final_t
                    jp.write_text(json.dumps(sc, indent=2), encoding="utf-8")
                except Exception:
                    pass
            fname = c.get("filename")
            if fname and isinstance(central_meta, dict) and fname in central_meta:
                central_meta[fname]["title"] = final_t

    if isinstance(central_meta, dict) and central_meta:
        central_meta_path.write_text(json.dumps(central_meta, indent=2), encoding="utf-8")

    # Enforce cooldown & audience-region slot before scheduling
    now_ist = datetime.now(da.IST)
    gate = pg.evaluate_publish_gate(now_ist=now_ist, force_refresh=True)
    if gate.decision in {"WAIT_24H", "VIRAL_HOLD_48H"}:
        raise RuntimeError(f"Blocked by Performance Gate ({gate.decision}): {gate.message}")

    c0 = clips[0]
    region = c0.get("streamer_region") or ce.classify_streamer_region(
        streamer_name=c0.get("streamer", ""),
        detected_lang=c0.get("detected_lang", ""),
        title=c0.get("yt_title", ""),
        transcript=c0.get("hook_text", ""),
    )
    slot, disp = da.compute_region_schedule_slot(region, gate.last_published_at, now_ist=now_ist)
    c0["streamer_region"] = region
    c0["schedule_slot"] = slot
    c0["schedule_display"] = disp
    da._update_companion_clip_metadata(c0)

    pending["clips"] = [c0]
    pending["target_date"] = slot.split()[0]
    pending["schedule_slots"] = [slot]
    pending["schedule_slots_display"] = [disp]
    pending["approved_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")

    lock_fp = da.acquire_lock(da.UPLOAD_LOCK_FILE)
    if lock_fp is None:
        raise RuntimeError("Upload already in progress (upload.lock active).")

    _save_pending_review(pending)

    python_bin = str(BASE_DIR / ".venv" / "bin" / "python")
    if not os.path.exists(python_bin):
        python_bin = sys.executable
    try:
        os.set_inheritable(lock_fp.fileno(), True)
        subprocess.Popen(
            [python_bin, str(Path(__file__).resolve()), "--run-pending-upload", "--lock-fd", str(lock_fp.fileno())],
            cwd=str(BASE_DIR),
            start_new_session=True,
            pass_fds=(lock_fp.fileno(),),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    finally:
        lock_fp.close()
    return pending


class ReviewHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


class ReviewHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        pass

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_HEAD(self) -> None:
        _touch_activity()
        self._serve_video_or_404(head_only=True)

    def do_GET(self) -> None:
        _touch_activity()
        parsed = urlparse(self.path)
        if parsed.path in {"/", "/index.html"}:
            try:
                pending = _load_pending_review()
            except Exception as err:
                body = f"<html><body style='background:#0b0d12;color:#eee;font-family:sans-serif;padding:30px'><h2>Error</h2><p>{html.escape(str(err))}</p></body></html>".encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            slot_disp = (pending.get("schedule_slots_display") or [pending.get("target_date", "")])[0]
            doc = (
                HTML_TEMPLATE
                .replace("__CHANNEL_NAME__", html.escape(get_config().channel_name))
                .replace("__TARGET_SLOT__", html.escape(str(slot_disp)))
                .replace("__INITIAL_JSON__", json.dumps(pending))
            ).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(doc)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(doc)
            return

        if parsed.path.startswith("/clips/"):
            self._serve_video_or_404(head_only=False)
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

    def _serve_video_or_404(self, head_only: bool = False) -> None:
        parsed = urlparse(self.path)
        fname = unquote(parsed.path[len("/clips/"):]).strip("/")
        if not fname or "/" in fname or "\\" in fname or ".." in fname:
            self.send_error(HTTPStatus.FORBIDDEN, "Invalid filename")
            return

        clip_path = (ce.OUTPUT_DIR / fname).resolve()
        out_root = ce.OUTPUT_DIR.resolve()
        if not str(clip_path).startswith(str(out_root) + os.sep) or not clip_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Clip not found")
            return

        size = clip_path.stat().st_size
        ctype, _ = mimetypes.guess_type(str(clip_path))
        ctype = ctype or "video/mp4"

        range_hdr = self.headers.get("Range")
        start = 0
        end = size - 1
        status = HTTPStatus.OK

        if range_hdr:
            m = re.match(r"bytes=(\d*)-(\d*)", range_hdr.strip())
            if m:
                s_str, e_str = m.group(1), m.group(2)
                if s_str:
                    start = int(s_str)
                    end = int(e_str) if e_str else size - 1
                elif e_str:
                    suffix_len = int(e_str)
                    start = max(0, size - suffix_len)
                    end = size - 1
                if start >= size or end < start:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                status = HTTPStatus.PARTIAL_CONTENT

        chunk_len = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(chunk_len))
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()

        if head_only:
            return

        try:
            with open(clip_path, "rb") as f:
                f.seek(start)
                remaining = chunk_len
                while remaining > 0:
                    buf = f.read(min(65536, remaining))
                    if not buf:
                        break
                    self.wfile.write(buf)
                    remaining -= len(buf)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self) -> None:
        _touch_activity()
        parsed = urlparse(self.path)
        if parsed.path == "/api/replace":
            try:
                body = self._read_json_body()
                idx = int(body["slot_index"])
                new_clip = _replace_clip_at_slot(idx)
                self._send_json(HTTPStatus.OK, {"ok": True, "clip": new_clip})
            except Exception as err:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(err)})
            return

        if parsed.path == "/api/approve":
            global APPROVE_IN_PROGRESS
            with APPROVE_LOCK:
                if APPROVE_IN_PROGRESS:
                    self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": "Approval already in progress."})
                    return
                APPROVE_IN_PROGRESS = True
            try:
                body = self._read_json_body()
                _apply_edited_titles_and_approve(body.get("titles") or [])
                self._send_json(HTTPStatus.OK, {"ok": True})
            except RuntimeError as conflict_err:
                with APPROVE_LOCK:
                    APPROVE_IN_PROGRESS = False
                self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": str(conflict_err)})
                return
            except Exception as err:
                with APPROVE_LOCK:
                    APPROVE_IN_PROGRESS = False
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(err)})
                return
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        if parsed.path == "/api/cancel":
            self._send_json(HTTPStatus.OK, {"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Unknown endpoint")


def _open_app_popup(url: str) -> None:
    try:
        res = subprocess.run(
            ["open", "-na", "Google Chrome", "--args", f"--app={url}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if res.returncode != 0:
            subprocess.run(["open", url], check=False)
    except Exception:
        subprocess.run(["open", url], check=False)


def main() -> int:
    parser = argparse.ArgumentParser(description="Interactive GTA 6 Short review & swap popup.")
    parser.add_argument("--no-browser", action="store_true", help="Start HTTP server without opening Chrome popup")
    parser.add_argument("--run-pending-upload", action="store_true", help="Internal worker flag: execute single-file --bg-silent upload for approved pending_review.json")
    parser.add_argument("--lock-fd", type=int, default=None, help="Internal inherited upload.lock file descriptor")
    args = parser.parse_args()

    if args.run_pending_upload:
        pending = _load_pending_review()
        ok = da.schedule_pending_clips_now(pending, inherited_lock_fd=args.lock_fd)
        return 0 if ok else 1

    if not da.PENDING_REVIEW_FILE.exists():
        print(f"[ERROR] Missing {da.PENDING_REVIEW_FILE}. Run `gta6` when Performance Gate is ready.")
        return 1

    server = ReviewHTTPServer((HOST, PORT), ReviewHandler)
    url = f"http://{HOST}:{PORT}"
    print(f"[INFO] Review UI running at {url}")

    stop_watchdog = threading.Event()

    def _idle_watchdog() -> None:
        while not stop_watchdog.wait(15):
            if time.time() - LAST_ACTIVITY_TS >= IDLE_TIMEOUT_SECONDS:
                try:
                    server.shutdown()
                except Exception:
                    pass
                break

    threading.Thread(target=_idle_watchdog, daemon=True).start()

    if not args.no_browser:
        threading.Timer(0.4, _open_app_popup, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_watchdog.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
