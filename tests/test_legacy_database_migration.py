"""Verify the one-time upgrade using the frozen SQLite schema from main.

Every database is temporary and contains fictional records only. These tests
check exact historical values, working constraints and all-or-nothing rollback,
including failures after tables have been rebuilt and the revision registered.
"""

import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from auth_helpers import staff_headers
from backend.heatshield_api import create_app
from backend.heatshield_api.db import normalise_schema_sql
from scripts import migrate_legacy_database as migration


ROOT = Path(__file__).resolve().parents[1]
TABLES = (
    "support_requests",
    "cooling_centres",
    "bookings",
    "audit_logs",
    "duplicate_reviews",
)
TIMESTAMP = "2026-08-01T09:10:11.123Z"
UPDATED = "2026-08-02T10:11:12.456Z"


def create_legacy(path, *, populated=True):
    """Execute the original DDL, independently of SQLAlchemy model creation."""
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(
            (ROOT / "db_migrations" / "legacy_schema.sql").read_text(encoding="utf-8")
        )
        if not populated:
            return path
        db.executemany(
            "INSERT INTO support_requests "
            "(id,resident_name,phone_number,town_city,area,category,status,priority,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    identifier,
                    f"Fictional Resident {identifier}",
                    "07700 900123",
                    "Bolton",
                    "Fictional District",
                    category,
                    status,
                    priority,
                    TIMESTAMP,
                    UPDATED,
                )
                for identifier, category, status, priority in (
                    (3, "cooling_space", "open", "high"),
                    (11, "cooling_space", "in_progress", "medium"),
                    (23, "practical_assistance", "resolved", "low"),
                    (41, "welfare_visit", "open", "medium"),
                    (999, "welfare_visit", "resolved", "low"),
                )
            ],
        )
        # A previously deleted ID must never be issued again after rebuilding.
        db.execute("DELETE FROM support_requests WHERE id=999")
        db.executemany(
            "INSERT INTO cooling_centres VALUES (?,?,?,?)",
            [
                (5, "Fictional Open Hall", 4, 1),
                (9, "Fictional Closed Hall", 2, 0),
            ],
        )
        db.executemany(
            "INSERT INTO bookings VALUES (?,?,?,?,?,?,?)",
            [
                (4, 3, 5, "active", 0, TIMESTAMP, UPDATED),
                (15, 3, 5, "cancelled", 0, TIMESTAMP, UPDATED),
                (35, 11, 9, "active", 1, TIMESTAMP, UPDATED),
            ],
        )
        db.executemany(
            "INSERT INTO audit_logs VALUES (?,?,?,?,?,?,?,?)",
            [
                (
                    2,
                    "booking.created",
                    "booking",
                    4,
                    "fictional-staff",
                    TIMESTAMP,
                    None,
                    '{ "status": "active", "centre_id": 5 }',
                ),
                # Audit entity IDs are historical references, not foreign keys.
                (
                    22,
                    "request.updated",
                    "support_request",
                    999,
                    "fictional-staff",
                    UPDATED,
                    '{"priority":"medium"}',
                    '{"priority":"high"}',
                ),
            ],
        )
        db.executemany(
            "INSERT INTO duplicate_reviews VALUES (?,?,?,?,?,?,?,?)",
            [
                (
                    7,
                    3,
                    11,
                    TIMESTAMP,
                    TIMESTAMP,
                    "accepted",
                    "fictional-staff",
                    TIMESTAMP,
                ),
                (
                    19,
                    3,
                    11,
                    UPDATED,
                    UPDATED,
                    "rejected",
                    "fictional-reviewer",
                    UPDATED,
                ),
            ],
        )
        db.commit()
    return path


@pytest.fixture
def legacy_path(tmp_path):
    return create_legacy(tmp_path / "legacy.sqlite3")


def query(path, statement, parameters=()):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(statement, parameters).fetchall()


def snapshot(path):
    """Capture every stored object, old column, value and version marker."""
    with closing(sqlite3.connect(path)) as db:
        names = [
            name
            for (name,) in db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name"
            )
        ]
        return {
            "schema": db.execute(
                "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"
            ).fetchall(),
            "version": db.execute("PRAGMA user_version").fetchone(),
            "data": {
                name: db.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
                for name in names
            },
        }


def business_schema(path):
    return {
        (kind, name): normalise_schema_sql(sql) if sql else None
        for kind, name, sql in query(path, "SELECT type,name,sql FROM sqlite_schema")
        if name != "alembic_version" and not name.startswith("sqlite_autoindex_alembic")
    }


