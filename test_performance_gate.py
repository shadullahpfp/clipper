"""
Unit tests for adaptive 24h->48h performance gate, IN/EN region scheduling,
and yt_uploader --only-file hard single-clip lock & safety guard.
Run with: ./.venv/bin/python test_performance_gate.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import clipper_engine as ce
import config_loader as cl
import daily_autopilot as da
import performance_gate as pg
import yt_uploader as yu


def make_short(vid: str, title: str, views: int, release_ts: datetime | None) -> pg.ShortMetadata:
    return pg.ShortMetadata(
        video_id=vid,
        title=title,
        view_count=views,
        release_timestamp=release_ts,
    )


def test_wait_24h_from_local_even_if_yt_offline():
    """WAIT_24H blocks when <24h from local_ts even if live YouTube fetch fails/returns empty."""
    now = datetime(2026, 12, 16, 10, 0, 0, tzinfo=pg.IST)
    local_last = datetime(2026, 12, 15, 20, 0, 0, tzinfo=pg.IST)  # 14h ago
    state = {"last_published_at": local_last.isoformat()}
    ul = {"uploaded_clips": {}}

    gate = pg.evaluate_publish_gate(
        state=state,
        now_ist=now,
        live_shorts=[],
        uploaded_log=ul,
        yt_fetch_ok=False,
    )
    assert gate.decision == "WAIT_24H", f"Expected WAIT_24H, got {gate.decision}"
    assert abs(gate.hours_since_last - 14.0) < 0.01
    assert gate.next_allowed_at == local_last + timedelta(hours=24)
    print("✓ test_wait_24h_from_local_even_if_yt_offline passed")


def test_wait_24h_from_yt_even_if_local_missing_or_stale():
    """WAIT_24H blocks when <24h since live_yt_ts even when local state is missing or 72h old."""
    now = datetime(2026, 12, 16, 10, 0, 0, tzinfo=pg.IST)
    stale_local = datetime(2026, 12, 12, 10, 0, 0, tzinfo=pg.IST)  # 96h ago
    yt_recent_ist = datetime(2026, 12, 15, 22, 0, 0, tzinfo=pg.IST)  # 12h ago

    state_stale = {"last_published_at": stale_local.isoformat()}
    state_empty = {}
    ul = {"uploaded_clips": {}}
    shorts = [
        make_short("new1", "Newest", 120, yt_recent_ist.astimezone(timezone.utc)),
        *[make_short(f"old{i}", f"Old {i}", 500, None) for i in range(10)],
    ]

    for st_name, st in [("stale", state_stale), ("empty", state_empty)]:
        gate = pg.evaluate_publish_gate(
            state=st,
            now_ist=now,
            live_shorts=shorts,
            uploaded_log=ul,
            yt_fetch_ok=True,
        )
        assert gate.decision == "WAIT_24H", f"[{st_name}] Expected WAIT_24H, got {gate.decision}"
        assert gate.last_published_at == yt_recent_ist
        assert abs(gate.hours_since_last - 12.0) < 0.01
    print("✓ test_wait_24h_from_yt_even_if_local_missing_or_stale passed")


def test_fail_closed_when_both_missing_and_yt_failed():
    """Never bypass 24h cooldown if offline and local_ts is missing."""
    now = datetime(2026, 12, 16, 10, 0, 0, tzinfo=pg.IST)
    gate = pg.evaluate_publish_gate(
        state={},
        now_ist=now,
        live_shorts=[],
        uploaded_log={"uploaded_clips": {}},
        yt_fetch_ok=False,
    )
    assert gate.decision == "WAIT_24H", f"Expected fail-closed WAIT_24H, got {gate.decision}"
    print("✓ test_fail_closed_when_both_missing_and_yt_failed passed")


def test_viral_hold_25h_and_ready_24h_and_49h_cap():
    """VIRAL_HOLD_48H at 25h when views >= max(2x baseline, 1000); READY_24H below; READY_48H_CAP at 49h."""
    last_pub = datetime(2026, 12, 15, 0, 0, 0, tzinfo=pg.IST)
    state = {"last_published_at": last_pub.isoformat()}
    ul = {"uploaded_clips": {}}

    # Baseline prev 10 Shorts median = 800 -> 2x threshold = 1600
    prev_shorts = [make_short(f"p{i}", f"P{i}", 600 + i * 40, None) for i in range(10)]
    # sorted prev views: [600,640,680,720,760, 800,840,880,920,960] -> median=(760+800)/2 = 780 -> 2x=1560

    at_25h = last_pub + timedelta(hours=25)
    viral_shorts = [make_short("new1", "Viral", 1600, last_pub.astimezone(timezone.utc)), *prev_shorts]
    g_hold = pg.evaluate_publish_gate(state=state, now_ist=at_25h, live_shorts=viral_shorts, uploaded_log=ul, yt_fetch_ok=True)
    assert g_hold.decision == "VIRAL_HOLD_48H", f"Expected VIRAL_HOLD_48H, got {g_hold.decision}"
    assert g_hold.baseline_views == 780
    assert g_hold.viral_hold_until == last_pub + timedelta(hours=48)

    # Below 2x (and check 1000 floor: if prev median=200 -> floor=500 -> 2x=1000; 900 < 1000 -> READY_24H)
    low_prev = [make_short(f"lp{i}", f"LP{i}", 200, None) for i in range(10)]
    non_viral = [make_short("new2", "Normal", 900, last_pub.astimezone(timezone.utc)), *low_prev]
    g_ready = pg.evaluate_publish_gate(state=state, now_ist=at_25h, live_shorts=non_viral, uploaded_log=ul, yt_fetch_ok=True)
    assert g_ready.decision == "READY_24H", f"Expected READY_24H, got {g_ready.decision}"
    assert g_ready.baseline_views == 500

    # At 49h: even viral Short unlocks via READY_48H_CAP
    at_49h = last_pub + timedelta(hours=49)
    g_cap = pg.evaluate_publish_gate(state=state, now_ist=at_49h, live_shorts=viral_shorts, uploaded_log=ul, yt_fetch_ok=True)
    assert g_cap.decision == "READY_48H_CAP", f"Expected READY_48H_CAP, got {g_cap.decision}"
    print("✓ test_viral_hold_25h_and_ready_24h_and_49h_cap passed")


def test_region_classification_and_timezone_slots():
    """Indian creators/Hindi get 13:30 or 17:30 IST; English creators get 01:00-02:00 AM IST."""
    assert ce.classify_streamer_region(streamer_name="Techno Gamerz", detected_lang="en") == "IN"
    assert ce.classify_streamer_region(streamer_name="RandomCreator", detected_lang="hi") == "IN"
    assert ce.classify_streamer_region(streamer_name="Mythpat", detected_lang="en") == "IN"
    assert ce.classify_streamer_region(streamer_name="UserX", detected_lang="en", transcript="अरे भाई") == "IN"
    assert ce.classify_streamer_region(streamer_name="ohnePixel", detected_lang="en", title="GTA 6 Ending") == "EN"
    assert ce.classify_streamer_region(streamer_name="stevethegamer55", detected_lang="en", title="Police Chase") == "EN"

    # Case A: Dec 15 00:00 last publish, checking at Dec 16 04:00 IST
    last_pub = datetime(2026, 12, 15, 0, 0, 28, tzinfo=pg.IST)
    now_morning = datetime(2026, 12, 16, 4, 0, 0, tzinfo=pg.IST)

    slot_in, _ = da.compute_region_schedule_slot("IN", last_pub, now_ist=now_morning)
    assert slot_in == "2026-12-16 13:30", f"IN expected 2026-12-16 13:30, got {slot_in}"

    # Afternoon now (15:00 IST) -> IN picks 17:30 IST
    now_aft = datetime(2026, 12, 16, 15, 0, 0, tzinfo=pg.IST)
    slot_in_aft, _ = da.compute_region_schedule_slot("IN", last_pub, now_ist=now_aft)
    assert slot_in_aft == "2026-12-16 17:30", f"IN afternoon expected 17:30, got {slot_in_aft}"

    # English at Dec 16 04:00 IST -> next valid 1-2 AM slot >= 24h & future -> Dec 17 01:30 IST
    slot_en, _ = da.compute_region_schedule_slot("EN", last_pub, now_ist=now_morning)
    assert slot_en == "2026-12-17 01:30", f"EN morning expected 2026-12-17 01:30, got {slot_en}"

    # English when currently inside 1-2 AM IST (01:15) and cooldown satisfied -> 01:40 IST (1-2 AM window, >= now+25m)
    old_pub = datetime(2026, 12, 14, 1, 0, 0, tzinfo=pg.IST)
    now_1am = datetime(2026, 12, 16, 1, 15, 0, tzinfo=pg.IST)
    slot_en_1am, _ = da.compute_region_schedule_slot("EN", old_pub, now_ist=now_1am)
    dt_en_1am = datetime.strptime(slot_en_1am, "%Y-%m-%d %H:%M").replace(tzinfo=pg.IST)
    assert dt_en_1am.hour == 1 and 15 <= dt_en_1am.minute <= 55, f"EN inside 1-2AM expected 01:15..01:55, got {slot_en_1am}"
    assert dt_en_1am >= now_1am + timedelta(minutes=25)
    assert dt_en_1am >= old_pub + timedelta(hours=24)

    # Cooldown must never be violated even for IN/EN
    recent_pub = datetime(2026, 12, 15, 16, 0, 0, tzinfo=pg.IST)
    now_dec16_12 = datetime(2026, 12, 16, 12, 0, 0, tzinfo=pg.IST)
    slot_in_cool, _ = da.compute_region_schedule_slot("IN", recent_pub, now_ist=now_dec16_12)
    assert slot_in_cool == "2026-12-16 17:30", f"Expected 17:30 (>= Dec16 16:00), got {slot_in_cool}"
    print("✓ test_region_classification_and_timezone_slots passed")


def test_yt_uploader_only_file_lock_and_safety_guard():
    """yt_uploader.py --only-file locks strictly to 1 file, ignores extras/backups, and enforces 23.5h guard."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        backups_dir = tmp_dir / "backups"
        backups_dir.mkdir()

        # Monkeypatch ffprobe duration check cleanly for synthetic test files
        orig_dur_fn = yu.get_clip_duration_seconds
        yu.get_clip_duration_seconds = lambda p: 18.0
        try:
            approved = tmp_dir / "viral_short_200.mp4"
            stray = tmp_dir / "viral_short_199.mp4"
            backup = backups_dir / "viral_short_201.mp4"
            for p, title in [
                (approved, "Approved Clip! #Shorts #GTA6 #TechnoGamerz"),
                (stray, "Stray Clip! #Shorts #GTA6 #TechnoGamerz"),
                (backup, "Backup Clip! #Shorts #GTA6 #TechnoGamerz"),
            ]:
                p.write_bytes(b"fake-mp4")
                p.with_suffix(".json").write_text(json.dumps({"yt_title": title, "streamer": "Techno Gamerz"}), encoding="utf-8")

            log_data = {"uploaded_clips": {}, "last_scheduled_iso": None}
            slot = [datetime(2026, 12, 20, 13, 30, tzinfo=pg.IST)]

            # 1. Missing --only-file must fail closed (never scan directory!)
            assert yu.resolve_locked_single_clip(None, None, tmp_dir, log_data, slot) is None

            # 2. Backup path must be rejected
            assert yu.resolve_locked_single_clip(None, str(backup), tmp_dir, log_data, slot) is None

            # 3. --only-file resolves strictly viral_short_200.mp4, ignoring lower-numbered stray 199.mp4
            resolved = yu.resolve_locked_single_clip("viral_short_200.mp4", None, tmp_dir, log_data, slot)
            assert resolved is not None and resolved[0].name == "viral_short_200.mp4"

            # 4. Secondary 23.5h / 20m upload guard blocks violating slots and passes valid future slots
            now = datetime(2026, 12, 16, 10, 0, tzinfo=pg.IST)
            last_pub = datetime(2026, 12, 15, 22, 0, tzinfo=pg.IST)
            ok_too_soon, _ = yu.validate_upload_schedule_safety(datetime(2026, 12, 16, 10, 10, tzinfo=pg.IST), last_pub, now)
            assert not ok_too_soon
            ok_violates_24h, _ = yu.validate_upload_schedule_safety(datetime(2026, 12, 16, 18, 0, tzinfo=pg.IST), last_pub, now)
            assert not ok_violates_24h
            ok_valid, _ = yu.validate_upload_schedule_safety(datetime(2026, 12, 17, 1, 30, tzinfo=pg.IST), last_pub, now)
            assert ok_valid
        finally:
            yu.get_clip_duration_seconds = orig_dur_fn
    print("✓ test_yt_uploader_only_file_lock_and_safety_guard passed")


