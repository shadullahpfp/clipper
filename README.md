<div align="center">

<img src="assets/hero_banner.png" width="100%" alt="GTA VI & AI Shorts Autopilot — 100% Local Zero-API Video Clipper" />

<br/><br/>

[![Zero API Cost](https://img.shields.io/badge/API%20Cost-%240%20%2F%20%E2%82%B90-059669?style=flat-square&labelColor=F1F5F9)](https://github.com/shadullahpfp/clipper)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-0284C7?style=flat-square&labelColor=F1F5F9)](https://www.python.org/)
[![Antigravity Ready](https://img.shields.io/badge/Antigravity-2--Min%20Setup-4F46E5?style=flat-square&labelColor=F1F5F9)](#-option-1-2-minute-setup-with-antigravity-recommended)
[![7 Local Modules](https://img.shields.io/badge/Pipeline-7%20Local%20Modules-E11D48?style=flat-square&labelColor=F1F5F9)](#-7-module-architecture)
[![MIT License](https://img.shields.io/badge/License-MIT-0F172A?style=flat-square&labelColor=F1F5F9)](LICENSE)

**100% Local, \$0 / ₹0 API-Cost AI Video Clipper & YouTube Shorts Autopilot.**  
Zero OpenAI API keys. Zero YouTube Data API quotas. Zero monthly SaaS subscriptions.

[🎬 Live Clips](#-live-auto-edited-viral-clips-showcase) · [📺 Review UI](#-interactive-local-review-ui-popup) · [📈 Algorithm Gate](#-adaptive-24h--48h-algorithm-gate) · [🧩 Architecture](#-7-module-architecture) · [🚀 2-Min Setup](#-option-1-2-minute-setup-with-antigravity-recommended) · [💻 Manual Setup](#-option-2-manual-terminal-setup) · [🎨 Any Niche & Logo](#-plug-into-any-niche--custom-watermark)

</div>

---

## 🎬 Live Auto-Edited Viral Clips Showcase

Every Short below was auto-discovered from live YouTube VODs, scored (`>= 90/100`), facecam-cropped via OpenCV (with optional MediaPipe), subtitled locally with `faster-whisper`, and rendered in a single FFmpeg pass — with zero paid APIs:

<div align="center">
<table>
  <tr>
    <td align="center" width="270">
      <img src="assets/demos/viral_clip_1.gif" width="240" alt="Techno Gamerz Bus Heist Auto-Edited Viral Short" /><br/>
      <strong>Techno Gamerz · Bus Heist</strong><br/>
      <sub><code>100/100 Virality · IN Daytime Slot</code></sub>
    </td>
    <td align="center" width="270">
      <img src="assets/demos/viral_clip_2.gif" width="240" alt="SteveTheGamer55 Highway Crash Auto-Edited Viral Short" /><br/>
      <strong>SteveTheGamer55 · Highway Crash</strong><br/>
      <sub><code>98.5/100 · Hormozi Captions</code></sub>
    </td>
    <td align="center" width="270">
      <img src="assets/demos/viral_clip_3.gif" width="240" alt="ohnePixel Rooftop Stealth Auto-Edited Viral Short" /><br/>
      <strong>ohnePixel · Rooftop Stealth</strong><br/>
      <sub><code>99.5/100 · Custom Brand Slot</code></sub>
    </td>
  </tr>
</table>
</div>

---

## 📺 Interactive Local Review UI Popup

Before anything touches YouTube Studio, `review_ui.py` opens a clean local browser popup at `http://127.0.0.1:8765` so you inspect, tweak, or swap the selected Short in seconds:

<div align="center">
  <img src="assets/demos/review_ui_preview.png" width="840" alt="Interactive Local Review UI Popup at http://127.0.0.1:8765" />
</div>

<br/>

- **Single-Short focus (`--only-file` lock):** Only the `#1` highest-scoring clip enters the review card and passes `--only-file <filename> --max-uploads 1` to `yt_uploader.py`, preventing multi-clip or backup dumps.
- **Live `Trend Match` scoring:** Displays the matched live YouTube autocomplete trend badge alongside the `90+` virality score and active `24h -> 48h` Performance Gate status banner.
- **54-char YouTube title editor:** Includes a real-time `0 / 54` character counter right above the video player so Shorts titles stay punchy and untruncated on mobile feeds.
- **`IN` (`13:30` / `17:30` IST) vs `EN` (`01:30` IST) audience timezone targeting:** Automatically classifies creator language/region and locks the highest-reach publish slot for that audience.
- **`Change Clip` swap from `backups/`:** One click swaps in an isolated backup render from `backups/` (or generates a fresh unseen moment via `used_moments.json`) and recalculates the `IN` / `EN` slot automatically.

---

## 📈 Adaptive 24h → 48h Algorithm Gate

<div align="center">
  <img src="assets/demos/algorithm_gate.png" width="840" alt="gta6 CLI Adaptive 24h to 48h Performance Gate Output" />
</div>

<br/>

| Capability | Paid Clipping SaaS / Spam Bots | Local AI Shorts Autopilot (`clipper`) |
| :--- | :--- | :--- |
| **Monthly API & SaaS Cost** | \$29–\$99/mo + OpenAI/API billing | **\$0 / ₹0** (runs 100% locally on CPU / Apple Silicon) |
| **Publishing Cadence** | Blind daily timers spam over hot Shorts | **Adaptive 24h → 48h Gate** (`VIRAL_HOLD_48H` at `>= 2.0x` median views) |
| **Audience Timezone Intelligence** | Static or random publish hours | **IN (`13:30` / `17:30` IST) vs. EN (`01:30` IST)** creator classification |
| **Duplicate / Accidental Uploads** | Re-clips same timestamps or bulk dumps | **`used_moments.json` + `--only-file` lock** (`--max-uploads 1` enforced) |
| **Silent Background Spam** | Unsupervised cloud crons post broken edits | **Terminal-only CLI (`gta6` / `gta6up`) + Local Review UI (`127.0.0.1:8765`)** |

---

## 🧩 7-Module Architecture

```mermaid
flowchart LR
  M1["1. Trend Radar<br/>trend_radar.py"] --> M2["2. Stream Finder<br/>stream_finder.py"]
  M2 --> M3["3. Virality Engine<br/>clipper_engine.py"]
  M4["4. 24h→48h Algorithm Gate<br/>performance_gate.py"] --> M5["5. Scheduler & Review UI<br/>daily_autopilot.py + review_ui.py"]
  M3 --> M5
  M5 --> M6["6. Locked Uploader<br/>yt_uploader.py"]
  M7["7. Terminal CLI<br/>check_daily.py / check_upload.py"] --> M4
  M7 --> M6
```

<details>
<summary><b>📂 Click to inspect all 7 core modules</b></summary>

1. **`trend_radar.py`** — Queries YouTube's public autocomplete endpoint (cached locally for 12 hours in `trend_cache.json`) to score rising search demand across your `trend_seeds`.
2. **`stream_finder.py`** — Discovers, filters (`>= 20m` or active live DVR streams within the last 7 days across all languages), and ranks VODs using `yt-dlp` boosted by live trends while skipping exhausted IDs in `processed_streams.json`.
3. **`clipper_engine.py`** — Scores peak viral moments (YouTube heatmaps, comment timestamps, audio energy spikes, trend bonuses), extracts clean 15–20s slices, crops streamer facecams with built-in OpenCV Haar/contour detection (plus optional MediaPipe on Python 3.10–3.12), burns Romanized/translated Hormozi `.ass` captions via local `faster-whisper`, overlays your optional PNG brand logo or text watermark in single-pass FFmpeg, and classifies creator region (`IN` vs. `EN`).
4. **`performance_gate.py`** — Checks your channel's `/shorts` view baseline via `yt-dlp` (zero API quotas), fails closed below `24h` (`WAIT_24H`), holds up to `48h` when your latest Short hits `>= 2.0x` median baseline (`>= 1,000` views), and unlocks cleanly at `READY_24H` or `READY_48H_CAP`.
5. **`daily_autopilot.py` + `review_ui.py`** — Selects strictly the `#1` highest-scoring Short, isolates alternate clips inside `backups/`, calculates audience-optimal IST slots (`13:30` / `17:30` for `IN` creators, `01:30` for `EN` creators), and serves the interactive approval popup at `http://127.0.0.1:8765`.
6. **`yt_uploader.py`** — Drives a persistent Chrome profile in headless mode (`--bg-silent`) guarded by mandatory `--only-file` locking (`--max-uploads 1`), `backups/` rejection, `ffprobe` max `25.0s` check, YouTube Studio channel verification, and a secondary `23.5h / 20m` schedule safety check.
7. **`check_daily.py` / `check_upload.py` (`gta6` / `gta6up`)** — Terminal-only entrypoints with zero background `LaunchAgent` timers or hidden crons.

</details>

---

## 🚀 Option 1: 2-Minute Setup with Antigravity (Recommended)

### Step 1
Create a new empty folder (e.g., `clipper-autopilot` or `gta6-clipper`) and open it inside **Antigravity**.

### Step 2
Copy and paste this complete setup prompt into Antigravity:

````text
Set up this 7-module Local AI Video Clipper & YouTube Shorts Autopilot in the current empty folder:

1. Clone https://github.com/shadullahpfp/clipper.git directly into the current empty folder (no nested `clipper/` subfolder): `git clone https://github.com/shadullahpfp/clipper.git .`
2. Verify system prerequisites: Python 3.10–3.14 (`python3`), FFmpeg (confirm `libass` subtitle filter support), Node.js (for `yt-dlp` JS runtime), and Google Chrome. Install or report any missing prerequisites cleanly.
3. Create `./.venv` and install universal dependencies in one clean pass (`python3 -m venv .venv && ./.venv/bin/pip install --upgrade pip && ./.venv/bin/pip install -r requirements.txt && (./.venv/bin/python -c "import faster_whisper" 2>/dev/null || ./.venv/bin/pip install --no-deps faster-whisper) && ./.venv/bin/playwright install chromium`). Do NOT try to force-install `mediapipe` on Python 3.13/3.14 — built-in OpenCV facecam detection runs automatically.
4. Copy `config.example.json` to `config.json` and `.env.example` to `.env`, then **STOP & ASK ME FIRST** (wait for my answers before editing `config.json` or running Steps 5–7):
   1. Niche Name & 3–5 search seeds (`niche_name`, `trend_seeds`)
   2. Channel Name (`channel_name` — exact YouTube Studio channel name)
   3. YouTube Channel Handle (`youtube_channel_handle`, e.g. `@YourChannel`)
   4. Custom PNG Brand Logo / Text Watermark / Clean Off: either a PNG logo path (`brand_logo_enabled: true` + `brand_logo_path`), OR text watermark (`watermark_text`), OR `brand_logo_enabled: false` for clean unwatermarked Shorts.
   Save these values into my gitignored `config.json` (and `.env` if needed).
5. Run `bash install_autopilot.sh` to register the Terminal-only CLI commands (`gta6` / `gta6up`, or `--alias <cmd>`) with zero background LaunchAgents.
6. Run `./.venv/bin/python test_performance_gate.py` and verify all 7 unit tests pass.
7. Run `./.venv/bin/python yt_uploader.py --connect-youtube` so I can sign into YouTube Studio once, then run `./.venv/bin/python check_daily.py` (`gta6`) to verify the Performance Gate dashboard end-to-end without uploading.
````

---

## 💻 Option 2: Manual Terminal Setup

<details>
<summary><b>⌨️ Click to expand manual Terminal setup commands</b></summary>

```bash
git clone https://github.com/shadullahpfp/clipper.git clipper-autopilot && cd clipper-autopilot
python3 -m venv .venv && ./.venv/bin/pip install --upgrade pip && ./.venv/bin/pip install -r requirements.txt
./.venv/bin/python -c "import faster_whisper" 2>/dev/null || ./.venv/bin/pip install --no-deps faster-whisper
./.venv/bin/playwright install chromium
cp config.example.json config.json && cp .env.example .env
# Edit config.json -> niche_name, trend_seeds, channel_name, youtube_channel_handle, brand_logo_enabled / brand_logo_path / watermark_text
bash install_autopilot.sh && source ~/.zshrc
./.venv/bin/python test_performance_gate.py
./.venv/bin/python yt_uploader.py --connect-youtube
gta6   # Checks Performance Gate -> clips 1 top Short -> opens Review UI -> schedules 1 locked upload
```

> Want custom shell commands (e.g., `pods` & `podsup`)? Run `bash install_autopilot.sh --alias pods`.

</details>

---

## 🎨 Plug Into Any Niche & Custom Watermark

<details>
<summary><b>⚡ Switch niches (Podcasts, AI & Tech, Valorant) and configure PNG logos or clean mode in 30 seconds</b></summary>

All channel, niche, and watermark settings live inside your gitignored `config.json` (never hardcoded in Python):

#### Watermark & Brand Logo Modes
- **PNG Brand Logo:** Set `"brand_logo_enabled": true`, `"brand_logo_path": "./assets/your_logo.png"`, and `"watermark_position": "center-seam"` (or `"top-right"`). Scaled cleanly up to `280px` wide at `y=642` on the split seam.
- **Text Watermark:** Set `"brand_logo_enabled": true`, `"brand_logo_path": ""`, and `"watermark_text": "YOURBRAND"`.
- **Clean Unwatermarked Mode (Default):** Keep `"brand_logo_enabled": false` — if `brand_logo_path` is missing and `watermark_text` is empty, the overlay stage skips gracefully with zero errors.

#### Ready-to-Use Niche Snippets (`config.json`)

**Podcasts:**
```json
{
  "niche_name": "Podcasts",
  "trend_seeds": ["podcast clips", "founder interview ", "tech podcast ", "viral podcast "],
  "niche_search_queries": ["ytsearch20:podcast full episode highlights", "ytsearch15:best podcast moments"],
  "brand_logo_enabled": true,
  "brand_logo_path": "./assets/your_logo.png"
}
```

**AI & Tech:**
```json
{
  "niche_name": "AI & Tech",
  "trend_seeds": ["ai news ", "coding agent ", "apple keynote ", "new laptop review "],
  "niche_search_queries": ["ytsearch20:ai developer keynote", "ytsearch15:tech review full video"],
  "brand_logo_enabled": true,
  "brand_logo_path": "",
  "watermark_text": "TECHCLIPS"
}
```

**Valorant:**
```json
{
  "niche_name": "Valorant",
  "trend_seeds": ["valorant clutch", "valorant radiant ", "valorant tenz ", "valorant highlights"],
  "niche_search_queries": ["ytsearch20:valorant ranked full vod", "ytsearch15:valorant pro stream highlights"],
  "brand_logo_enabled": false
}
```

</details>

---

## 🔧 Troubleshooting & Disclaimer

<details>
<summary><b>🛠️ Common diagnostics, YouTube login refresh, daemon cleanup & fair-use notice</b></summary>

- **Verify FFmpeg (`libass`), hardware encoder, Whisper & Face Detection:** Run `./.venv/bin/python clipper_engine.py --dry-run` to execute a local 3-second test render inside a temporary directory (automatically uses OpenCV Haar Cascades when optional `mediapipe` is absent).
- **Refresh YouTube Studio Session:** Run `./.venv/bin/python yt_uploader.py --connect-youtube` whenever your persistent Chrome profile (`chrome_profile/`) needs a fresh sign-in.
- **Check or Trigger the Locked Pending Upload:** Run `gta6up` (`./.venv/bin/python check_upload.py`) to inspect active upload jobs, gate state, or upload strictly the approved pending Short in `pending_review.json`.
- **Remove Legacy Background Timers (macOS):** Run `bash uninstall_autopilot.sh` anytime to ensure zero background `LaunchAgent` plists remain active.
- **Disclaimer:** Intended for transformative commentary, highlights, and personal creator workflows. Always respect source creator permissions, fair-use principles, and YouTube's Terms of Service.

</details>

---

<div align="center">

If this zero-API local autopilot saves you hours every week, **consider giving it a ⭐ on [GitHub](https://github.com/shadullahpfp/clipper)!**

Built by [@shadullahpfp](https://github.com/shadullahpfp) · [Repository](https://github.com/shadullahpfp/clipper) · [MIT License](LICENSE)

</div>
