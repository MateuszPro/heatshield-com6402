# This file tests the request versions used by duplicate reviews.
# Genuine edits advance UTC time even for older ISO representations.
# No-op, rejected and rolled-back edits keep their stored versions.

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import IntegrityError

from backend import timestamps


@pytest.fixture
def versioned_request(authorised_client, valid_payload):
    response = authorised_client.post("/api/requests", json=valid_payload)
    assert response.status_code == 201
    return response.get_json()


def as_utc(value):
    """Interpret legacy naive request times as the documented UTC time."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def saved_state(db_path):
    """Include audit rows so failed updates cannot leave partial history."""
    with closing(sqlite3.connect(db_path)) as db:
        return (
            db.execute("SELECT * FROM support_requests ORDER BY id").fetchall(),
            db.execute("SELECT * FROM audit_logs ORDER BY id").fetchall(),
        )


@pytest.mark.parametrize(
    "previous, now, expected",
    [
        ("2026-11-22T10:00:00Z", "2026-11-22T10:00:00.000Z", "2026-11-22T10:00:00.001Z"),
        ("2026-11-22T10:00:00.123456Z", "2026-11-22T10:00:00.123Z", "2026-11-22T10:00:00.124Z"),
        ("2026-11-22T12:00:00.123+02:00", "2026-11-22T10:00:00.123Z", "2026-11-22T10:00:00.124Z"),
        ("2026-11-22T08:00:00.123-02:00", "2026-11-22T10:00:00.123Z", "2026-11-22T10:00:00.124Z"),
        ("2026-11-22 10:00:00.123+00:00", "2026-11-22T10:00:00.123Z", "2026-11-22T10:00:00.124Z"),
        ("2026-11-22T10:00:00.123", "2026-11-22T10:00:00.123Z", "2026-11-22T10:00:00.124Z"),
        ("2026-11-22T10:00:00.999999Z", "2026-11-21T09:00:00.000Z", "2026-11-22T10:00:01.000Z"),
        ("2026-11-22T12:00:00+02:00", "2026-11-22T10:00:00.500Z", "2026-11-22T10:00:00.500Z"),
    ],
)
def test_genuine_edit_advances_legacy_version_as_utc(
    db_path, authorised_client, versioned_request, monkeypatch, previous, now, expected
):
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("UPDATE support_requests SET updated_at = ?", (previous,))
        db.commit()
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime.fromisoformat(now)
    monkeypatch.setattr(timestamps, "datetime", clock)

    response = authorised_client.patch(
        f"/api/requests/{versioned_request['id']}", json={"priority": "high"}
    )

    assert response.status_code == 200
    assert response.get_json()["updated_at"] == expected
    assert as_utc(expected) > as_utc(previous)
    assert response.get_json()["created_at"] == versioned_request["created_at"]
    repeated = authorised_client.patch(
        f"/api/requests/{versioned_request['id']}", json={"priority": "urgent"}
    )
    assert repeated.status_code == 200
    assert as_utc(repeated.get_json()["updated_at"]) > as_utc(expected)


@pytest.mark.parametrize("operation", ["noop", "invalid", "audit-failure"])
def test_noncommitting_edit_keeps_exact_legacy_version(
    db_path, authorised_client, versioned_request, operation
):
    with closing(sqlite3.connect(db_path)) as db:
        db.execute(
            "UPDATE support_requests SET updated_at = ?",
            ("2026-11-22T12:00:00.123456+02:00",),
        )
        if operation == "audit-failure":
            db.execute(
                "CREATE TRIGGER reject_version_audit BEFORE INSERT ON audit_logs "
                "BEGIN SELECT RAISE(ABORT, 'version audit failure'); END"
            )
        db.commit()
    before = saved_state(db_path)
    url = f"/api/requests/{versioned_request['id']}"
    if operation == "audit-failure":
        with pytest.raises(IntegrityError, match="version audit failure"):
            authorised_client.patch(url, json={"priority": "high"})
    else:
        payload = {"priority": "medium" if operation == "noop" else "invalid"}
        response = authorised_client.patch(url, json=payload)
        assert response.status_code == (200 if operation == "noop" else 400)
    assert saved_state(db_path) == before
