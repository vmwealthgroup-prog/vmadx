"""Append-only, fail-closed journal for multi-leg broker execution.

This journal is deliberately separate from best-effort dashboard state. Every
execution transition is written atomically before the caller may continue to
the next broker action. Corrupt or unreadable journals raise; they are never
silently reset.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


JOURNAL_SCHEMA = 1
DEFAULT_JOURNAL_FILE = Path("logs") / "execution_journal.json"


class ExecutionJournalError(RuntimeError):
    """Journal could not safely read or durably record execution state."""


class ExecutionJournal:
    def __init__(self, path: str | os.PathLike = DEFAULT_JOURNAL_FILE):
        self.path = Path(path)

    def load(self) -> dict:
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return {"schema": JOURNAL_SCHEMA, "events": []}
        except (OSError, ValueError) as exc:
            raise ExecutionJournalError(f"Execution journal unreadable: {exc}") from exc

        if (not isinstance(data, dict)
                or data.get("schema") != JOURNAL_SCHEMA
                or not isinstance(data.get("events"), list)):
            raise ExecutionJournalError("Execution journal has an invalid schema")
        return data

    def append(self, execution: dict, event: str) -> dict:
        if not isinstance(execution, dict) or not event:
            raise ValueError("execution snapshot and event name are required")

        # Validate serializability before touching the existing journal.
        snapshot = json.loads(json.dumps(execution, allow_nan=False, default=str))
        current = self.load()
        record = {
            "sequence": len(current["events"]) + 1,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": str(event),
            "execution": snapshot,
        }
        updated = {"schema": JOURNAL_SCHEMA, "events": current["events"] + [record]}
        self._atomic_write(updated)
        return record

    def persist(self, execution: dict) -> dict:
        """Callable persistence adapter for MultiLegEntryCoordinator.persist.

        The coordinator supplies a complete snapshot at every transition. The
        phase is recorded as the journal event so callers cannot accidentally
        persist only best-effort dashboard state.
        """
        if not isinstance(execution, dict):
            raise ValueError("execution snapshot must be a dictionary")
        event = str(execution.get("phase") or "STATE_UPDATE")
        return self.append(execution, event)

    def latest(self, execution_key: str | None = None) -> dict | None:
        for record in reversed(self.load()["events"]):
            snapshot = record.get("execution") or {}
            if execution_key is None or snapshot.get("key") == execution_key:
                return record
        return None

    def _atomic_write(self, data: dict) -> None:
        directory = self.path.parent
        try:
            directory.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(
                dir=str(directory), prefix=".execution-journal-", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, indent=2, allow_nan=False)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
                # Persist the directory entry where supported.
                dir_fd = os.open(str(directory), os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except Exception:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
        except Exception as exc:
            raise ExecutionJournalError(
                f"Execution journal durable write failed: {exc}"
            ) from exc
