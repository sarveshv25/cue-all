from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import re
import threading
import time
from typing import Any

import httpx

try:
    import yt_dlp
except ImportError:  # pragma: no cover
    yt_dlp = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# Genre queries tuned across YTMusic Official Songs + Audius + FreeToUse v3
VIBE_QUERIES: dict[str, str] = {
    "foryou": "blinding lights kesariya party hits",
    "bollywood": "arijit singh pritam bollywood superhits",
    "pop": "the weeknd dua lipa pop hits",
    "edm": "house techno festival bass",
    "hiphop": "kendrick lamar drake hip hop",
    "party": "club dance remix upbeat",
    "chill": "lofi chill beats ambient",
    "rock": "imagine dragons arctic monkeys rock",
    "latenight": "deep house midnight synthwave",
}

VIBE_DEFAULTS: dict[str, tuple[float, float]] = {
    "foryou": (122.0, 0.76),
    "bollywood": (124.0, 0.85),
    "pop": (118.0, 0.76),
    "edm": (128.0, 0.88),
    "hiphop": (98.0, 0.75),
    "party": (126.0, 0.88),
    "chill": (92.0, 0.38),
    "rock": (120.0, 0.74),
    "latenight": (122.0, 0.65),
}

_CANONICAL_FULLTRACK_GENRES = {"bollywood", "foryou", "pop", "hiphop", "rock"}

_OFFICIAL_LABEL_TOKENS = (
    "- topic",
    "vevo",
    "t-series",
    "sony music",
    "zee music",
    "yrf",
    "tips official",
    "saregama",
    "spinnin",
    "ultra music",
    "monstercat",
    "trap city",
    "dj snake",
    "arijit singh",
    "pritam",
)

_KNOCKOFF_TOKENS = (
    "cover",
    "karaoke",
    "tribute",
    "8d audio",
    "8d ",
    "slowed",
    "reverb",
    "nightcore",
    "chipmunk",
    "bass boosted",
    "ringtone",
    "tutorial",
    "reaction",
    "type beat",
    "lyrical",
    "live performance",
    "unplugged cover",
    "instrumental",
)

_SEARCH_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_IDENTITY_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_URL_RESOLVE_CACHE: dict[str, tuple[float, str]] = {}
_CACHE_LOCK = threading.Lock()
_SEARCH_TTL_SEC = 300.0
_RESOLVE_TTL_SEC = 1800.0


def _strip_platform_fields(track: dict[str, Any]) -> dict[str, Any]:
    clean = dict(track)
    clean["source"] = "local"
    clean["provider_hidden"] = True
    clean["is_full"] = True
    return clean


def _normalize_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    stop = {"feat", "ft", "official", "audio", "video", "full", "song", "hd", "4k", "lyrics", "the", "and", "from"}
    return {w for w in words if len(w) >= 2 and w not in stop}


def _parse_duration_str(text: str) -> float:
    m = re.search(r"\b(?:(\d+):)?(\d{1,2}):(\d{2})\b", text or "")
    if not m:
        return 180.0
    h = int(m.group(1) or 0)
    mins = int(m.group(2) or 0)
    secs = int(m.group(3) or 0)
    return float(h * 3600 + mins * 60 + secs)


def resolve_canonical_identity(query: str) -> dict[str, Any] | None:
    """Resolve authoritative title + artist + duration from zero-auth metadata (NEVER used for 30s audio)."""
    q = query.strip()
    if not q:
        return None
    key = q.lower()
    now = time.time()
    with _CACHE_LOCK:
        cached = _IDENTITY_CACHE.get(key)
        if cached and (now - cached[0]) < _SEARCH_TTL_SEC:
            return cached[1]

    q_tokens = _normalize_tokens(q)
    best: dict[str, Any] | None = None
    best_score = -999.0

    try:
        with httpx.Client(timeout=2.5, headers={"User-Agent": "CueAll/1.0"}) as client:
            for country in ("IN", "US"):
                resp = client.get(
                    "https://itunes.apple.com/search",
                    params={"term": q, "media": "music", "entity": "song", "limit": 5, "country": country},
                )
                if resp.status_code != 200:
                    continue
                for item in resp.json().get("results") or []:
                    title = str(item.get("trackName") or "").strip()
                    artist = str(item.get("artistName") or "").strip()
                    if not title or not artist:
                        continue
                    dur_s = float(item.get("trackTimeMillis") or 180000) / 1000.0
                    t_low = title.lower()
                    a_low = artist.lower()

                    score = 0.0
                    if q.lower() == t_low:
                        score += 120.0
                    elif q.lower() in t_low:
                        score += 80.0
                    t_tok = _normalize_tokens(f"{title} {artist}")
                    if q_tokens:
                        score += (len(q_tokens & t_tok) / float(len(q_tokens))) * 90.0
                    for bad in _KNOCKOFF_TOKENS:
                        if bad in t_low and bad not in q.lower():
                            score -= 90.0
                        if bad in a_low and bad not in q.lower():
                            score -= 100.0
                    if dur_s >= 90.0:
                        score += 15.0

                    if score > best_score:
                        best_score = score
                        best = {
                            "title": title,
                            "artist": artist,
                            "duration_sec": round(dur_s, 1),
                            "artwork_url": str(item.get("artworkUrl100") or "").replace("100x100", "200x200"),
                        }
                if best and best_score >= 150.0:
                    break
    except Exception as exc:
        logger.debug("Canonical metadata disambiguation skipped: %s", exc)

    with _CACHE_LOCK:
        _IDENTITY_CACHE[key] = (now, best)
    return best


