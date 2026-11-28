"""Verify hs_0005 (US10c emergency flags) against the frozen hs_0004 schema.

The populated fixture comes from released migrations, never current ORM
metadata. hs_0005 adds description_revision to support requests and the
emergency_flags table, then raises open flags for current requests whose
description matches the frozen patterns. All records are fictional.
"""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest
from alembic import command
from sqlalchemy import event
from sqlalchemy.engine import Engine

from backend.heatshield_api import create_app
from opening_hours_migration_helpers import (
    create_historical_database,
    migration_config,
    query,
    snapshot,
)
from scripts.stamp_current_schema import adopt


PREVIOUS = "hs_0004"
REVISION = "hs_0005"
NEW_TABLE = "emergency_flags"
# Fictional descriptions written into the populated fixture before the upgrade.
DESCRIPTIONS = {
    3: "My neighbour collapsed in the heat.",  # open -> unresponsive
    11: "Chest pain and he is confused.",  # in progress -> chest_pain, confusion
    23: "She was unconscious this morning.",  # resolved -> no flag
    41: "Please call an ambulance.",  # cancelled and deleted -> no flag
    57: "He won’t wake up.",  # open but deleted -> no flag
    61: "Our flat number is 19990, please visit.",  # open, "999" inside a number -> no flag
}


def migration_module():
    from db_migrations.versions import hs_0005_emergency_flags

    return hs_0005_emergency_flags


@pytest.fixture
def previous_database(tmp_path):
    """A populated database registered at hs_0004, with emergency wording."""
    path = create_historical_database(tmp_path / "fictional_hs0004.sqlite3")
    command.upgrade(migration_config(path), PREVIOUS)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.executemany(
            "INSERT INTO support_requests (id, resident_name, phone_number, town_city, area, "
            "category, status, priority, created_at, updated_at, description, deleted_at) "
            "VALUES (?, 'Fictional Resident', '07700 900123', 'Bolton', 'Fictional District', "
            "'welfare_visit', 'open', 'medium', '2026-11-25T10:11:12.123Z', "
            "'2026-11-26T11:12:13.456Z', NULL, ?)",
            [(57, "2026-11-26T11:12:13.456Z"), (61, None)],
        )
        db.executemany(
            "UPDATE support_requests SET description = ? WHERE id = ?",
            [(text, identifier) for identifier, text in DESCRIPTIONS.items()],
        )
    return path


def upgrade(path):
    command.upgrade(migration_config(path), REVISION)


def flags(path):
    return query(
        path,
        "SELECT request_id, groups, raised_for_revision, raised_at, status, closed_by, "
        "closed_at, closed_for_revision, note FROM emergency_flags ORDER BY id",
    )


def test_the_migration_follows_hs0004_and_refuses_downgrade():
    module = migration_module()
    assert module.revision == REVISION
    assert module.down_revision == PREVIOUS
    with pytest.raises(RuntimeError, match="Refusing"):
        module.downgrade()


def test_upgrade_preserves_every_record_and_adds_revision_one(previous_database):
    before = snapshot(previous_database)
    upgrade(previous_database)
    after = snapshot(previous_database)

    assert query(previous_database, "SELECT version_num FROM alembic_version") == [
        (REVISION,)
    ]
    for table in (
        "cooling_centres",
        "bookings",
        "audit_logs",
        "duplicate_reviews",
        "ai_suggestions",
        "sqlite_sequence",
    ):
        assert after["data"][table] == before["data"][table], table
        assert after["types"][table] == before["types"][table], table
    # Every support request keeps all of its values and storage classes,
    # and gains description_revision = 1 as an integer.
    old_columns = before["columns"]["support_requests"]
    assert after["columns"]["support_requests"] == old_columns + [
        "description_revision"
    ]
    assert [row[:-1] for row in after["data"]["support_requests"]] == before["data"][
        "support_requests"
    ]
    assert [row[:-1] for row in after["types"]["support_requests"]] == before["types"][
        "support_requests"
    ]
    assert {row[-1] for row in after["data"]["support_requests"]} == {1}
    assert {row[-1] for row in after["types"]["support_requests"]} == {"integer"}
    # The deleted high-water mark (999) and user_version survive the rebuild.
    assert after["data"]["sqlite_sequence"] == [("support_requests", 999)]
    assert after["user_version"] == before["user_version"]
    for table in ("bookings", "duplicate_reviews", "ai_suggestions"):
        assert after["foreign_keys"][table] == before["foreign_keys"][table], table
    assert query(previous_database, "PRAGMA foreign_key_check") == []
    assert query(previous_database, "PRAGMA integrity_check") == [("ok",)]


