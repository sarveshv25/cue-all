from __future__ import annotations

import datetime
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .models import StarterPlaylist, SubZeroSignalRequest, SubZeroTasteProfile


# Curated genre playlists exposed in SubZero UI so DJs/users pick exact songs cleanly
GENRE_CATALOG: list[dict[str, Any]] = [
    {"id": "foryou", "label": "For You", "vibe": "party", "bpm": 122.0, "energy": 0.72, "query": "top hits dance party"},
    {"id": "bollywood", "label": "Bollywood", "vibe": "bollywood", "bpm": 124.0, "energy": 0.85, "query": "arijit singh pritam bollywood party"},
    {"id": "pop", "label": "Pop Hits", "vibe": "pop", "bpm": 118.0, "energy": 0.76, "query": "weeknd dua lipa pop hits"},
    {"id": "edm", "label": "EDM / House", "vibe": "edm", "bpm": 128.0, "energy": 0.88, "query": "calvin harris fred again house edm"},
    {"id": "hiphop", "label": "Hip-Hop", "vibe": "hiphop", "bpm": 98.0, "energy": 0.75, "query": "drake travis scott hip hop"},
    {"id": "party", "label": "Club / Party", "vibe": "party", "bpm": 126.0, "energy": 0.88, "query": "pitbull club party remix"},
    {"id": "chill", "label": "Chill / Lo-Fi", "vibe": "chill", "bpm": 92.0, "energy": 0.38, "query": "lofi chill beats ambient"},
    {"id": "rock", "label": "Rock / Indie", "vibe": "rock", "bpm": 120.0, "energy": 0.74, "query": "arctic monkeys imagine dragons"},
]