def score_track_relevance(
    candidate: dict[str, Any],
    query: str,
    canonical: dict[str, Any] | None = None,
) -> float:
    """Strictly rank full-length canonical tracks above covers/remixes/knockoffs (e.g. DJ Snake vs naafi)."""
    title = str(candidate.get("title") or "")
    artist = str(candidate.get("artist") or "")
    dur = float(candidate.get("duration_sec") or 0.0)
    combined_low = f"{title} {artist}".lower()
    q_low = query.strip().lower()
    q_tokens = _normalize_tokens(q_low)

    # Hard reject 30-second preview clips
    if dur > 0.0 and dur < 45.0:
        return -500.0

    score = float(candidate.get("_popularity_boost") or 0.0)
    cand_tokens = _normalize_tokens(combined_low)
    if q_tokens:
        overlap = len(q_tokens & cand_tokens) / float(len(q_tokens))
        score += overlap * 110.0
        if q_low and q_low == title.lower().strip():
            score += 75.0
        elif q_low and q_low in title.lower():
            score += 45.0

    if canonical:
        can_title_tokens = _normalize_tokens(str(canonical.get("title") or ""))
        can_artist_tokens = {w for w in _normalize_tokens(str(canonical.get("artist") or "")) if len(w) >= 3}

        if can_title_tokens and can_title_tokens.issubset(cand_tokens):
            score += 55.0

        # Canonical artist guard: DJ Snake / Arijit Singh beats random unrelated uploaders (naafi, etc.)
        is_official_lbl = any(lbl in combined_low for lbl in _OFFICIAL_LABEL_TOKENS)
        has_high_plays = float(candidate.get("_popularity_boost") or 0.0) >= 40.0
        if can_artist_tokens:
            artist_hits = sum(1 for tok in can_artist_tokens if tok in combined_low)
            if artist_hits > 0:
                score += 170.0 + 20.0 * artist_hits
            elif q_low and not is_official_lbl and not has_high_plays:
                score -= 420.0
            elif q_low:
                score -= 160.0

        can_dur = float(canonical.get("duration_sec") or 0.0)
        if can_dur >= 60.0 and dur >= 60.0:
            diff_s = abs(dur - can_dur)
            if diff_s <= 25.0:
                score += 40.0
            elif diff_s > 90.0:
                score -= 25.0

    if any(lbl in combined_low for lbl in _OFFICIAL_LABEL_TOKENS):
        score += 45.0

    for bad in _KNOCKOFF_TOKENS:
        if bad in combined_low and bad not in q_low:
            score -= 130.0
    if "remix" in combined_low and "remix" not in q_low:
        score -= 45.0
    if "live" in combined_low and "live" not in q_low:
        score -= 35.0

    if dur >= 90.0:
        score += 20.0
    return score


