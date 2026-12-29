"""Regression tests for the Dec 29 production incident: unsubscribe POSTs failing with
'database is locked' during morning send-batch write pressure, leaving opt-outs unrecorded.
The retry wrapper must survive transient contention, must not retry non-lock errors, and
must give up honestly (raise) when contention is persistent."""
import sqlite3

import pytest

from app import ses


def test_retry_survives_transient_lock_contention(monkeypatch):
    calls = {"n": 0}

    def flaky(token, kind="confirmed"):
        calls["n"] += 1
        if calls["n"] < 3:
            raise sqlite3.OperationalError("database is locked")
        return "recipient@example.com"

    monkeypatch.setattr(ses, "_perform_unsubscribe_once", flaky)
    monkeypatch.setattr(ses.time, "sleep", lambda s: None)
    assert ses.perform_unsubscribe("tok123") == "recipient@example.com"
    assert calls["n"] == 3


def test_no_retry_on_non_lock_operational_error(monkeypatch):
    calls = {"n": 0}

    def broken(token, kind="confirmed"):
        calls["n"] += 1
        raise sqlite3.OperationalError("no such table: sent_messages")

    monkeypatch.setattr(ses, "_perform_unsubscribe_once", broken)
    monkeypatch.setattr(ses.time, "sleep", lambda s: None)
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        ses.perform_unsubscribe("tok123")
    assert calls["n"] == 1  # exactly one attempt — non-lock errors are not transient


def test_persistent_lock_contention_raises_after_four_attempts(monkeypatch):
    calls = {"n": 0}

    def always_locked(token, kind="confirmed"):
        calls["n"] += 1
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(ses, "_perform_unsubscribe_once", always_locked)
    monkeypatch.setattr(ses.time, "sleep", lambda s: None)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        ses.perform_unsubscribe("tok123")
    assert calls["n"] == 4


def test_other_exceptions_propagate_without_retry(monkeypatch):
    calls = {"n": 0}

    def broken(token, kind="confirmed"):
        calls["n"] += 1
        raise ValueError("unexpected")

    monkeypatch.setattr(ses, "_perform_unsubscribe_once", broken)
    monkeypatch.setattr(ses.time, "sleep", lambda s: None)
    with pytest.raises(ValueError):
        ses.perform_unsubscribe("tok123")
    assert calls["n"] == 1


def test_success_on_first_attempt_is_single_pass(monkeypatch):
    calls = {"n": 0}

    def clean(token, kind="confirmed"):
        calls["n"] += 1
        return "ok@example.com"

    monkeypatch.setattr(ses, "_perform_unsubscribe_once", clean)
    monkeypatch.setattr(ses.time, "sleep", lambda s: None)
    assert ses.perform_unsubscribe("tok123") == "ok@example.com"
    assert calls["n"] == 1
