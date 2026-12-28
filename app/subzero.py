from __future__ import annotations

import datetime
import json
import re
import sqlite3
import subprocess
import threading
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from .models import SubZeroChatMessage, SubZeroIdeaItem


GITHUB_REPO = "sarveshv25/cue-all"


class SubZeroChatbot:
    """Interactive technical support, latency telemetry assistant, and structured feedback logger."""

    def __init__(self, db_path: Path, json_log_path: Path) -> None:
        self.db_path = db_path
        self.json_log_path = json_log_path
        self._lock = threading.RLock()
        self._init_storage()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_storage(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_messages (
                    id TEXT PRIMARY KEY,
                    role TEXT NOT NULL,
                    category TEXT NOT NULL,
                    content TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    saved_log_id TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS feedback_entries (
                    id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    category TEXT NOT NULL,
                    text TEXT NOT NULL,
                    skew_ms REAL NOT NULL DEFAULT 0.0,
                    dsp_latency_ms REAL NOT NULL DEFAULT 0.0,
                    xrun_count INTEGER NOT NULL DEFAULT 0,
                    linked_devices TEXT NOT NULL DEFAULT '[]',
                    github_issue_url TEXT
                )
                """
            )
            cnt = conn.execute("SELECT COUNT(*) AS c FROM chat_messages").fetchone()["c"]
            if cnt == 0:
                welcome = (
                    "SubZero online. Ask about 48.0 kHz clock sync, A2DP setup, or share a latency report or feature idea — "
                    "I log feedback directly with live engine telemetry."
                )
                conn.execute(
                    "INSERT INTO chat_messages (id, role, category, content, timestamp, saved_log_id) VALUES (?, 'assistant', 'question', ?, ?, NULL)",
                    (f"msg-{uuid.uuid4().hex[:8]}", welcome, self._now_iso()),
                )
            conn.commit()
        self._sync_json_export()

    @staticmethod
    def _now_iso() -> str:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()

    @staticmethod
    def _classify_message(text: str, requested_category: str) -> str:
        if requested_category in ("question", "latency", "idea"):
            return requested_category
        low = text.lower()
        if any(tok in low for tok in ("idea:", "feature", "add ", "support ", "wish ", "could you", "suggestion", "roadmap")):
            return "idea"
        if any(tok in low for tok in ("lag", "delay", "drift", "skew", "crackle", "static", "stutter", "out of sync", "cutout", "latency", "echo")):
            return "latency"
        return "question"

    def _build_github_issue_url(self, category: str, text: str, telemetry: dict[str, Any]) -> str:
        prefix = "[Feature Idea]" if category == "idea" else "[Latency Report]"
        title = f"{prefix} {text[:72].strip()}"
        linked = telemetry.get("linked_devices") or []
        body = (
            f"### Category\n{category}\n\n"
            f"### User Notes\n{text}\n\n"
            f"### Live Engine Telemetry\n"
            f"- Inter-device skew: {telemetry.get('skew_ms', 0.0)} ms\n"
            f"- DSP latency: {telemetry.get('dsp_latency_ms', 0.0)} ms\n"
            f"- XRuns: {telemetry.get('xrun_count', 0)}\n"
            f"- Linked devices: {', '.join(linked) if linked else 'None'}\n"
        )
        qs = urllib.parse.urlencode({"title": title, "body": body})
        return f"https://github.com/{GITHUB_REPO}/issues/new?{qs}"

    def _try_gh_issue_create(self, category: str, text: str, telemetry: dict[str, Any]) -> str | None:
        prefix = "[Feature Idea]" if category == "idea" else "[Latency Report]"
        title = f"{prefix} {text[:72].strip()}"
        linked = telemetry.get("linked_devices") or []
        body = (
            f"Submitted via cue (all) SubZero Chatbot\n\n"
            f"{text}\n\n"
            f"Telemetry: skew={telemetry.get('skew_ms', 0.0)}ms | "
            f"dsp={telemetry.get('dsp_latency_ms', 0.0)}ms | "
            f"xruns={telemetry.get('xrun_count', 0)} | "
            f"devices={', '.join(linked) or 'none'}"
        )
        try:
            res = subprocess.run(
                ["gh", "issue", "create", "-R", GITHUB_REPO, "--title", title, "--body", body],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            out = (res.stdout or "").strip()
            if res.returncode == 0 and out.startswith("https://"):
                return out.splitlines()[-1].strip()
        except Exception:
            pass
        return None

    def _sync_json_export(self) -> None:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM feedback_entries ORDER BY timestamp DESC LIMIT 100").fetchall()
            items = [
                {
                    "id": r["id"],
                    "timestamp": r["timestamp"],
                    "category": r["category"],
                    "text": r["text"],
                    "skew_ms": r["skew_ms"],
                    "dsp_latency_ms": r["dsp_latency_ms"],
                    "xrun_count": r["xrun_count"],
                    "linked_devices": json.loads(r["linked_devices"] or "[]"),
                    "github_issue_url": r["github_issue_url"],
                }
                for r in rows
            ]
        self.json_log_path.parent.mkdir(parents=True, exist_ok=True)
        self.json_log_path.write_text(json.dumps({"entries": items}, indent=2), encoding="utf-8")

    @staticmethod
    def _detect_action(text: str) -> dict[str, Any] | None:
        low = text.lower().strip()
        if any(k in low for k in ("scan device", "refresh device", "find bluetooth", "find device")):
            return {"type": "scan_devices"}

        eq_map = {
            "bass boost": "bass_boost",
            "vocal clarity": "vocal_clarity",
            "surround theater": "surround_theater",
            "night mode": "night_mode",
            "electronic": "electronic",
            "acoustic": "acoustic",
            "flat eq": "flat",
            "reset eq": "flat",
        }
        for phrase, preset in eq_map.items():
            if phrase in low:
                return {"type": "set_eq_preset", "preset": preset}

        room_map = {
            "party circle": "party_circle",
            "party mode": "party_circle",
            "stereo pair": "stereo_pair",
            "quad surround": "quad_surround",
            "5.1": "5_1_theater",
            "theater": "5_1_theater",
        }
        for phrase, preset in room_map.items():
            if phrase in low:
                return {"type": "set_room_preset", "preset": preset}

        if any(k in low for k in ("switch to mono", "mono mode", "enable mono", "set mono")):
            return {"type": "set_channel_mode", "mode": "mono"}
        if any(k in low for k in ("switch to stereo", "stereo mode", "enable stereo", "set stereo")):
            return {"type": "set_channel_mode", "mode": "stereo"}
        if any(k in low for k in ("smart auto", "auto channel")):
            return {"type": "set_channel_mode", "mode": "auto"}

        if any(k in low for k in ("earphones only", "filter earphones", "show earphones")):
            return {"type": "set_device_filter", "filter": "earphones"}
        if any(k in low for k in ("speakers only", "filter speakers", "show speakers")):
            return {"type": "set_device_filter", "filter": "speakers"}
        if any(k in low for k in ("mixed devices", "all devices", "show mixed")):
            return {"type": "set_device_filter", "filter": "both"}

        if "unmute" in low and any(k in low for k in ("master", "audio", "sound", "volume")):
            return {"type": "set_master_mute", "muted": False}
        if "mute" in low and any(k in low for k in ("master", "audio", "sound", "volume")):
            return {"type": "set_master_mute", "muted": True}

        vol_match = re.search(r"(?:set\s+)?(?:master\s+)?vol(?:ume)?\s*(?:to\s*)?(\d{1,3})\s*%?", low)
        if vol_match:
            pct = max(0, min(150, int(vol_match.group(1))))
            return {"type": "set_master_volume", "volume": round(pct / 100.0, 2), "pct": pct}
        return None

    @staticmethod
    def _suggest_followups(resolved_cat: str, text: str, action: dict[str, Any] | None) -> list[str]:
        if action:
            atype = action.get("type")
            if atype == "set_eq_preset":
                return ["Check live sync", "Switch to Party Circle", "Reset EQ to Flat"]
            if atype == "scan_devices":
                return ["Check live sync", "Earphones only", "Apply Bass Boost"]
            if atype == "set_room_preset":
                return ["Apply Surround Theater", "Check live sync", "Set volume 85%"]
            return ["Check live sync", "Apply Bass Boost", "Scan devices"]
        if resolved_cat == "latency":
            return ["Check live sync", "Scan devices", "Switch to Smart Auto"]
        if resolved_cat == "idea":
            return ["Check live sync", "What can you do?", "Apply Night Mode"]
        low = text.lower()
        if any(k in low for k in ("hi", "hello", "hey", "help", "what can you")):
            return ["Check live sync", "Apply Bass Boost", "Scan devices"]
        return ["Apply Bass Boost", "Switch to Party Circle", "Android OTA guide"]

    def _compose_reply(
        self,
        text: str,
        category: str,
        telemetry: dict[str, Any],
        saved_entry: SubZeroIdeaItem | None,
        action: dict[str, Any] | None = None,
    ) -> str:
        low = text.lower()
        skew = float(telemetry.get("skew_ms", 0.0))
        dsp_ms = float(telemetry.get("dsp_latency_ms", 0.0))
        xruns = int(telemetry.get("xrun_count", 0))
        hfp_ok = bool(telemetry.get("hfp_protected", True))
        devices = telemetry.get("devices") or []
        linked = [d for d in devices if d.get("enabled")]
        capture_active = bool(telemetry.get("capture_active", False))

        if action:
            atype = action["type"]
            if atype == "scan_devices":
                return f"Scanned Bluetooth & audio endpoints — {len(devices)} device(s) detected, {len(linked)} currently linked."
            if atype == "set_eq_preset":
                label = action["preset"].replace("_", " ").title()
                return f"Applied Master EQ preset: {label}. You can fine-tune individual bands anytime in the EQ ▾ popover."
            if atype == "set_room_preset":
                label = action["preset"].replace("_", " ").title()
                return f"Switched 2D Spatial Node Radar to {label} layout."
            if atype == "set_channel_mode":
                return f"Channel routing set to {action['mode'].title()} mode."
            if atype == "set_device_filter":
                return f"Device filter updated to {action['filter'].title()}."
            if atype == "set_master_mute":
                return "Master audio muted." if action["muted"] else "Master audio unmuted."
            if atype == "set_master_volume":
                return f"Master volume set to {action['pct']}% with smooth gain ramping."

        if category == "idea" and saved_entry:
            return (
                f"Logged feature idea ({saved_entry.id}) to the structured feedback log"
                + (f" and opened GitHub issue." if saved_entry.github_issue_url and "/issues/new" not in saved_entry.github_issue_url else " (use the GitHub link badge to file as an issue anytime).")
                + f" Captured with live state: {len(linked)} linked device(s), {skew:.1f} ms skew."
            )

        if category == "latency" and saved_entry:
            diag_parts = [
                f"Saved latency report ({saved_entry.id}) with live diagnostics:",
                f"skew {skew:.1f} ms, DSP {dsp_ms:.2f} ms, XRuns {xruns}, HFP shield {'locked' if hfp_ok else 'off'}.",
            ]
            if any(d.get("native_sample_rate", 48000) != 48000 for d in linked):
                diag_parts.append("Cubic ASRC is actively resampling 44.1 kHz earbuds onto 48.0 kHz.")
            if not capture_active:
                diag_parts.append("System Loopback is currently idle until OS audio plays or a loopback endpoint is active.")
            diag_parts.append("Per-device ring buffers remain clamped at 8.0 ms (384 frames) to prevent static buildup.")
            return " ".join(diag_parts)

        if any(re.search(rf"\b{w}\b", low) for w in ("hi", "hello", "hey", "yo", "sup")) or any(k in low for k in ("who are you", "what can you", "help")):
            return (
                f"Hey! I'm SubZero — your live audio & sync assistant ({len(linked)} linked, {skew:.1f} ms skew). "
                "Ask me about sync diagnostics, Android setup, or tell me to run actions like 'Apply Bass Boost', 'Switch to Party Circle', 'Scan devices', or 'Set volume 80%'."
            )

        # General setup / architecture Q&A grounded in live engine state
        if any(k in low for k in ("volume", "loud", "quiet", "mute", "scroll")):
            return (
                "Scroll your mouse wheel over the Master or per-device sliders in the bottom bar for smooth gain-ramped volume control, "
                "or use your hardware-controlled Bluetooth device buttons and OS system volume."
            )
        if any(k in low for k in ("eq", "equalizer", "bass", "treble", "vocal")):
            return (
                "Open EQ ▾ in the bottom-right corner for the 10-band (31 Hz–16 kHz) Master & per-device equalizer, "
                "or tell me 'Apply Bass Boost', 'Vocal Clarity', 'Surround Theater', or 'Night Mode'."
            )
        if any(k in low for k in ("hfp", "hands", "call", "codec", "aac", "mic", "static", "crackle")):
            return (
                f"Bluetooth HFP/SCO telephony profiles are automatically muted ({'A2DP Locked' if hfp_ok else 'Standby'}) "
                "so radio bandwidth stays dedicated to stereo A2DP, paired with an 8 ms SPSC cap and -0.3 dBFS brickwall limiter."
            )
        if any(k in low for k in ("android", "phone", "apk", "ota", "mobile")):
            return (
                "Android builds run through Capacitor + native Rust AAudio/cpal core & GitHub Pages Live OTA. "
                "On Android 10+, accept MediaProjection for AudioPlaybackCapture, or enable LE Audio / Samsung Dual Audio."
            )
        if any(k in low for k in ("status", "sync", "device", "bluetooth", "rate", "khz", "latency", "how", "check")):
            summary_devs = ", ".join(
                f"{d.get('name')} ({d.get('codec_label', 'A2DP')} · {(d.get('native_sample_rate', 48000)/1000):.1f}→48k · +{d.get('compensating_delay_ms', 0):.0f}ms)"
                for d in linked
            ) or "none linked yet"
            return (
                f"Live status: Sync {'Locked' if skew < 0.35 else 'Aligning'} at {skew:.1f} ms skew, "
                f"DSP {dsp_ms:.2f} ms, 48.0 kHz Float32 Cubic ASRC (8 ms / 384-frame ring cap, 25 ms hardware clock poll). "
                f"Linked: {summary_devs}."
            )

        return (
            f"Ready ({len(linked)} linked · {skew:.1f} ms skew · 48.0 kHz). "
            "Try asking 'Check live sync', 'Apply Bass Boost', 'Scan devices', or switch to Latency / Idea mode to log feedback."
        )

    def handle_chat(
        self,
        message: str,
        category: str = "auto",
        telemetry: dict[str, Any] | None = None,
        sync_to_github: bool = False,
    ) -> dict[str, Any]:
        text = message.strip()
        tel = telemetry or {}
        action = self._detect_action(text) if category in ("auto", "question") else None
        resolved_cat = "question" if action else self._classify_message(text, category)
        now_iso = self._now_iso()

        linked_names = [
            str(d.get("name"))
            for d in (tel.get("devices") or [])
            if d.get("enabled")
        ]
        tel_meta = {
            "skew_ms": round(float(tel.get("skew_ms", 0.0)), 2),
            "dsp_latency_ms": round(float(tel.get("dsp_latency_ms", 0.0)), 2),
            "xrun_count": int(tel.get("xrun_count", 0)),
            "linked_devices": linked_names,
        }

        saved_item: SubZeroIdeaItem | None = None
        if resolved_cat in ("idea", "latency"):
            item_id = f"fb-{uuid.uuid4().hex[:8]}"
            issue_url = (
                self._try_gh_issue_create(resolved_cat, text, tel_meta)
                if sync_to_github
                else None
            ) or self._build_github_issue_url(resolved_cat, text, tel_meta)

            saved_item = SubZeroIdeaItem(
                id=item_id,
                timestamp=now_iso,
                category=resolved_cat,  # type: ignore[arg-type]
                text=text,
                skew_ms=tel_meta["skew_ms"],
                dsp_latency_ms=tel_meta["dsp_latency_ms"],
                xrun_count=tel_meta["xrun_count"],
                linked_devices=linked_names,
                github_issue_url=issue_url,
            )
            with self._lock, self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO feedback_entries
                    (id, timestamp, category, text, skew_ms, dsp_latency_ms, xrun_count, linked_devices, github_issue_url)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        saved_item.id,
                        saved_item.timestamp,
                        saved_item.category,
                        saved_item.text,
                        saved_item.skew_ms,
                        saved_item.dsp_latency_ms,
                        saved_item.xrun_count,
                        json.dumps(saved_item.linked_devices),
                        saved_item.github_issue_url,
                    ),
                )
                conn.commit()
            self._sync_json_export()

        reply_text = self._compose_reply(text, resolved_cat, tel, saved_item, action=action)
        user_msg = SubZeroChatMessage(
            id=f"msg-{uuid.uuid4().hex[:8]}",
            role="user",
            category=resolved_cat,  # type: ignore[arg-type]
            content=text,
            timestamp=now_iso,
            saved_log_id=saved_item.id if saved_item else None,
        )
        bot_msg = SubZeroChatMessage(
            id=f"msg-{uuid.uuid4().hex[:8]}",
            role="assistant",
            category=resolved_cat,  # type: ignore[arg-type]
            content=reply_text,
            timestamp=self._now_iso(),
            saved_log_id=saved_item.id if saved_item else None,
        )

        with self._lock, self._connect() as conn:
            for m in (user_msg, bot_msg):
                conn.execute(
                    "INSERT INTO chat_messages (id, role, category, content, timestamp, saved_log_id) VALUES (?, ?, ?, ?, ?, ?)",
                    (m.id, m.role, m.category, m.content, m.timestamp, m.saved_log_id),
                )
            conn.commit()

        return {
            "reply": bot_msg.model_dump(),
            "saved_entry": saved_item.model_dump() if saved_item else None,
            "action": action,
            "suggestions": self._suggest_followups(resolved_cat, text, action),
            "messages": [m.model_dump() for m in self.get_messages()],
            "ideas": [i.model_dump() for i in self.get_ideas()],
        }

    def clear_messages(self) -> list[SubZeroChatMessage]:
        welcome = (
            "SubZero ready. Ask about 48.0 kHz sync, try 'Apply Bass Boost' or 'Scan devices', "
            "or switch to Latency / Idea mode to log feedback."
        )
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM chat_messages")
            conn.execute(
                "INSERT INTO chat_messages (id, role, category, content, timestamp, saved_log_id) VALUES (?, 'assistant', 'question', ?, ?, NULL)",
                (f"msg-{uuid.uuid4().hex[:8]}", welcome, self._now_iso()),
            )
            conn.commit()
        return self.get_messages()

    def get_messages(self, limit: int = 40) -> list[SubZeroChatMessage]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, role, category, content, timestamp, saved_log_id FROM "
                "(SELECT rowid AS _rid, id, role, category, content, timestamp, saved_log_id FROM chat_messages ORDER BY rowid DESC LIMIT ?) "
                "ORDER BY _rid ASC",
                (limit,),
            ).fetchall()
            return [
                SubZeroChatMessage(
                    id=r["id"],
                    role=r["role"],
                    category=r["category"],
                    content=r["content"],
                    timestamp=r["timestamp"],
                    saved_log_id=r["saved_log_id"],
                )
                for r in rows
            ]

    def get_ideas(self, limit: int = 30) -> list[SubZeroIdeaItem]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM feedback_entries ORDER BY timestamp DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [
                SubZeroIdeaItem(
                    id=r["id"],
                    timestamp=r["timestamp"],
                    category=r["category"],
                    text=r["text"],
                    skew_ms=float(r["skew_ms"]),
                    dsp_latency_ms=float(r["dsp_latency_ms"]),
                    xrun_count=int(r["xrun_count"]),
                    linked_devices=json.loads(r["linked_devices"] or "[]"),
                    github_issue_url=r["github_issue_url"],
                )
                for r in rows
            ]
