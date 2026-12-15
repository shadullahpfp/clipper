# Local Viral Clipper & YouTube Shorts Autopilot

**100% Local, ₹0 / \$0 API-Cost AI Video Clipper & YouTube Shorts Autopilot.**
Zero OpenAI API keys. Zero YouTube Data API quotas. Zero monthly SaaS fees.

Automatically discovers trending live streams & VODs for your niche, scores viral reaction peaks, renders 9:16 split-screen Shorts with facecam tracking + animated Hormozi captions via local `faster-whisper` and FFmpeg, guards channel reach with an adaptive **24h → 48h** YouTube performance gate, lets you review/swap clips in a local browser UI, and schedules strictly **1 locked Short** via Playwright Chrome.

---

## 7-Module Architecture

```mermaid
flowchart LR
  M1["1. Trend Radar<br/>trend_radar.py"] --> M2["2. Stream Finder<br/>stream_finder.py"]
  M2 --> M3["3. Virality & Split-Screen Engine<br/>clipper_engine.py"]
  M4["4. 24h→48h Algorithm Gate<br/>performance_gate.py"] --> M5["5. Timezone Scheduler & Review UI<br/>daily_autopilot.py + review_ui.py"]
  M3 --> M5
  M5 --> M6["6. Playwright Locked Uploader<br/>yt_uploader.py"]
  M7["7. 1-Word Terminal CLI<br/>check_daily.py / check_upload.py"] --> M4
  M7 --> M6
```

1. **`trend_radar.py`** — Scrapes YouTube's public autocomplete API (12h cache) for rising topic searches in your niche.
2. **`stream_finder.py`** — Discovers, filters (`>= 20m`, last 7 days, all languages), and ranks VODs/streams using `yt-dlp` + live trends.
3. **`clipper_engine.py`** — Scores viral peaks (heatmap, viewer timestamps, SFX/dialogue, trend boost), downloads 18s clips, crops facecam with MediaPipe/OpenCV, burns Romanized/translated Hormozi `.ass` captions via local `faster-whisper`, overlays your optional PNG brand logo or text watermark in single-pass FFmpeg, and classifies creator audience region (`IN` / `EN`).
4. **`performance_gate.py`** — Fetches your channel's `/shorts` view baseline (`yt-dlp`, zero API keys) and enforces a fail-closed `24h` minimum gap, extending to `48h` (`VIRAL_HOLD_48H`) whenever your newest Short hits `>= 2x` median baseline (`>= 1,000` views).
5. **`daily_autopilot.py` + `review_ui.py`** — Picks the #1 highest-scoring Short, isolates swaps in `backups/`, assigns audience-optimal slots (`13:30` / `17:30` for `IN`, `01:30` for `EN`), and serves an interactive popup on `http://127.0.0.1:8765` to edit titles or swap clips.
6. **`yt_uploader.py`** — Persistent Chrome (`chrome_profile`) headless uploader protected by mandatory `--only-file` lock, channel verification, `backups/` rejection, and a secondary `23.5h / 20m` schedule guard.
7. **`check_daily.py` + `check_upload.py` (`gta6` / `gta6up`)** — Terminal-only dashboard commands with zero hidden background daemons or LaunchAgents.

---

## Option 1: Setup in 2 Minutes with Antigravity (Recommended)

### Step 1
Create a new empty folder on your Desktop (for example, `ai-shorts-autopilot`) and open that folder in **Antigravity**.