class SubZeroEngine:
    """Lightweight SQLite-backed AI music recommender & multi-genre playlist curator.

    Uses an in-memory cached taste profile so telemetry / UI reads have zero SQLite overhead.
    """

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self._suppressed_genres: set[str] = set()
        self._suppressed_bpm_buckets: set[int] = set()
        self._suppressed_titles: set[str] = set()
        self._cached_profile: SubZeroTasteProfile = SubZeroTasteProfile()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS taste_profile (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    preferred_bpm REAL NOT NULL DEFAULT 122.0,
                    preferred_energy REAL NOT NULL DEFAULT 0.68,
                    genre_weights TEXT NOT NULL DEFAULT '{}',
                    artist_weights TEXT NOT NULL DEFAULT '{}',
                    total_signals INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS taste_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    title TEXT,
                    artist TEXT,
                    genre TEXT,
                    bpm REAL,
                    energy REAL,
                    weight INTEGER
                )
                """
            )
            cur = conn.execute("SELECT COUNT(*) AS cnt FROM taste_profile WHERE id = 1").fetchone()
            if cur and cur["cnt"] == 0:
                conn.execute(
                    "INSERT INTO taste_profile (id, preferred_bpm, preferred_energy, genre_weights, artist_weights, total_signals) "
                    "VALUES (1, 122.0, 0.68, ?, ?, 0)",
                    (json.dumps({"party": 1.0, "edm": 1.0}), json.dumps({})),
                )
            conn.commit()
            self._reload_profile_cache(conn)

    def _reload_profile_cache(self, conn: sqlite3.Connection) -> None:
        row = conn.execute("SELECT * FROM taste_profile WHERE id = 1").fetchone()
        if not row:
            self._cached_profile = SubZeroTasteProfile()
            return
        self._cached_profile = SubZeroTasteProfile(
            preferred_bpm=round(float(row["preferred_bpm"]), 1),
            preferred_energy=round(float(row["preferred_energy"]), 3),
            genre_weights=json.loads(row["genre_weights"] or "{}"),
            favorite_artists=json.loads(row["artist_weights"] or "{}"),
            suppressed_genres=sorted(self._suppressed_genres),
            total_signals=int(row["total_signals"]),
        )

    def get_genres(self) -> list[dict[str, Any]]:
        return GENRE_CATALOG

    def get_starter_playlists(self, hour: int | None = None) -> list[StarterPlaylist]:
        if hour is None:
            hour = datetime.datetime.now().hour
        slot = "late_night" if (22 <= hour or hour < 5) else ("evening_party" if 17 <= hour < 22 else "daytime")
        return [
            StarterPlaylist(
                id="bass_bollywood_club",
                title="Bollywood & Party Club",
                subtitle="High-energy 126 BPM party hits & remixes",
                vibe="bollywood",
                target_bpm=126.0,
                target_energy=0.86,
                time_slot=slot,
            ),
            StarterPlaylist(
                id="high_energy_rave",
                title="EDM, House & Rave",
                subtitle="Driving 130 BPM festival drops & basslines",
                vibe="edm",
                target_bpm=130.0,
                target_energy=0.90,
                time_slot=slot,
            ),
            StarterPlaylist(
                id="late_night_deep_house",
                title="Pop & Late Night Flow",
                subtitle="Smooth 120 BPM grooves & chart favorites",
                vibe="pop",
                target_bpm=120.0,
                target_energy=0.72,
                time_slot=slot,
            ),
            StarterPlaylist(
                id="spatial_chill",
                title="Spatial Chill & Lo-Fi",
                subtitle="Warm wide-stage atmospheric textures",
                vibe="chill",
                target_bpm=92.0,
                target_energy=0.38,
                time_slot=slot,
            ),
        ]

    def get_profile(self) -> SubZeroTasteProfile:
        with self._lock:
            return self._cached_profile

    def record_signal(self, req: SubZeroSignalRequest) -> SubZeroTasteProfile:
        weight = 0
        if req.event in ("like", "replay") or (req.event == "complete" and req.listen_ratio >= 0.80):
            weight = 3
        elif req.event == "skip" and req.listen_sec < 25.0:
            weight = -3
        elif 0.40 <= req.listen_ratio < 0.80:
            weight = 1
        elif req.event == "complete":
            weight = 2

        genre = (req.genre or "electronic").strip().lower()
        artist = (req.artist or "").strip()
        bpm_bucket = int(round(req.bpm / 8.0) * 8)

        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM taste_profile WHERE id = 1").fetchone()
            pref_bpm = float(row["preferred_bpm"]) if row else 122.0
            pref_energy = float(row["preferred_energy"]) if row else 0.68
            g_weights: dict[str, float] = json.loads(row["genre_weights"] or "{}") if row else {}
            a_weights: dict[str, float] = json.loads(row["artist_weights"] or "{}") if row else {}
            total = int(row["total_signals"]) if row else 0

            if weight > 0:
                alpha = 0.25 if weight >= 3 else 0.12
                if req.bpm > 50:
                    pref_bpm = (1.0 - alpha) * pref_bpm + alpha * float(req.bpm)
                pref_energy = (1.0 - alpha) * pref_energy + alpha * float(req.energy)
                g_weights[genre] = round(max(-10.0, g_weights.get(genre, 0.0) + weight), 2)
                if artist:
                    a_weights[artist] = round(max(-10.0, a_weights.get(artist, 0.0) + weight), 2)
                self._suppressed_genres.discard(genre)
            elif weight < 0:
                g_weights[genre] = round(max(-10.0, g_weights.get(genre, 0.0) + weight), 2)
                if artist:
                    a_weights[artist] = round(max(-10.0, a_weights.get(artist, 0.0) + weight), 2)
                if genre:
                    self._suppressed_genres.add(genre)
                if bpm_bucket > 0:
                    self._suppressed_bpm_buckets.add(bpm_bucket)
                if req.title:
                    self._suppressed_titles.add(req.title.strip().lower())

            conn.execute(
                "UPDATE taste_profile SET preferred_bpm=?, preferred_energy=?, genre_weights=?, artist_weights=?, total_signals=? WHERE id=1",
                (pref_bpm, pref_energy, json.dumps(g_weights), json.dumps(a_weights), total + 1),
            )
            conn.execute(
                "INSERT INTO taste_events (ts, title, artist, genre, bpm, energy, weight) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (time.time(), req.title, artist, genre, req.bpm, req.energy, weight),
            )
            conn.commit()
            self._reload_profile_cache(conn)
            return self._cached_profile

    def score_and_filter_candidates(
        self,
        candidates: list[dict[str, Any]],
        seed_bpm: float | None = None,
        seed_energy: float | None = None,
        exclude_titles: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        prof = self.get_profile()
        target_bpm = seed_bpm or prof.preferred_bpm
        target_energy = seed_energy if seed_energy is not None else prof.preferred_energy
        excluded = {t.lower() for t in (exclude_titles or set())} | self._suppressed_titles

        scored: list[tuple[float, dict[str, Any]]] = []
        for cand in candidates:
            title_low = str(cand.get("title") or "").strip().lower()
            if not title_low or title_low in excluded:
                continue
            c_genre = str(cand.get("genre") or cand.get("vibe") or "").strip().lower()
            c_bpm = float(cand.get("bpm") or target_bpm)
            c_bpm_bucket = int(round(c_bpm / 8.0) * 8)

            if c_genre and c_genre in self._suppressed_genres and c_bpm_bucket in self._suppressed_bpm_buckets:
                continue

            bpm_diff_pct = abs(c_bpm - target_bpm) / max(1.0, target_bpm)
            bpm_score = 4.0 if bpm_diff_pct <= 0.06 else max(0.0, 2.0 - bpm_diff_pct * 5.0)
            c_energy = float(cand.get("energy") or target_energy)
            energy_score = 2.0 - abs(c_energy - target_energy) * 2.0
            genre_score = prof.genre_weights.get(c_genre, 0.0) * 0.4
            artist_score = prof.favorite_artists.get(str(cand.get("artist") or ""), 0.0) * 0.5
            total = bpm_score + energy_score + genre_score + artist_score
            scored.append((total, cand))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored]

    def pick_best_vibe_query(self) -> tuple[str, str]:
        prof = self.get_profile()
        best_vibe = "bollywood"
        best_w = -999.0
        for g in GENRE_CATALOG:
            v = g["vibe"]
            if v in self._suppressed_genres:
                continue
            w = prof.genre_weights.get(v, 0.0)
            if w > best_w:
                best_w = w
                best_vibe = v

        top_artist = ""
        if prof.favorite_artists:
            top_pair = max(prof.favorite_artists.items(), key=lambda kv: kv[1])
            if top_pair[1] > 1.5:
                top_artist = top_pair[0]
        return best_vibe, top_artist