def test_upgrade_raises_open_flags_only_for_current_requests(previous_database):
    start = datetime.now(timezone.utc)
    upgrade(previous_database)
    stored = flags(previous_database)

    assert [(row[0], json.loads(row[1])) for row in stored] == [
        (3, ["unresponsive"]),
        (11, ["confusion", "chest_pain"]),
    ]
    for _request, _groups, revision, raised_at, status, *closing_fields in stored:
        assert revision == 1
        assert status == "open"
        assert closing_fields == [None, None, None, None]
        parsed = datetime.fromisoformat(raised_at.replace("Z", "+00:00"))
        assert raised_at.endswith("Z") and len(raised_at) == len(
            "2026-11-27T10:00:00.000Z"
        )
        assert parsed >= start.replace(microsecond=start.microsecond // 1000 * 1000)
    # The flags store group names only, never the resident's words.
    assert "collapsed" not in json.dumps(stored)


def test_the_backfill_never_writes_audit_or_changes_requests(previous_database):
    before = snapshot(previous_database)
    upgrade(previous_database)
    after = snapshot(previous_database)
    assert after["data"]["audit_logs"] == before["data"]["audit_logs"]
    assert [row[:-1] for row in after["data"]["support_requests"]] == before["data"][
        "support_requests"
    ]


def test_the_frozen_patterns_follow_the_documented_matching_rules():
    matched = migration_module().matched_groups
    assert matched("COLLAPSED") == ["unresponsive"]
    assert matched("he won’t   wake up") == ["unresponsive"]
    assert matched("Call 999 now") == ["explicit_emergency"]
    assert matched("Flat 19990") == []
    assert matched("Since 1999") == []
    assert matched("fit and well") == []
    assert matched(None) == []
    assert matched("") == []


def test_upgraded_schema_matches_fresh_orm_and_fresh_alembic_and_passes_startup(
    previous_database,
    tmp_path,
):
    upgrade(previous_database)
    command.upgrade(migration_config(previous_database), "head")
    fresh_orm = tmp_path / "fictional_fresh_orm.sqlite3"
    app = create_app({"TESTING": True, "DATABASE": str(fresh_orm)})
    app.extensions["heatshield_engine"].dispose()
    fresh_alembic = tmp_path / "fictional_fresh_alembic.sqlite3"
    command.upgrade(migration_config(fresh_alembic), "head")

    def business_schema(path):
        return {
            key: value
            for key, value in snapshot(path)["schema"].items()
            if value[0] != "alembic_version"
        }

    assert business_schema(previous_database) == business_schema(fresh_orm)
    assert business_schema(previous_database) == business_schema(fresh_alembic)
    before = previous_database.read_bytes()
    app = create_app({"TESTING": True, "DATABASE": str(previous_database)})
    app.extensions["heatshield_engine"].dispose()
    assert previous_database.read_bytes() == before


def test_the_migrated_database_works_with_the_api(previous_database):
    upgrade(previous_database)
    command.upgrade(migration_config(previous_database), "head")
    from auth_helpers import staff_headers

    app = create_app(
        {
            "TESTING": True,
            "DATABASE": str(previous_database),
            "API_JWT_SECRET": "fictional-migration-test-secret-not-for-production",
        }
    )
    try:
        client = app.test_client()
        headers = staff_headers(
            app, "fictional-staff", ["requests:read", "requests:write"]
        )
        listed = client.get("/api/requests", headers=headers).get_json()
        assert [row["id"] for row in listed["results"]][:2] == [3, 11]
        flag = listed["results"][0]["emergency"]
        assert flag["status"] == "open" and flag["raised_for_revision"] == 1
        response = client.post(
            f"/api/emergency-flags/{flag['id']}/close",
            headers=headers,
            json={
                "outcome": "dismissed",
                "note": "Fictional check after the migration.",
                "expected_request_updated_at": listed["results"][0]["updated_at"],
            },
        )
        assert response.status_code == 200, response.get_json()
    finally:
        app.extensions["heatshield_engine"].dispose()


def test_the_migrated_rules_reject_invalid_flags(previous_database):
    upgrade(previous_database)
    with closing(sqlite3.connect(previous_database)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO emergency_flags (request_id, groups, raised_for_revision, raised_at) "
                "VALUES (3, '[\"seizure\"]', 1, '2026-11-27T10:00:00.000Z')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "UPDATE support_requests SET description_revision = 0 WHERE id = 3"
            )
        with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
            db.execute("DELETE FROM emergency_flags")


@pytest.mark.parametrize(
    "damage",
    [
        "CREATE TABLE fictional_unknown (id INTEGER)",
        "DROP INDEX idx_bookings_request",
        "UPDATE alembic_version SET version_num = 'hs_0003'",
    ],
)
def test_an_unrecognised_database_is_refused_without_changes(previous_database, damage):
    with closing(sqlite3.connect(previous_database)) as db, db:
        db.execute(damage)
    before = previous_database.read_bytes()
    with pytest.raises(RuntimeError, match="refused|requires"):
        upgrade(previous_database)
    assert previous_database.read_bytes() == before


@pytest.mark.parametrize(
    "stage", ["INSERT INTO MAIN.EMERGENCY_FLAGS", "UPDATE ALEMBIC_VERSION"]
)
def test_a_late_failure_rolls_back_schema_records_flags_and_revision(
    previous_database, stage
):
    before, original_bytes = snapshot(previous_database), previous_database.read_bytes()
    injected = []

    def inject(connection, _cursor, sql, _parameters, _context, _many):
        if " ".join(sql.split()).upper().startswith(stage):
            assert connection.connection.driver_connection.in_transaction
            injected.append(stage)
            raise RuntimeError(f"Injected hs_0005 failure: {stage}")

    event.listen(Engine, "after_cursor_execute", inject)
    try:
        with pytest.raises(RuntimeError, match="Injected hs_0005 failure"):
            upgrade(previous_database)
    finally:
        event.remove(Engine, "after_cursor_execute", inject)
    assert injected == [stage]
    assert snapshot(previous_database) == before
    assert previous_database.read_bytes() == original_bytes


def test_an_unversioned_hs0005_schema_is_registered_at_hs0005(previous_database):
    db_path = previous_database
    upgrade(db_path)
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("DROP TABLE alembic_version")
    adopt(db_path)
    assert query(db_path, "SELECT version_num FROM alembic_version") == [(REVISION,)]


def test_an_unversioned_hs0004_schema_is_still_registered_at_hs0004(previous_database):
    with closing(sqlite3.connect(previous_database)) as db, db:
        db.execute("DROP TABLE alembic_version")
    adopt(previous_database)
    assert query(previous_database, "SELECT version_num FROM alembic_version") == [
        (PREVIOUS,)
    ]
    upgrade(previous_database)
    assert len(flags(previous_database)) == 2