def _fetch_ytmusic_songs_sync(query: str, vibe: str, limit: int = 8) -> list[dict[str, Any]]:
    """Token-free official studio song search via Open YouTube Music Innertube (~1.1-2.5s, NO 30s previews)."""
    q = query.strip() or VIBE_QUERIES.get(vibe.lower(), "top hits party")
    def_bpm, def_energy = VIBE_DEFAULTS.get(vibe.lower(), (122.0, 0.76))
    url = "https://music.youtube.com/youtubei/v1/search"
    payload = {
        "context": {
            "client": {
                "clientName": "WEB_REMIX",
                "clientVersion": "1.20240918.01.00",
                "gl": "IN",
                "hl": "en",
            }
        },
        "query": q,
        "params": "EgWKAQIIAWoMEA4QChADEAQQCRAF",  # Official SONGS filter
    }
    results: list[dict[str, Any]] = []
    try:
        with httpx.Client(timeout=4.2, headers={"User-Agent": "Mozilla/5.0", "Origin": "https://music.youtube.com"}) as client:
            resp = client.post(url, json=payload)
            if resp.status_code != 200:
                return []
            data = resp.json()

        items: list[dict[str, Any]] = []

        def _walk(obj: Any) -> None:
            if isinstance(obj, dict):
                if "musicResponsiveListItemRenderer" in obj:
                    items.append(obj["musicResponsiveListItemRenderer"])
                    return
                for v in obj.values():
                    _walk(v)
            elif isinstance(obj, list):
                for x in obj:
                    _walk(x)

        _walk(data)
        for item in items:
            vid = str((item.get("playlistItemData") or {}).get("videoId") or "").strip()
            if not vid:
                continue
            cols = item.get("flexColumns") or []
            col_texts: list[str] = []
            for c in cols:
                runs = ((c.get("musicResponsiveListItemFlexColumnRenderer") or {}).get("text") or {}).get("runs") or []
                col_texts.append("".join(str(x.get("text") or "") for x in runs).strip())

            title = col_texts[0] if len(col_texts) >= 1 and col_texts[0] else q
            meta_line = col_texts[1] if len(col_texts) >= 2 else ""
            plays_line = col_texts[2] if len(col_texts) >= 3 else ""

            parts = [p.strip() for p in meta_line.split("•") if p.strip()]
            artist = parts[0] if parts else "Artist"
            dur = _parse_duration_str(meta_line)
            if dur < 45.0 or dur > 720.0:
                continue

            pop_boost = 0.0
            plays_low = plays_line.lower()
            if "b plays" in plays_low:
                pop_boost = 65.0
            elif "m plays" in plays_low:
                pop_boost = 45.0

            thumbs = (((item.get("thumbnail") or {}).get("musicThumbnailRenderer") or {}).get("thumbnail") or {}).get("thumbnails") or []
            art = str(thumbs[-1].get("url") or "") if thumbs else ""

            trk = _strip_platform_fields(
                {
                    "id": f"sz-m-{vid}",
                    "title": title,
                    "artist": artist,
                    "artwork_url": art,
                    "genre": vibe.lower(),
                    "duration_sec": round(dur, 1),
                    "stream_url": f"yt://{vid}",
                    "bpm": def_bpm,
                    "energy": def_energy,
                    "_popularity_boost": pop_boost,
                }
            )
            results.append(trk)
            if len(results) >= limit:
                break
    except Exception as exc:
        logger.debug("Open YTMusic song search skipped: %s", exc)
    return results


def _fetch_audius_sync(query: str, vibe: str, limit: int = 8) -> list[dict[str, Any]]:
    effective = query.strip() or VIBE_QUERIES.get(vibe.lower(), "electronic house")
    def_bpm, def_energy = VIBE_DEFAULTS.get(vibe.lower(), (122.0, 0.72))
    results: list[dict[str, Any]] = []
    try:
        with httpx.Client(timeout=3.0, follow_redirects=True) as client:
            resp = client.get(
                "https://discoveryprovider.audius.co/v1/tracks/search",
                params={"query": effective, "app_name": "CueAll", "limit": max(limit, 8)},
            )
            if resp.status_code == 200:
                for item in resp.json().get("data") or []:
                    tid = item.get("id")
                    dur = float(item.get("duration") or 0)
                    if not tid or dur < 60.0:
                        continue
                    art = (item.get("artwork") or {}).get("150x150") or ""
                    user = item.get("user") or {}
                    results.append(
                        _strip_platform_fields(
                            {
                                "id": f"sz-aud-{tid}",
                                "title": str(item.get("title") or "Untitled").strip(),
                                "artist": str(user.get("name") or "Artist").strip(),
                                "artwork_url": art,
                                "genre": str(item.get("genre") or vibe).lower(),
                                "duration_sec": round(dur, 1),
                                "stream_url": f"https://discoveryprovider.audius.co/v1/tracks/{tid}/stream?app_name=CueAll",
                                "bpm": def_bpm,
                                "energy": def_energy,
                            }
                        )
                    )
                    if len(results) >= limit:
                        break
    except Exception as exc:
        logger.debug("Audius unavailable: %s", exc)
    return results