### Step 2
Paste this complete setup prompt into Antigravity (replace `<repo-url>` with this repository's clone URL):

````text
Set up this 7-module Local AI Video Clipper & YouTube Shorts Autopilot in the current empty folder:

1. Clone <repo-url> into the current directory (`.`).
2. Verify system prerequisites: Python 3.10+, FFmpeg (check `libass` subtitle filter support), Node.js (for `yt-dlp` JS runtime), and Google Chrome. Report or install any missing CLI dependencies cleanly.
3. Create `./.venv`, install Python dependencies (`./.venv/bin/pip install -r requirements.txt`), and run `./.venv/bin/playwright install chromium`.
4. Copy `config.example.json` to `config.json` and `.env.example` to `.env`.
   Ask me BEFORE finishing for my:
   - Niche Name & 3–5 search seeds (`niche_name`, `trend_seeds`)
   - Channel Name (`channel_name` — exact YouTube Studio channel name)
   - YouTube Channel Handle (`youtube_channel_handle`, e.g. `@MyChannel`)
   - Optional Sponsorship/Brand Overlay: either path to a transparent PNG logo (`brand_logo_path`, setting `brand_logo_enabled: true`) OR optional `watermark_text`, OR leave `brand_logo_enabled: false` for clean unwatermarked Shorts.
   Save those settings in my gitignored `config.json` (and `.env` if needed).
5. Run `bash install_autopilot.sh` to register the Terminal-only CLI commands (`gta6` / `gta6up`, or pass `--alias <mycmd>`) with zero background LaunchAgents.
6. Run `./.venv/bin/python test_performance_gate.py` and confirm all unit tests pass.
7. Launch `./.venv/bin/python yt_uploader.py --connect-youtube` so Chrome opens to YouTube Studio for me to sign in once, then run `./.venv/bin/python check_daily.py` to confirm my gate dashboard works end-to-end without uploading.
````

---

## Option 2: Manual Terminal Setup

```bash
git clone <repo-url> ai-shorts-autopilot && cd ai-shorts-autopilot
python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt && ./.venv/bin/playwright install chromium
cp config.example.json config.json && cp .env.example .env
# Edit config.json -> channel_name, youtube_channel_handle, niche_name, trend_seeds, and optional brand_logo_path
bash install_autopilot.sh && source ~/.zshrc
./.venv/bin/python test_performance_gate.py && ./.venv/bin/python yt_uploader.py --connect-youtube
```

Run anytime from Terminal (never auto-posts in the background):

```bash
gta6       # Check 24h→48h algorithm gate & clip/review next Short when ready
gta6up     # Check status or safely upload the locked pending Short
```

> Want a niche-specific command name (e.g., `pods` & `podsup`)? Run `bash install_autopilot.sh --alias pods`.

---

## Plug Into Any Niche in 30 Seconds

Edit `"niche_name"`, `"trend_seeds"`, `"niche_search_queries"`, `"brand_logo_enabled"`, `"brand_logo_path"`, and `"watermark_text"` inside your gitignored `config.json`:

### Podcasts
```json
{
  "niche_name": "Podcast",
  "trend_seeds": ["podcast clips", "joe rogan ", "tech podcast ", "founder interview "],
  "niche_search_queries": ["ytsearch20:podcast full episode highlights", "ytsearch15:best podcast moments"],
  "brand_logo_enabled": true,
  "brand_logo_path": "./assets/your_logo.png"
}
```

### Tech & AI
```json
{
  "niche_name": "AI & Tech",
  "trend_seeds": ["ai news ", "apple keynote ", "coding agent ", "new laptop review "],
  "niche_search_queries": ["ytsearch20:tech review full video", "ytsearch15:ai developer keynote"],
  "brand_logo_enabled": true,
  "brand_logo_path": "",
  "watermark_text": "TECHCLIPS"
}
```

### Valorant
```json
{
  "niche_name": "Valorant",
  "trend_seeds": ["valorant clutch", "valorant radiant ", "valorant tenz ", "valorant highlights"],
  "niche_search_queries": ["ytsearch20:valorant ranked full vod", "ytsearch15:valorant pro stream highlights"],
  "brand_logo_enabled": false
}
```

- Missing `brand_logo_path` with blank `watermark_text` **never crashes** — the overlay stage is skipped cleanly.
- Setting `"brand_logo_enabled": true` with an existing transparent PNG overlays it cleanly centered on the split seam (`y=642`) or `"top-right"`.

---

## Troubleshooting & Disclaimer

- **FFmpeg subtitle burn (`libass`):** Run `./.venv/bin/python clipper_engine.py --dry-run` to verify FFmpeg, hardware encoding, Faster-Whisper, and MediaPipe locally.
- **YouTube Studio Login Reset:** Run `./.venv/bin/python yt_uploader.py --connect-youtube` anytime to sign into your persistent local browser profile.
- **Why `WAIT_24H` / `VIRAL_HOLD_48H` pauses uploads:** Rapid back-to-back Shorts suppress reach on newly posted Shorts. The gate protects momentum by enforcing `>= 24h` between uploads and extending up to `48h` when a Short exceeds `2x` median baseline views (`>= 1,000`).
- **Disclaimer:** Built for legitimate transformative clip editing and creator workflows. Always respect source creator permissions, fair use guidelines, and YouTube's Terms of Service.
