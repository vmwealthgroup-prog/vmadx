import json

import pytest

from engine.execution_journal import (
    ExecutionJournal,
    ExecutionJournalError,
    JOURNAL_SCHEMA,
)


def test_append_is_durable_and_sequence_is_monotonic(tmp_path):
    journal = ExecutionJournal(tmp_path / "execution.json")
    first = journal.append({"key": "A_CE", "phase": "PREPARED"}, "INTENT")
    second = journal.append({"key": "A_CE", "phase": "SUBMITTING"}, "BEFORE_SUBMIT")

    loaded = journal.load()
    assert loaded["schema"] == JOURNAL_SCHEMA
    assert [event["sequence"] for event in loaded["events"]] == [1, 2]
    assert first["event"] == "INTENT"
    assert second["execution"]["phase"] == "SUBMITTING"
    assert journal.latest("A_CE")["sequence"] == 2


def test_latest_can_filter_by_strategy_key(tmp_path):
    journal = ExecutionJournal(tmp_path / "execution.json")
    journal.append({"key": "A_CE", "phase": "OPEN"}, "A_OPEN")
    journal.append({"key": "B_PE", "phase": "OPEN"}, "B_OPEN")
    assert journal.latest("A_CE")["execution"]["key"] == "A_CE"


def test_corrupt_journal_fails_closed_without_overwriting(tmp_path):
    path = tmp_path / "execution.json"
    path.write_text("{broken", encoding="utf-8")
    journal = ExecutionJournal(path)

    with pytest.raises(ExecutionJournalError, match="unreadable"):
        journal.append({"key": "A_CE"}, "INTENT")
    assert path.read_text(encoding="utf-8") == "{broken"


def test_invalid_schema_fails_closed(tmp_path):
    path = tmp_path / "execution.json"
    path.write_text(json.dumps({"schema": 999, "events": []}), encoding="utf-8")

    with pytest.raises(ExecutionJournalError, match="invalid schema"):
        ExecutionJournal(path).latest()


def test_non_finite_snapshot_is_rejected_before_write(tmp_path):
    path = tmp_path / "execution.json"
    journal = ExecutionJournal(path)

    with pytest.raises(ValueError):
        journal.append({"key": "A_CE", "price": float("nan")}, "INTENT")
    assert not path.exists()


def test_write_failure_raises_and_does_not_report_success(tmp_path, monkeypatch):
    journal = ExecutionJournal(tmp_path / "execution.json")

    def fail(_):
        raise OSError("disk full")

    monkeypatch.setattr(journal, "_atomic_write", fail)
    with pytest.raises(OSError, match="disk full"):
        journal.append({"key": "A_CE"}, "INTENT")


def test_persist_adapter_records_coordinator_snapshots(tmp_path):
    journal = ExecutionJournal(tmp_path / "execution.json")
    journal.persist({"key": "A_CE", "phase": "PREPARED"})
    journal.persist({"key": "A_CE", "phase": "BUY_LEG_SUBMITTING"})

    loaded = journal.load()
    assert [event["event"] for event in loaded["events"]] == [
        "PREPARED", "BUY_LEG_SUBMITTING"
    ]
    assert journal.latest("A_CE")["execution"]["phase"] == "BUY_LEG_SUBMITTING"