def test_config_loader_and_watermark_sanitization():
    """config_loader respects env/.env/config.json, supports missing logo graceful skip, and escapes FFmpeg filters."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        cfg_file = tmp_dir / "config.json"
        env_file = tmp_dir / ".env"

        # 1. Test open-source example style config: list en_slots, disabled/missing logo -> graceful skip
        cfg_file.write_text(
            json.dumps({
                "channel_name": "MyShortsChannel",
                "youtube_channel_handle": "@YourChannelHandle",
                "brand_logo_enabled": False,
                "brand_logo_path": "./assets/your_logo.png",
                "watermark_text": "",
                "niche_name": "Valorant",
                "en_slots": ["01:30"],
                "chrome_profile_dir": "./chrome_profile",
                "output_dir": "~/Downloads/demo_clips",
            }),
            encoding="utf-8",
        )
        loaded_os = cl.load_config(config_path=cfg_file, env_path=env_file, environ={})
        assert loaded_os.brand_logo_enabled is False
        assert loaded_os.niche_name == "Valorant"
        assert loaded_os.en_slots["default_time"] == "01:30" and loaded_os.en_slots["window_start_hour"] == 1
        assert any("Valorant" in q for q in loaded_os.niche_search_queries)
        has_png, lp, dt = ce.resolve_brand_logo_overlay(cfg=loaded_os)
        assert (has_png, lp, dt) == (False, None, None), "Disabled logo must skip gracefully"

        # 2. Missing brand_logo_path + blank watermark_text even when enabled=True -> graceful skip (no crash)
        cfg_file.write_text(
            json.dumps({
                "channel_name": "DemoChannel",
                "youtube_channel_handle": "@DemoHandle",
                "brand_logo_enabled": True,
                "brand_logo_path": "./assets/does_not_exist.png",
                "watermark_text": "",
                "chrome_profile_dir": "./chrome_profile",
                "output_dir": "~/Downloads/demo_clips",
            }),
            encoding="utf-8",
        )
        loaded_missing = cl.load_config(config_path=cfg_file, env_path=env_file, environ={})
        has_png_m, lp_m, dt_m = ce.resolve_brand_logo_overlay(cfg=loaded_missing)
        assert (has_png_m, lp_m, dt_m) == (False, None, None), f"Missing PNG + blank text must skip gracefully, got {(has_png_m, lp_m, dt_m)}"

        # 3. Existing PNG sponsorship_logo_path -> exact PNG path returned unchanged
        fake_png = tmp_dir / "assets" / "my_sponsor.png"
        fake_png.parent.mkdir(parents=True, exist_ok=True)
        fake_png.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        cfg_file.write_text(
            json.dumps({
                "channel_name": "DemoChannel",
                "youtube_channel_handle": "@DemoHandle",
                "brand_logo_enabled": True,
                "sponsorship_logo_path": "./assets/my_sponsor.png",
                "watermark_text": "IgnoredWhenPngExists",
            }),
            encoding="utf-8",
        )
        env_file.write_text("CHANNEL_NAME=EnvChan\n", encoding="utf-8")
        loaded_png = cl.load_config(config_path=cfg_file, env_path=env_file, environ={"CHANNEL_NAME": "OverrideChan"})
        assert loaded_png.channel_name == "OverrideChan"
        assert loaded_png.youtube_channel_url == "https://www.youtube.com/@DemoHandle/shorts"
        has_png_ok, lp_ok, dt_ok = ce.resolve_brand_logo_overlay(cfg=loaded_png)
        assert has_png_ok is True and lp_ok == str(fake_png.resolve()) and dt_ok is None

        # 4. FFmpeg drawtext sanitization test (escaping \, :, ', %, newlines, delimiters)
        dirty = "100% Brand's: C:\\test\nline2;rm,[bad]"
        escaped = ce.escape_ffmpeg_drawtext_text(dirty)
        assert "\n" not in escaped
        assert "\\%" in escaped
        assert "\\:" in escaped
        assert "\\'" in escaped
        assert "\\\\" in escaped
        assert "\\;" in escaped and "\\," in escaped and "\\[" in escaped and "\\]" in escaped

        flt = ce.build_drawtext_watermark_filter("100%: Yo's\nTag")
        assert flt.startswith("drawtext=text=")
        assert "\n" not in flt and "\%" in flt and "\:" in flt and "\'" in flt

        ass_escaped = ce.escape_ass_text("Hello {tag}\\world\nLine2")
        assert "\n" not in ass_escaped and "\\{" in ass_escaped and "\\}" in ass_escaped

        badge_out = tmp_dir / "test_badge.png"
        created = ce.render_watermark_badge_png("YOURBRAND", output_path=badge_out)
        assert created is not None and created.exists() and created.stat().st_size > 100
    print("✓ test_config_loader_and_watermark_sanitization passed")


def run_all_tests():
    print("Running full gate, timezone & single-clip lock test suite...\n")
    test_wait_24h_from_local_even_if_yt_offline()
    test_wait_24h_from_yt_even_if_local_missing_or_stale()
    test_fail_closed_when_both_missing_and_yt_failed()
    test_viral_hold_25h_and_ready_24h_and_49h_cap()
    test_region_classification_and_timezone_slots()
    test_yt_uploader_only_file_lock_and_safety_guard()
    test_config_loader_and_watermark_sanitization()
    print("\n✅ All tests passed!")


if __name__ == "__main__":
    run_all_tests()