def test_populated_legacy_upgrade_preserves_all_columns_history_and_relationships(
    legacy_path,
):
    with closing(sqlite3.connect(legacy_path)) as db:
        columns = {
            table: [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
            for table in TABLES
        }
        original = {
            table: db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
            for table in TABLES
        }
    assert migration.migrate(legacy_path) is True
    for table in TABLES:
        projection = ",".join(columns[table])
        assert (
            query(legacy_path, f"SELECT {projection} FROM {table} ORDER BY id")
            == original[table]
        )
    assert (
        query(legacy_path, "SELECT description,deleted_at FROM support_requests")
        == [(None, None)] * 4
    )
    assert (
        query(legacy_path, "SELECT area,opening_hours FROM cooling_centres")
        == [(None, None)] * 2
    )
    assert query(legacy_path, "SELECT version_num FROM alembic_version") == [
        ("hs_0001",)
    ]
    assert query(legacy_path, "PRAGMA user_version") == [(2,)]
    assert query(legacy_path, "PRAGMA integrity_check") == [("ok",)]
    assert query(legacy_path, "PRAGMA foreign_key_check") == []
    assert query(legacy_path, "SELECT name,seq FROM sqlite_sequence") == [
        ("support_requests", 999)
    ]


def test_rebuilt_schema_matches_fresh_alembic_schema(legacy_path, tmp_path):
    fresh = tmp_path / "fresh.sqlite3"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_path"] = str(fresh)
    command.upgrade(config, migration.BASELINE_REVISION)
    migration.migrate(legacy_path)
    assert business_schema(legacy_path) == business_schema(fresh)
    # Preserve the historical assertion: hs_0002 only adds AI suggestions.
    config.attributes["database_path"] = str(legacy_path)
    before = snapshot(legacy_path)
    command.upgrade(config, "hs_0002")
    after = snapshot(legacy_path)
    assert {
        name: rows for name, rows in after["data"].items() if name != "alembic_version"
    } == {
        name: rows for name, rows in before["data"].items() if name != "alembic_version"
    } | {"ai_suggestions": []}
    assert [row for row in after["schema"] if row[2] != "ai_suggestions"] == before[
        "schema"
    ]
    # The integrity revision changes only two table definitions, retaining data.
    before_integrity = after
    command.upgrade(config, "hs_0003")
    after_integrity = snapshot(legacy_path)
    assert {
        name: rows
        for name, rows in after_integrity["data"].items()
        if name != "alembic_version"
    } == {
        name: rows
        for name, rows in before_integrity["data"].items()
        if name != "alembic_version"
    }
    changed = {("table", "cooling_centres"), ("table", "support_requests")}
    assert [row for row in after_integrity["schema"] if row[:2] not in changed] == [
        row for row in before_integrity["schema"] if row[:2] not in changed
    ]
    config.attributes["database_path"] = str(fresh)
    command.upgrade(config, "hs_0003")
    assert business_schema(legacy_path) == business_schema(fresh)


def test_repeated_migration_is_a_validated_byte_for_byte_no_op(
    legacy_path, monkeypatch
):
    migration.migrate(legacy_path)
    before = legacy_path.read_bytes()
    state = snapshot(legacy_path)

    def forbidden(_connection):
        pytest.fail("A repeated migration must not rebuild tables or register again.")

    monkeypatch.setattr(migration, "_rebuild", forbidden)
    monkeypatch.setattr(migration, "_register_revision", forbidden)
    assert migration.migrate(legacy_path) is False
    assert legacy_path.read_bytes() == before
    assert snapshot(legacy_path) == state


@pytest.mark.parametrize("high_water", [None, 0, 5000])
def test_empty_request_table_retains_exact_sequence_state(tmp_path, high_water):
    path = create_legacy(tmp_path / "empty.sqlite3", populated=False)
    with closing(sqlite3.connect(path)) as db:
        if high_water is not None:
            db.execute(
                "INSERT INTO sqlite_sequence (name,seq) VALUES (?,?)",
                ("support_requests", high_water),
            )
            db.commit()
    before = query(path, "SELECT name,seq FROM sqlite_sequence")
    migration.migrate(path)
    assert query(path, "SELECT name,seq FROM sqlite_sequence") == before
    with closing(sqlite3.connect(path)) as db:
        inserted = db.execute(
            "INSERT INTO support_requests "
            "(resident_name,phone_number,town_city,area,category,created_at,updated_at) "
            "VALUES ('Fictional Resident','07700 900123','Bolton','Test','welfare_visit',?,?)",
            (TIMESTAMP, UPDATED),
        ).lastrowid
        assert inserted == (high_water or 0) + 1


@pytest.mark.parametrize(
    "statement,parameters",
    [
        ("UPDATE audit_logs SET entity_id=123 WHERE id=2", ()),
        ("DELETE FROM audit_logs WHERE id=2", ()),
        ("UPDATE duplicate_reviews SET decision='rejected' WHERE id=7", ()),
        ("DELETE FROM duplicate_reviews WHERE id=7", ()),
        (
            "INSERT INTO bookings (request_id,centre_id,created_at,updated_at) VALUES (3,5,'x','x')",
            (),
        ),
        (
            "INSERT INTO bookings (request_id,centre_id,created_at,updated_at) VALUES (9999,5,'x','x')",
            (),
        ),
        (
            "INSERT INTO bookings (request_id,centre_id,created_at,updated_at) VALUES (23,9999,'x','x')",
            (),
        ),
        ("DELETE FROM support_requests WHERE id=3", ()),
        ("UPDATE support_requests SET category='unknown' WHERE id=3", ()),
        ("UPDATE cooling_centres SET capacity=-1 WHERE id=5", ()),
        ("UPDATE cooling_centres SET is_open=2 WHERE id=5", ()),
        ("UPDATE bookings SET status='unknown' WHERE id=4", ()),
        ("UPDATE bookings SET needs_reassignment=2 WHERE id=4", ()),
        ("UPDATE support_requests SET description=? WHERE id=3", ("x" * 2001,)),
        (
            "UPDATE support_requests SET description=? WHERE id=3",
            ("fictional\x00text",),
        ),
        ("UPDATE cooling_centres SET area=? WHERE id=5", ("x" * 101,)),
        ("UPDATE cooling_centres SET opening_hours='25:00-26:00' WHERE id=5", ()),
        (
            "INSERT INTO duplicate_reviews (request_id_low,request_id_high,version_low,version_high,"
            "decision,staff_user_id,created_at) VALUES (3,11,?,?,'accepted','fictional-staff','x')",
            (TIMESTAMP, TIMESTAMP),
        ),
    ],
)
def test_migrated_constraints_and_immutable_triggers_reject_invalid_writes(
    legacy_path,
    statement,
    parameters,
):
    migration.migrate(legacy_path)
    before = snapshot(legacy_path)
    with closing(sqlite3.connect(legacy_path)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(statement, parameters)
        db.rollback()
    assert snapshot(legacy_path) == before


@pytest.mark.parametrize(
    "damage",
    [
        "PRAGMA user_version=0",
        "PRAGMA user_version=1",
        "PRAGMA user_version=3",
        "DROP TABLE duplicate_reviews",
        "DROP INDEX idx_bookings_one_active_per_request",
        "DROP TRIGGER audit_logs_no_update",
        "DROP TRIGGER duplicate_reviews_no_delete",
        "ALTER TABLE support_requests ADD COLUMN unexpected TEXT",
        "CREATE TABLE auth_user (id INTEGER PRIMARY KEY, username TEXT)",
        "CREATE INDEX unexpected_index ON cooling_centres(name)",
        "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)",
        "UPDATE bookings SET request_id=9999 WHERE id=4",
        "UPDATE sqlite_sequence SET seq='damaged'",
        "UPDATE sqlite_sequence SET seq=-1",
        "UPDATE sqlite_sequence SET seq=1",
        "INSERT INTO sqlite_sequence VALUES ('support_requests', 1000)",
        "INSERT INTO sqlite_sequence VALUES ('unknown', 1000)",
    ],
)
def test_incompatible_legacy_database_is_rejected_without_writes(legacy_path, damage):
    with closing(sqlite3.connect(legacy_path)) as db:
        db.execute(damage)
        db.commit()
    before, state = legacy_path.read_bytes(), snapshot(legacy_path)
    with pytest.raises(RuntimeError):
        migration.migrate(legacy_path)
    assert legacy_path.read_bytes() == before
    assert snapshot(legacy_path) == state


def test_changed_trigger_body_is_rejected_without_repair(legacy_path):
    with closing(sqlite3.connect(legacy_path)) as db:
        db.execute("DROP TRIGGER audit_logs_no_update")
        db.execute(
            "CREATE TRIGGER audit_logs_no_update BEFORE UPDATE ON audit_logs BEGIN SELECT 1; END"
        )
    before = legacy_path.read_bytes()
    with pytest.raises(RuntimeError):
        migration.migrate(legacy_path)
    assert legacy_path.read_bytes() == before


def test_existing_check_violation_is_rejected_without_repair(legacy_path):
    with closing(sqlite3.connect(legacy_path)) as db:
        db.execute("PRAGMA ignore_check_constraints=ON")
        db.execute("UPDATE cooling_centres SET capacity=-1 WHERE id=5")
        db.commit()
    before = legacy_path.read_bytes()
    with pytest.raises(RuntimeError):
        migration.migrate(legacy_path)
    assert legacy_path.read_bytes() == before


@pytest.mark.parametrize(
    "damage",
    [
        "DROP TRIGGER audit_logs_no_delete",
        "UPDATE alembic_version SET version_num='unknown_revision'",
        "UPDATE bookings SET centre_id=9999 WHERE id=4",
    ],
)
def test_repeated_execution_validates_schema_revision_and_integrity(
    legacy_path, damage
):
    migration.migrate(legacy_path)
    with closing(sqlite3.connect(legacy_path)) as db:
        db.execute(damage)
        db.commit()
    before = legacy_path.read_bytes()
    with pytest.raises(RuntimeError):
        migration.migrate(legacy_path)
    assert legacy_path.read_bytes() == before


@pytest.mark.parametrize("fault_stage", ["_rebuild", "_register_revision"])
def test_late_failure_rolls_back_schema_records_sequences_and_revision(
    legacy_path,
    monkeypatch,
    fault_stage,
):
    before, state = legacy_path.read_bytes(), snapshot(legacy_path)
    original = getattr(migration, fault_stage)

    def fail_after_operation(connection):
        original(connection)
        raise RuntimeError("Injected migration failure")

    monkeypatch.setattr(migration, fault_stage, fail_after_operation)
    with pytest.raises(RuntimeError, match="Injected migration failure"):
        migration.migrate(legacy_path)
    assert legacy_path.read_bytes() == before
    assert snapshot(legacy_path) == state
    assert (
        query(
            legacy_path, "SELECT name FROM sqlite_schema WHERE name='alembic_version'"
        )
        == []
    )
    monkeypatch.setattr(migration, fault_stage, original)
    assert migration.migrate(legacy_path) is True


def test_validation_failure_after_rebuild_rolls_back_everything(
    legacy_path, monkeypatch
):
    before, state = legacy_path.read_bytes(), snapshot(legacy_path)
    original = migration._validate_integrity
    calls = []

    def fail_final_validation(connection):
        calls.append(True)
        if len(calls) > 1:
            raise RuntimeError("Injected final integrity failure")
        return original(connection)

    monkeypatch.setattr(migration, "_validate_integrity", fail_final_validation)
    with pytest.raises(RuntimeError, match="Injected final integrity failure"):
        migration.migrate(legacy_path)
    assert len(calls) == 2
    assert legacy_path.read_bytes() == before
    assert snapshot(legacy_path) == state


def test_copy_verification_detects_changed_values_and_rolls_back(
    legacy_path, monkeypatch
):
    before, state = legacy_path.read_bytes(), snapshot(legacy_path)
    original = migration._assert_preserved

    def alter_restored_value(connection, table, columns):
        if table == "support_requests" and "description" in [
            row[1]
            for row in connection.execute("PRAGMA main.table_info(support_requests)")
        ]:
            connection.execute(
                "UPDATE main.support_requests SET phone_number='07700 900999' WHERE id=3"
            )
        return original(connection, table, columns)

    monkeypatch.setattr(migration, "_assert_preserved", alter_restored_value)
    with pytest.raises(RuntimeError, match="preservation"):
        migration.migrate(legacy_path)
    assert legacy_path.read_bytes() == before
    assert snapshot(legacy_path) == state


def test_missing_file_is_not_created(tmp_path):
    path = tmp_path / "missing.sqlite3"
    with pytest.raises(RuntimeError):
        migration.migrate(path)
    assert not path.exists()


def test_non_database_file_is_not_changed(tmp_path):
    path = tmp_path / "corrupt.sqlite3"
    original = b"This is not a SQLite database. Fictional contents only."
    path.write_bytes(original)
    with pytest.raises((RuntimeError, sqlite3.DatabaseError)):
        migration.migrate(path)
    assert path.read_bytes() == original


def test_uri_reserved_characters_in_database_path(tmp_path):
    path = create_legacy(tmp_path / "fictional #1.sqlite3")
    assert migration.migrate(path) is True
    assert query(path, "SELECT COUNT(*) FROM support_requests") == [(4,)]


def test_wal_database_migrates_with_committed_records_visible_to_reader(legacy_path):
    with closing(sqlite3.connect(legacy_path)) as reader:
        assert reader.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        reader.execute("BEGIN")
        assert reader.execute("SELECT COUNT(*) FROM support_requests").fetchone() == (
            4,
        )
        assert migration.migrate(legacy_path) is True
        # An existing reader sees its consistent old snapshot until it ends.
        assert "description" not in [
            row[1] for row in reader.execute("PRAGMA table_info(support_requests)")
        ]
        reader.rollback()
        assert reader.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "hs_0001",
        )
        assert reader.execute("SELECT COUNT(*) FROM support_requests").fetchone() == (
            4,
        )


def test_competing_migrations_serialize_and_only_one_changes_data(legacy_path):
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(migration.migrate, [legacy_path, legacy_path]))
    assert sorted(results) == [False, True]
    assert query(legacy_path, "SELECT COUNT(*) FROM audit_logs") == [(2,)]
    assert query(legacy_path, "SELECT COUNT(*) FROM duplicate_reviews") == [(2,)]
    assert query(legacy_path, "PRAGMA foreign_key_check") == []