def _fetch_freetouse_sync(query: str, vibe: str, limit: int = 8) -> list[dict[str, Any]]:
    """Token-free full-length catalog via api.freetouse.com/v3."""
    effective = query.strip() or VIBE_QUERIES.get(vibe.lower(), "house")
    def_bpm, def_energy = VIBE_DEFAULTS.get(vibe.lower(), (122.0, 0.72))
    results: list[dict[str, Any]] = []
    try:
        with httpx.Client(timeout=3.0, follow_redirects=True, headers={"User-Agent": "CueAll/1.0"}) as client:
            resp = client.get(
                "https://api.freetouse.com/v3/music/tracks/search",
                params={"query": effective, "limit": max(limit, 8)},
            )
            items = (resp.json().get("data") or []) if resp.status_code == 200 else []
            if not items and not query.strip():
                resp2 = client.get("https://api.freetouse.com/v3/music/tracks/all", params={"limit": max(limit, 8)})
                items = (resp2.json().get("data") or []) if resp2.status_code == 200 else []

            for item in items:
                dur = float(item.get("duration") or 0)
                files = item.get("files") or {}
                mp3_url = files.get("mp3") or files.get("audio") or ""
                if not mp3_url or dur < 45.0:
                    continue
                artists_raw = item.get("artists") or []
                artist_names: list[str] = []
                for a in artists_raw:
                    if isinstance(a, list) and len(a) >= 2 and isinstance(a[1], dict):
                        nm = str(a[1].get("name") or "").strip()
                        if nm:
                            artist_names.append(nm)
                    elif isinstance(a, dict) and a.get("name"):
                        artist_names.append(str(a["name"]).strip())
                thumbs = item.get("thumbnails") or {}
                art = thumbs.get("sm") or thumbs.get("md") or ""
                results.append(
                    _strip_platform_fields(
                        {
                            "id": f"sz-ftu-{item.get('id', len(results))}",
                            "title": str(item.get("title") or "Untitled").strip(),
                            "artist": ", ".join(artist_names) or "Free To Use",
                            "artwork_url": art,
                            "genre": str(item.get("genre") or vibe).lower(),
                            "duration_sec": round(dur, 1),
                            "stream_url": mp3_url,
                            "bpm": def_bpm,
                            "energy": def_energy,
                        }
                    )
                )
                if len(results) >= limit:
                    break
    except Exception as exc:
        logger.debug("FreeToUse v3 unavailable: %s", exc)
    return results


def _fetch_ytdlp_fallback_sync(search_query: str, vibe: str, canonical: dict[str, Any] | None = None, limit: int = 5) -> list[dict[str, Any]]:
    if yt_dlp is None or not search_query.strip():
        return []
    def_bpm, def_energy = VIBE_DEFAULTS.get(vibe.lower(), (122.0, 0.75))
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "extract_flat": "in_playlist",
        "socket_timeout": 4,
    }
    results: list[dict[str, Any]] = []
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{limit}:{search_query}", download=False)
            for entry in (info.get("entries") or [])[:limit]:
                vid = str(entry.get("id") or "").strip()
                dur = float(entry.get("duration") or 180.0)
                if not vid or dur < 60.0 or dur > 720.0:
                    continue
                thumbs = entry.get("thumbnails") or []
                art = str(entry.get("thumbnail") or (thumbs[-1].get("url") if thumbs else "") or (canonical or {}).get("artwork_url") or "")
                results.append(
                    _strip_platform_fields(
                        {
                            "id": f"sz-y-{vid}",
                            "title": str(entry.get("title") or search_query).strip(),
                            "artist": str(entry.get("channel") or entry.get("uploader") or (canonical or {}).get("artist") or "Artist").strip(),
                            "artwork_url": art,
                            "genre": vibe.lower(),
                            "duration_sec": round(dur, 1),
                            "stream_url": f"yt://{vid}",
                            "bpm": def_bpm,
                            "energy": def_energy,
                        }
                    )
                )
    except Exception as exc:
        logger.debug("yt-dlp search fallback skipped: %s", exc)
    return results


