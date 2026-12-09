"""Persistent deduplication and thread-tracking state."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import EmailMessage

DEFAULT_RETENTION_DAYS = 30


@dataclass
class TriageState:
    """Tracks per-account checkpoints, processed message IDs, and thread timestamps."""

    checkpoints: dict[str, str] = field(default_factory=dict)
    processed_messages: dict[str, str] = field(default_factory=dict)
    threads: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> TriageState:
        """Load state from disk, returning an empty state if missing or corrupt."""
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()

        return cls(
            checkpoints=dict(raw.get("checkpoints", {})),
            processed_messages=dict(raw.get("processed_messages", {})),
            threads=dict(raw.get("threads", {})),
        )

    def save(self, path: Path) -> None:
        """Persist state atomically to disk, pruning stale entries."""
        self.prune()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "checkpoints": self.checkpoints,
            "processed_messages": self.processed_messages,
            "threads": self.threads,
        }
        tmp_path = path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        tmp_path.replace(path)

    def get_checkpoint(self, account_label: str, fallback_hours: int = 12) -> datetime:
        """Return the last successful run timestamp or fallback lookback."""
        raw_ts = self.checkpoints.get(account_label)
        if raw_ts:
            try:
                parsed = datetime.fromisoformat(raw_ts)
                return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
            except ValueError:
                pass
        return datetime.now(timezone.utc) - timedelta(hours=fallback_hours)

    def set_checkpoint(self, account_label: str, timestamp: datetime) -> None:
        """Update the checkpoint timestamp for an account."""
        ts = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)
        self.checkpoints[account_label] = ts.astimezone(timezone.utc).isoformat()

    def should_process(self, msg: EmailMessage) -> bool:
        """Return True if the message is new or represents a new unread reply in a thread."""
        dedupe_key = f"{msg.account_label}:{msg.message_id}"
        if dedupe_key in self.processed_messages:
            return False

        thread_key = f"{msg.account_label}:{msg.thread_id}"
        if thread_key in self.threads:
            if not msg.is_unread:
                return False
            try:
                last_thread_ts = datetime.fromisoformat(self.threads[thread_key])
                msg_ts = (
                    msg.received_at
                    if msg.received_at.tzinfo
                    else msg.received_at.replace(tzinfo=timezone.utc)
                )
                return msg_ts >= last_thread_ts
            except ValueError:
                return msg.is_unread

        return True

    def mark_processed(self, msg: EmailMessage) -> None:
        """Record a message and update its thread's latest timestamp."""
        ts = (
            msg.received_at
            if msg.received_at.tzinfo
            else msg.received_at.replace(tzinfo=timezone.utc)
        ).astimezone(timezone.utc)
        iso_ts = ts.isoformat()

        dedupe_key = f"{msg.account_label}:{msg.message_id}"
        self.processed_messages[dedupe_key] = iso_ts

        thread_key = f"{msg.account_label}:{msg.thread_id}"
        existing_raw = self.threads.get(thread_key)
        if existing_raw:
            try:
                existing_ts = datetime.fromisoformat(existing_raw)
                if existing_ts >= ts:
                    return
            except ValueError:
                pass
        self.threads[thread_key] = iso_ts

    def prune(self, retention_days: int = DEFAULT_RETENTION_DAYS) -> None:
        """Remove processed message and thread entries older than retention_days."""
        cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
        self.processed_messages = {
            k: v for k, v in self.processed_messages.items() if _is_recent(v, cutoff)
        }
        self.threads = {k: v for k, v in self.threads.items() if _is_recent(v, cutoff)}


def _is_recent(iso_ts: str, cutoff: datetime) -> bool:
    try:
        dt = datetime.fromisoformat(iso_ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt >= cutoff
    except ValueError:
        return False