def test_application_uses_migrated_records_and_new_fields(legacy_path):
    migration.migrate(legacy_path)
    # Documented path: the migrated baseline is upgraded before Flask starts,
    # because startup requires the AI table and the complete current schema.
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_path"] = str(legacy_path)
    command.upgrade(config, "hs_0003")
    assert query(legacy_path, "SELECT version_num FROM alembic_version") == [
        ("hs_0003",)
    ]
    command.upgrade(config, "hs_0004")
    assert query(legacy_path, "SELECT version_num FROM alembic_version") == [
        ("hs_0004",)
    ]
    # Preserve historical revision checks before current application startup.
    command.upgrade(config, "head")
    app = create_app(
        {
            "TESTING": True,
            "DATABASE": str(legacy_path),
            "API_JWT_SECRET": "fictional-migration-test-secret-not-for-production",
        }
    )
    try:
        client = app.test_client()
        headers = staff_headers(
            app,
            "fictional-staff",
            [
                "requests:read",
                "requests:write",
                "bookings:read",
                "bookings:write",
            ],
        )
        assert client.get("/api/requests/3").status_code == 401
        response = client.get("/api/requests/3", headers=headers)
        assert response.status_code == 200
        assert response.get_json()["created_at"] == TIMESTAMP
        assert response.get_json()["description"] is None
        created = client.post(
            "/api/requests",
            headers=headers,
            json={
                "resident_name": "Fictional New Resident",
                "phone_number": "07700 900123",
                "town_city": "Bolton",
                "area": "Fictional District",
                "category": "welfare_visit",
                "description": "Fictional migration check",
            },
        )
        assert created.status_code == 201
        assert created.get_json()["id"] == 1000
        assert created.get_json()["description"] == "Fictional migration check"
        assert client.delete("/api/requests/41", headers=headers).status_code == 204
        assert client.get("/api/requests/41", headers=headers).status_code == 404
        assert query(
            legacy_path,
            "SELECT deleted_at IS NOT NULL FROM support_requests WHERE id=41",
        ) == [(1,)]
        assert query(legacy_path, "SELECT COUNT(*) FROM duplicate_reviews") == [(2,)]
        assert client.get("/api/reports/summary", headers=headers).status_code == 200
        # The new US08b table works on the upgraded database.
        # Migrated requests have no description, so the AI is not asked about them.
        assert (
            client.post(
                "/api/ai/suggestions", headers=headers, json={"request_id": 3}
            ).status_code
            == 409
        )
        suggestion = client.post(
            "/api/ai/suggestions", headers=headers, json={"request_id": 1000}
        )
        assert suggestion.status_code == 201, suggestion.get_json()
        assert query(legacy_path, "SELECT request_id,status FROM ai_suggestions") == [
            (1000, "pending")
        ]
        assert query(legacy_path, "PRAGMA foreign_key_check") == []
    finally:
        app.extensions["heatshield_engine"].dispose()


def test_cli_migrates_explicit_database_and_is_repeatable(legacy_path):
    for _attempt in range(2):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.migrate_legacy_database",
                "--database",
                str(legacy_path),
            ],
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
    assert query(legacy_path, "SELECT version_num FROM alembic_version") == [
        ("hs_0001",)
    ]