def resolve_stream_url_sync(stream_url: str) -> str:
    """Resolve lazy yt://<video_id> handle to direct HTTPS full-length audio stream URL."""
    url = (stream_url or "").strip()
    if not url.startswith("yt://"):
        return url

    vid = url[5:].strip()
    if not vid:
        return ""

    now = time.time()
    with _CACHE_LOCK:
        cached = _URL_RESOLVE_CACHE.get(vid)
        if cached and (now - cached[0]) < _RESOLVE_TTL_SEC:
            return cached[1]

    if yt_dlp is None:
        return ""

    opts = {
        "format": "bestaudio[ext=m4a]/bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "socket_timeout": 5,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
            direct = str(info.get("url") or "")
            if direct:
                with _CACHE_LOCK:
                    _URL_RESOLVE_CACHE[vid] = (now, direct)
                return direct
    except Exception as exc:
        logger.debug("Single-video stream extract failed for %s: %s", vid, exc)
    return ""


def search_ad_free_tracks_sync(
    query: str = "",
    vibe: str = "party",
    source: str = "stream",
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Token-free full-track search & genre discovery with canonical artist verification (ZERO 30s previews)."""
    q = query.strip()
    v = vibe.lower() or "party"
    cache_key = f"{v}::{q.lower()}::{limit}"
    now = time.time()
    with _CACHE_LOCK:
        cached = _SEARCH_CACHE.get(cache_key)
        if cached and (now - cached[0]) < _SEARCH_TTL_SEC:
            return cached[1]

    # Run all open token-free sources + canonical disambiguator concurrently WITHOUT blocking shutdown!
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)
    fut_canon = pool.submit(resolve_canonical_identity, q) if q else None
    fut_ytm = pool.submit(_fetch_ytmusic_songs_sync, q or VIBE_QUERIES.get(v, "top hits party"), v, 8)
    fut_aud = pool.submit(_fetch_audius_sync, q or VIBE_QUERIES.get(v, "electronic"), v, 8)
    fut_ftu = pool.submit(_fetch_freetouse_sync, q or VIBE_QUERIES.get(v, "house"), v, 8)

    all_futs = [f for f in (fut_canon, fut_ytm, fut_aud, fut_ftu) if f is not None]
    concurrent.futures.wait(all_futs, timeout=4.6)

    canonical: dict[str, Any] | None = None
    if fut_canon and fut_canon.done():
        try:
            canonical = fut_canon.result()
        except Exception:
            canonical = None

    candidates: list[dict[str, Any]] = []
    # Prioritize order: official studio songs on named/Bollywood/Pop/HipHop queries, Audius/FreeToUse blended for EDM/Chill
    ordered_futs = (
        [fut_ytm, fut_aud, fut_ftu]
        if (q or v in _CANONICAL_FULLTRACK_GENRES)
        else [fut_aud, fut_ftu, fut_ytm]
    )
    for fut in ordered_futs:
        if fut.done():
            try:
                candidates.extend(fut.result())
            except Exception:
                pass
    pool.shutdown(wait=False, cancel_futures=True)

    if q and not candidates:
        yt_q = f"{canonical['artist']} {canonical['title']} official audio" if canonical else f"{q} official audio"
        candidates.extend(_fetch_ytdlp_fallback_sync(yt_q, v, canonical=canonical, limit=5))

    rank_query = q or VIBE_QUERIES.get(v, "")
    scored: list[tuple[float, dict[str, Any]]] = []
    seen_keys: set[str] = set()
    for cand in candidates:
        title_low = str(cand.get("title") or "").strip().lower()
        artist_low = str(cand.get("artist") or "").strip().lower()
        dedup = f"{title_low}::{artist_low}"
        if not title_low or dedup in seen_keys:
            continue
        seen_keys.add(dedup)
        sc = score_track_relevance(cand, rank_query, canonical=canonical)
        if sc <= -100.0 and q:
            continue
        clean = {k: val for k, val in cand.items() if k != "_popularity_boost"}
        scored.append((sc, clean))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    tracks = [item for _, item in scored][:limit]

    if tracks and canonical and not tracks[0].get("artwork_url"):
        tracks[0]["artwork_url"] = canonical.get("artwork_url") or ""

    if tracks:
        with _CACHE_LOCK:
            _SEARCH_CACHE[cache_key] = (now, tracks)
    return tracks


async def search_ad_free_tracks(
    query: str = "",
    vibe: str = "party",
    source: str = "stream",
    limit: int = 12,
) -> list[dict[str, Any]]:
    return await asyncio.to_thread(search_ad_free_tracks_sync, query, vibe, source, limit)


def race_earliest_track_sync(query: str, vibe: str = "party") -> dict[str, Any] | None:
    """Return the uniquely verified full-length official track without picking unrelated knockoffs."""
    q = query.strip()
    if not q:
        return None
    hits = search_ad_free_tracks_sync(query=q, vibe=vibe, limit=5)
    if hits:
        return hits[0]
    canonical = resolve_canonical_identity(q)
    yt_q = f"{canonical['artist']} {canonical['title']} official audio" if canonical else f"{q} official audio"
    yt_hits = _fetch_ytdlp_fallback_sync(yt_q, vibe=vibe, canonical=canonical, limit=3)
    return yt_hits[0] if yt_hits else None
