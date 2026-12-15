"""
trend_radar.py - Zero-cost YouTube search-demand analyzer for GTA 6 autopilot.

Queries YouTube's public autocomplete endpoint:
  https://suggestqueries.google.com/complete/search?client=youtube&ds=yt&q=<seed>
across rotating GTA 6 seeds using standard urllib with a 12-hour local cache (trend_cache.json).
Fails gracefully with built-in fallback topics if offline or blocked.
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

from config_loader import get_config

CACHE_FILE = Path(__file__).resolve().parent / "trend_cache.json"
CACHE_TTL_SECONDS = 12 * 3600  # 12 hours

_APP_CFG = get_config()
NICHE_NAME: str = _APP_CFG.niche_name
SEEDS: List[str] = list(_APP_CFG.trend_seeds)

# Stopwords to filter out when extracting high-signal topic keywords
STOPWORDS: Set[str] = {
    "gta", "6", "vi", "grand", "theft", "auto", "game", "gameplay", "video",
    "shorts", "short", "youtube", "yt", "live", "stream", "streamer", "streamers",
    "the", "a", "an", "and", "or", "in", "on", "at", "to", "for", "of", "with",
    "by", "is", "are", "was", "were", "new", "all", "vs", "full", "2024", "2025", "2026"
}

DEFAULT_FALLBACK_PHRASES: List[str] = [
    "gta 6 gameplay trailer",
    "gta 6 police chase",
    "gta 6 graphics comparison",
    "gta 6 map leak",
    "gta 6 lucia and jason",
    "gta 6 secret details",
    "gta 6 car crashes",
    "gta 6 funny moments",
    "gta 6 vice city rp",
    "gta 6 weapons and combat",
    "gta 6 ragdoll physics",
    "gta 6 mission walkthrough",
    "gta 6 crazy stunt jumps",
    "gta 6 heist gameplay",
    "gta 6 easter eggs"
]


def _clean_phrase(phrase: str) -> str:
    """Normalize whitespace and strip HTML or weird characters."""
    phrase = re.sub(r"<[^>]+>", "", phrase)
    phrase = re.sub(r"\s+", " ", phrase).strip().lower()
    return phrase


def fetch_seed_suggestions(seed: str, timeout: float = 4.0) -> List[str]:
    """Fetch raw autocomplete suggestions for a seed from YouTube suggest endpoint."""
    encoded_q = urllib.parse.quote(seed)
    url = f"https://suggestqueries.google.com/complete/search?client=youtube&ds=yt&q={encoded_q}"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "*/*",
    }
    req = urllib.request.Request(url, headers=headers)
    results: List[str] = []
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_text = resp.read().decode("utf-8", errors="replace").strip()
            # YouTube suggest returns: window.google.ac.h(["seed",[["phrase",0,[...]],...],...])
            # Or standard JSON if query format matches
            m = re.search(r"^[^(]*\((.*)\);?$", raw_text)
            payload_str = m.group(1) if m else raw_text
            data = json.loads(payload_str)
            if isinstance(data, list) and len(data) >= 2 and isinstance(data[1], list):
                for item in data[1]:
                    if isinstance(item, list) and len(item) > 0 and isinstance(item[0], str):
                        cleaned = _clean_phrase(item[0])
                        if cleaned:
                            results.append(cleaned)
                    elif isinstance(item, str):
                        cleaned = _clean_phrase(item)
                        if cleaned:
                            results.append(cleaned)
    except Exception:
        pass
    return results


def extract_keywords_from_phrase(phrase: str) -> List[str]:
    """Tokenize a search phrase and return meaningful topic keywords (>=3 chars, non-stopwords)."""
    tokens = re.findall(r"[a-z0-9]+", phrase.lower())
    keywords: List[str] = []
    for token in tokens:
        if len(token) >= 3 and token not in STOPWORDS and not token.isdigit():
            keywords.append(token)
    return keywords


def load_cached_trends(cache_path: Path = CACHE_FILE, niche_name: Optional[str] = None) -> Dict[str, Any] | None:
    """Load valid cached trend data if fresh (< 12 hours) and matching active niche."""
    if not cache_path.is_file():
        return None
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        cached_at = float(data.get("timestamp", 0))
        expected_niche = (niche_name or get_config().niche_name or "GTA 6").strip().lower()
        cached_niche = str(data.get("niche_name") or "GTA 6").strip().lower()
        if cached_niche != expected_niche:
            return None
        if time.time() - cached_at < CACHE_TTL_SECONDS:
            if "top_phrases" in data and "top_keywords" in data:
                return data
    except Exception:
        pass
    return None


def save_cached_trends(data: Dict[str, Any], cache_path: Path = CACHE_FILE) -> None:
    """Save fetched trend data to local cache file atomically."""
    tmp_path = cache_path.with_suffix(".json.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        tmp_path.replace(cache_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def get_trending_searches(
    force_refresh: bool = False,
    cache_path: Path = CACHE_FILE,
    top_n: int = 15,
) -> Dict[str, Any]:
    """
    Get top live YouTube search trends for configured niche/trend_seeds.
    Uses 12-hr local cache or queries YouTube public suggest endpoint.
    Fails gracefully to cached or fallback niche topics.
    """
    cfg = get_config()
    active_niche = cfg.niche_name
    active_seeds = list(cfg.trend_seeds) or SEEDS
    if not force_refresh:
        cached = load_cached_trends(cache_path, niche_name=active_niche)
        if cached:
            cached["source"] = "cache"
            return cached

    # Query rotating seeds
    frequency_map: Dict[str, int] = {}
    phrase_rank_score: Dict[str, float] = {}

    for seed in active_seeds:
        phrases = fetch_seed_suggestions(seed)
        for rank_idx, phrase in enumerate(phrases):
            frequency_map[phrase] = frequency_map.get(phrase, 0) + 1
            score = 1.0 / (rank_idx + 1)
            phrase_rank_score[phrase] = phrase_rank_score.get(phrase, 0.0) + score

    # If queries succeeded and found phrases
    if phrase_rank_score:
        sorted_phrases = sorted(
            phrase_rank_score.keys(),
            key=lambda p: (frequency_map.get(p, 0), phrase_rank_score[p]),
            reverse=True,
        )
        top_phrases = sorted_phrases[:top_n]
    else:
        if cache_path.is_file():
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    old_data = json.load(f)
                    old_niche = str(old_data.get("niche_name") or "GTA 6").strip().lower()
                    if old_niche == active_niche.strip().lower() and "top_phrases" in old_data:
                        old_data["source"] = "expired_cache_fallback"
                        return old_data
            except Exception:
                pass
        if active_niche.strip().lower() == "gta 6":
            top_phrases = list(DEFAULT_FALLBACK_PHRASES[:top_n])
        else:
            top_phrases = [s.strip() for s in active_seeds if s.strip()][:top_n] or [active_niche]

    # Extract & rank high-signal keywords from top phrases
    keyword_freq: Dict[str, int] = {}
    for phrase in top_phrases:
        kws = extract_keywords_from_phrase(phrase)
        for kw in kws:
            keyword_freq[kw] = keyword_freq.get(kw, 0) + 1

    sorted_keywords = sorted(keyword_freq.keys(), key=lambda k: keyword_freq[k], reverse=True)
    if not sorted_keywords:
        sorted_keywords = ["police", "chase", "trailer", "leak", "physics", "lucia", "jason", "heist", "stunt"]

    result_payload: Dict[str, Any] = {
        "niche_name": active_niche,
        "timestamp": time.time(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "top_phrases": top_phrases,
        "top_keywords": sorted_keywords[:20],
        "source": "live_autocomplete" if phrase_rank_score else "default_fallback",
    }

    save_cached_trends(result_payload, cache_path)
    return result_payload


get_trending_gta6_searches = get_trending_searches


def score_text_against_trends(
    text: str,
    trend_data: Dict[str, Any] | None = None,
) -> Tuple[int, str]:
    """
    Evaluates transcript, chapter, or title text against trending GTA 6 search topics.
    Returns:
      (bonus_points: int <= 12, matched_keyword: str)
    """
    if not text:
        return 0, ""
    if trend_data is None:
        trend_data = get_trending_gta6_searches()

    top_phrases: List[str] = [p.lower() for p in trend_data.get("top_phrases", [])]
    top_keywords: List[str] = [k.lower() for k in trend_data.get("top_keywords", [])]

    clean_text = text.lower()

    # Exact phrase matches get max bonus (+12)
    for phrase in top_phrases:
        if len(phrase) >= 5 and phrase in clean_text:
            return 12, phrase

    # High-signal keyword match gets +8 to +10 bonus
    matched_kws: List[str] = []
    for kw in top_keywords:
        pattern = r"\b" + re.escape(kw) + r"\b"
        if re.search(pattern, clean_text):
            matched_kws.append(kw)

    if len(matched_kws) >= 2:
        return 12, f"{matched_kws[0]} + {matched_kws[1]}"
    elif len(matched_kws) == 1:
        return 8, matched_kws[0]

    return 0, ""


def main() -> None:
    """CLI entrypoint for testing and inspecting current GTA 6 search demand."""
    print("Fetching active GTA 6 YouTube search trends...")
    data = get_trending_gta6_searches(force_refresh=True)

    print(f"\nSource: {data.get('source')} | Updated: {data.get('updated_at')}")
    print(f"Cache File: {CACHE_FILE} (TTL: 12h)")
    print("\n--- TOP 15 ACTIVE GTA 6 SEARCH PHRASES ---")
    for idx, phrase in enumerate(data.get("top_phrases", [])[:15], 1):
        print(f" {idx:2d}. {phrase}")

    print("\n--- HIGH-SIGNAL SEARCH TOPIC KEYWORDS ---")
    print(", ".join(data.get("top_keywords", [])))

    # Test scoring with sample strings
    print("\n--- SAMPLE TREND SCORING CHECKS ---")
    samples = [
        "Crazy police car chase with Lucia through Vice City streets",
        "Just chilling walking around doing nothing",
        "Testing the new ragdoll physics and crash mechanics in GTA 6",
    ]
    for s in samples:
        bonus, match = score_text_against_trends(s, data)
        print(f" Text: \"{s}\"")
        print(f" -> Bonus: +{bonus} pts | Matched: {match or 'None'}\n")


if __name__ == "__main__":
    main()
