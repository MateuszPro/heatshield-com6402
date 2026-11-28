"""Verify combined hs_0004 against the frozen hs_0003 historical schema.

Only the hours representation, three approved indexes and revision may change.
Current ORM equivalence is checked after the complete combined migration.
"""

import re
import sqlite3
from contextlib import closing, contextmanager

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import event
from sqlalchemy.engine import Engine

from backend.heatshield_api import create_app
from backend.heatshield_api.db import normalise_schema_sql
from booking_index_helpers import INDEX_DEFINITIONS
from opening_hours_migration_helpers import (
    CREATED,
    HISTORICAL_REVISION,
    HOURS_CASES,
    OPENING_HOURS_REVISION,
    TABLES,
    UPDATED,
    create_historical_database,
    migration_config,
    query,
    snapshot,
)
from scripts.stamp_current_schema import adopt


NUL_HOURS = "09:00-18:00\x00hidden"


@pytest.fixture
def historical_database(tmp_path):
    return create_historical_database(tmp_path / "fictional_historical_hours.sqlite3")


@pytest.fixture
def migration_target(tmp_path):
    scripts = ScriptDirectory.from_config(migration_config(tmp_path / "unused.sqlite3"))
    selected = scripts.get_revision(OPENING_HOURS_REVISION)
    assert selected is not None
    assert selected.revision == OPENING_HOURS_REVISION, (
        "Select an exact revision, not head or an alias"
    )
    assert selected.revision != HISTORICAL_REVISION
    assert isinstance(selected.down_revision, str), (
        "Review the agreed linear migration order"
    )
    assert HISTORICAL_REVISION in {
        revision.revision
        for revision in scripts.iterate_revisions(selected.revision, "base")
    }
    return selected


def prepare_predecessor(path, target):
    """Allow agreed intervening revisions without attributing their DDL to hours."""
    command.upgrade(migration_config(path), target.down_revision)
    assert query(path, "SELECT version_num FROM alembic_version") == [
        (target.down_revision,)
    ]
    assert "opening_hours" in snapshot(path)["columns"]["cooling_centres"]


@pytest.fixture
def migration_database(tmp_path, migration_target):
    path = create_historical_database(tmp_path / "fictional_migration_hours.sqlite3")
    prepare_predecessor(path, migration_target)
    return path


def rows_by_id(state, table, section="data"):
    columns = state["columns"][table]
    return {
        original[columns.index("id")]: dict(zip(columns, values))
        for original, values in zip(state["data"][table], state[section][table])
    }


def assert_hours_preserved(before, after, revision):
    """Permit only the intended representation and Alembic marker changes."""
    assert set(after["data"]) == set(before["data"])
    for table in before["data"]:
        if table != "cooling_centres":
            assert after["columns"][table] == before["columns"][table], table
            assert (
                after["column_metadata"][table] == before["column_metadata"][table]
            ), table
            assert after["types"][table] == before["types"][table], table
            if table != "alembic_version":
                assert after["data"][table] == before["data"][table], table
    assert after["data"]["alembic_version"] == [(revision,)]
    assert after["foreign_keys"] == before["foreign_keys"]
    assert after["user_version"] == before["user_version"]
    assert {
        key: value
        for key, value in after["schema"].items()
        if key != ("table", "cooling_centres")
    } == {
        key: value
        for key, value in before["schema"].items()
        if key != ("table", "cooling_centres")
    } | {
        ("index", name): ("bookings", normalise_schema_sql(sql))
        for name, sql in INDEX_DEFINITIONS.items()
    }

    old_centres = rows_by_id(before, "cooling_centres")
    new_centres = rows_by_id(after, "cooling_centres")
    old_types = rows_by_id(before, "cooling_centres", "types")
    new_types = rows_by_id(after, "cooling_centres", "types")
    assert set(old_centres) == set(new_centres) == set(HOURS_CASES)
    for centre_id, (historical, opens, closes) in HOURS_CASES.items():
        assert old_centres[centre_id]["opening_hours"] == historical
        unchanged = {
            key: value
            for key, value in old_centres[centre_id].items()
            if key != "opening_hours"
        }
        assert new_centres[centre_id] == {
            **unchanged,
            "opens_at_minutes": opens,
            "closes_at_minutes": closes,
        }
        unchanged_types = {
            key: value
            for key, value in old_types[centre_id].items()
            if key != "opening_hours"
        }
        assert new_types[centre_id] == {
            **unchanged_types,
            "opens_at_minutes": "null" if opens is None else "integer",
            "closes_at_minutes": "null" if closes is None else "integer",
        }


def assert_integrity(path):
    assert query(path, "PRAGMA integrity_check") == [("ok",)]
    assert query(path, "PRAGMA foreign_key_check") == []


def normal_sql(sql):
    return " ".join(sql.translate(str.maketrans("", "", '"`[]')).split()).upper()


@contextmanager
def foreign_keys_remain_enabled():
    checks = []

    def observe(connection, _cursor, _sql, _parameters, _context, _many):
        enabled = connection.connection.driver_connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0]
        checks.append(enabled)
        assert enabled == 1, "Migration must retain foreign-key enforcement throughout"

    for name in ("before_cursor_execute", "after_cursor_execute"):
        event.listen(Engine, name, observe)
    try:
        yield checks
    finally:
        for name in ("before_cursor_execute", "after_cursor_execute"):
            event.remove(Engine, name, observe)


def assert_rejected_without_writes(path, target, diagnostic):
    before, original_bytes = snapshot(path), path.read_bytes()
    mutations = []

    def observe(_connection, _cursor, sql, _parameters, _context, _many):
        if normal_sql(sql).startswith(
            (
                "CREATE ",
                "DROP ",
                "ALTER ",
                "INSERT ",
                "UPDATE ",
                "DELETE ",
                "REPLACE ",
                "VACUUM",
                "REINDEX ",
            )
        ):
            mutations.append(sql)

    event.listen(Engine, "before_cursor_execute", observe)
    try:
        with pytest.raises(RuntimeError, match=diagnostic):
            command.upgrade(migration_config(path), target.revision)
    finally:
        event.remove(Engine, "before_cursor_execute", observe)
    assert mutations == [], (
        "Reject incompatible inputs before even temporary schema/data writes"
    )
    assert snapshot(path) == before
    assert path.read_bytes() == original_bytes


def store_historical_nul(path):
    """Reproduce the real historical loophole without disabling any constraint."""
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        assert connection.execute("PRAGMA ignore_check_constraints").fetchone() == (0,)
        connection.execute(
            "UPDATE cooling_centres SET opening_hours = ? WHERE id = 5", (NUL_HOURS,)
        )
    stored = query(
        path,
        "SELECT opening_hours, length(opening_hours), "
        "CAST(opening_hours AS BLOB), typeof(opening_hours) "
        "FROM cooling_centres WHERE id = 5",
    )
    assert stored == [(NUL_HOURS, 11, NUL_HOURS.encode("utf-8"), "text")]
    assert len(stored[0][2]) == 18  # SQLite's text length conceals the NUL and suffix.
    assert_integrity(path)


def test_historical_fixture_contains_all_entities_hours_and_booking_states(
    historical_database,
):
    state = snapshot(historical_database)
    assert all(state["data"][table] for table in TABLES)
    assert state["data"]["alembic_version"] == [(HISTORICAL_REVISION,)]
    assert state["data"]["sqlite_sequence"] == [("support_requests", 999)]
    assert state["user_version"] == (27,)
    assert query(
        historical_database,
        "SELECT status,needs_reassignment FROM bookings ORDER BY id",
    ) == [
        ("active", 0),
        ("cancelled", 0),
        ("active", 1),
    ]
    assert query(
        historical_database, "SELECT id,opening_hours FROM cooling_centres ORDER BY id"
    ) == [
        (identifier, hours)
        for identifier, (hours, _opens, _closes) in HOURS_CASES.items()
    ]
    assert query(
        historical_database, "SELECT typeof(before_json) FROM audit_logs WHERE id=22"
    ) == [("blob",)]
    assert_integrity(historical_database)


def test_historical_constraint_accepts_complete_embedded_nul_value(historical_database):
    """A passing reproduction is not proof that a future migration rejects it."""
    store_historical_nul(historical_database)


@pytest.mark.parametrize(
    "centre_id",
    HOURS_CASES,
    ids=[
        "ordinary",
        "overnight",
        "equal",
        "null",
        "equal-midnight",
        "boundary-range",
        "overnight-midnight",
        "leading-zeroes",
    ],
)
def test_migration_converts_and_exactly_reconstructs_historical_hours(
    migration_target,
    migration_database,
    centre_id,
):
    original, expected_opens, expected_closes = HOURS_CASES[centre_id]
    assert query(
        migration_database,
        "SELECT opening_hours FROM cooling_centres WHERE id=?",
        (centre_id,),
    ) == [
        (original,),
    ]
    command.upgrade(migration_config(migration_database), migration_target.revision)

    opens, closes, opens_type, closes_type = query(
        migration_database,
        "SELECT opens_at_minutes,closes_at_minutes,"
        "typeof(opens_at_minutes),typeof(closes_at_minutes) FROM cooling_centres WHERE id=?",
        (centre_id,),
    )[0]
    assert (opens, closes) == (expected_opens, expected_closes)
    assert (opens_type, closes_type) == (
        ("null", "null") if original is None else ("integer", "integer")
    )
    # Independent reconstruction cannot inherit permissive application parsing.
    reconstructed = (
        None
        if opens is None
        else (
            f"{opens // 60:02d}:{opens % 60:02d}-{closes // 60:02d}:{closes % 60:02d}"
        )
    )
    assert reconstructed == original
    assert (
        "opening_hours"
        not in snapshot(migration_database)["columns"]["cooling_centres"]
    )
    assert_integrity(migration_database)


def test_populated_migration_preserves_unrelated_records_types_objects_and_sequences(
    migration_target,
    migration_database,
):
    before = snapshot(migration_database)
    with foreign_keys_remain_enabled() as checks:
        command.upgrade(migration_config(migration_database), migration_target.revision)
    assert checks
    assert_hours_preserved(
        before, snapshot(migration_database), migration_target.revision
    )
    assert_integrity(migration_database)
    with closing(sqlite3.connect(migration_database)) as connection, connection:
        next_id = connection.execute(
            "INSERT INTO support_requests "
            "(resident_name,phone_number,town_city,area,category,created_at,updated_at) "
            "VALUES ('Fictional Later Resident','07700 900123','Bolton','Fictional Ward',"
            "'welfare_visit',?,?)",
            (CREATED, UPDATED),
        ).lastrowid
        assert next_id == 1000, "The deleted high-water ID must not be reused"


@pytest.mark.parametrize(
    "invalid",
    [
        pytest.param("", id="empty-text"),
        pytest.param(" 09:00-18:00", id="leading-whitespace"),
        pytest.param("09:00-18:00 ", id="trailing-whitespace"),
        pytest.param("9:00-18:00", id="non-canonical-time"),
        pytest.param("24:00-18:00", id="out-of-range-hour"),
        pytest.param("09:60-18:00", id="out-of-range-minute"),
        pytest.param("later", id="non-time-text"),
        pytest.param(540.5, id="fractional-input-stored-as-text"),
        pytest.param(b"09:00-18:00", id="blob"),
    ],
)
def test_migration_rejects_incompatible_historical_hours_before_any_writes(
    migration_target,
    migration_database,
    invalid,
):
    # Only this isolated corruption fixture bypasses the old CHECK. The separate
    # NUL test needs no bypass. Re-enable checks before invoking the real migration.
    with closing(sqlite3.connect(migration_database)) as connection, connection:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "UPDATE cooling_centres SET opening_hours=? WHERE id=5", (invalid,)
        )
        connection.execute("PRAGMA ignore_check_constraints = OFF")
    assert query(migration_database, "PRAGMA ignore_check_constraints") == [(0,)]
    assert_rejected_without_writes(
        migration_database, migration_target, "opening_hours"
    )


def test_migration_rejects_embedded_nul_and_suffix_without_truncation_or_writes(
    migration_target,
    migration_database,
):
    store_historical_nul(migration_database)
    assert_rejected_without_writes(
        migration_database, migration_target, "opening_hours"
    )
    assert query(
        migration_database, "SELECT opening_hours FROM cooling_centres WHERE id=5"
    ) == [(NUL_HOURS,)]


@pytest.mark.parametrize(
    "invalid_bytes",
    [
        b"09:00-18:00\x00\xff",
        b"09:00-18:00\x00\xc3(",
        b"09:00-18:\xff0",
    ],
    ids=["nul-invalid-byte", "nul-invalid-sequence", "invalid-minute-bytes"],
)
def test_malformed_utf8_is_rejected_losslessly_before_any_writes(
    migration_target,
    migration_database,
    invalid_bytes,
):
    # NUL-prefixed suffixes pass the genuine historical check. Only the third
    # corruption fixture needs that old check bypassed, never the migration.
    with closing(sqlite3.connect(migration_database)) as connection, connection:
        if b"\x00" not in invalid_bytes:
            connection.execute("PRAGMA ignore_check_constraints=ON")
        connection.execute(
            "UPDATE cooling_centres SET opening_hours=CAST(? AS TEXT) WHERE id=5",
            (invalid_bytes,),
        )
        connection.execute("PRAGMA ignore_check_constraints=OFF")
    assert query(
        migration_database,
        "SELECT typeof(opening_hours),CAST(opening_hours AS BLOB) "
        "FROM cooling_centres WHERE id=5",
    ) == [("text", invalid_bytes)]
    assert_rejected_without_writes(
        migration_database, migration_target, "opening_hours"
    )
    assert query(
        migration_database,
        "SELECT CAST(opening_hours AS BLOB) FROM cooling_centres WHERE id=5",
    ) == [(invalid_bytes,)]


@pytest.mark.parametrize("mode", ["OFF", "MEMORY"])
def test_unsafe_journal_is_rejected_before_migration_writes(
    migration_target, migration_database, mode
):
    before, original_bytes = (
        snapshot(migration_database),
        migration_database.read_bytes(),
    )
    observed, mutations = [], []

    def configure(dbapi_connection, _record):
        observed.append(
            dbapi_connection.execute(f"PRAGMA journal_mode={mode}").fetchone()[0]
        )

    def inspect(_connection, _cursor, sql, _parameters, _context, _many):
        if normal_sql(sql).startswith(
            ("CREATE ", "DROP ", "ALTER ", "INSERT ", "UPDATE ", "DELETE ")
        ):
            mutations.append(sql)

    event.listen(Engine, "connect", configure)
    event.listen(Engine, "before_cursor_execute", inspect)
    try:
        with pytest.raises(RuntimeError, match="durable SQLite journal"):
            command.upgrade(
                migration_config(migration_database), migration_target.revision
            )
    finally:
        event.remove(Engine, "connect", configure)
        event.remove(Engine, "before_cursor_execute", inspect)
    assert observed == [mode.lower()]
    assert mutations == []
    assert snapshot(migration_database) == before
    assert migration_database.read_bytes() == original_bytes


def test_wal_migration_preserves_data_with_foreign_keys_enabled(
    migration_target, migration_database
):
    with closing(sqlite3.connect(migration_database)) as connection:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    before = snapshot(migration_database)
    with foreign_keys_remain_enabled() as checks:
        command.upgrade(migration_config(migration_database), migration_target.revision)
    assert checks
    assert_hours_preserved(
        before, snapshot(migration_database), migration_target.revision
    )
    assert_integrity(migration_database)


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            "CREATE TABLE fictional_extra (id INTEGER PRIMARY KEY)", id="unknown-table"
        ),
        pytest.param(
            "CREATE INDEX fictional_centres_name ON cooling_centres(name)",
            id="unknown-index",
        ),
        pytest.param(
            "CREATE TRIGGER fictional_hours_trigger AFTER UPDATE OF name ON cooling_centres "
            "BEGIN SELECT 1; END",
            id="unknown-trigger",
        ),
        pytest.param(
            "CREATE VIEW fictional_centres_view AS SELECT id FROM cooling_centres",
            id="unknown-view",
        ),
        pytest.param(
            "DROP INDEX idx_bookings_one_active_per_request", id="missing-booking-index"
        ),
        pytest.param("DROP TRIGGER audit_logs_no_delete", id="missing-history-trigger"),
    ],
)
def test_migration_rejects_unknown_or_incomplete_schema_before_any_writes(
    migration_target,
    migration_database,
    change,
):
    with closing(sqlite3.connect(migration_database)) as connection, connection:
        connection.execute(change)
    assert_rejected_without_writes(
        migration_database, migration_target, "schema|incompatible|incomplete"
    )


@pytest.mark.parametrize(
    "stage", ["after_child_drop", "after_booking_restore", "after_revision_update"]
)
def test_injected_migration_failure_restores_schema_records_types_and_revision(
    migration_target,
    migration_database,
    stage,
):
    assert query(migration_database, "PRAGMA journal_mode") == [("delete",)]
    before, original_bytes = (
        snapshot(migration_database),
        migration_database.read_bytes(),
    )
    injected = []

    def inject(connection, _cursor, sql, _parameters, _context, _many):
        normal = normal_sql(sql)
        matches = {
            "after_child_drop": bool(
                re.match(r"DROP TABLE (?:MAIN\.)?BOOKINGS(?:\s*;)?$", normal)
            ),
            "after_booking_restore": bool(
                re.match(r"INSERT INTO (?:MAIN\.)?BOOKINGS(?:\s|\()", normal)
            ),
            "after_revision_update": bool(
                re.match(r"UPDATE (?:MAIN\.)?ALEMBIC_VERSION\s", normal)
            ),
        }
        if matches[stage]:
            assert connection.connection.driver_connection.in_transaction
            injected.append(stage)
            raise RuntimeError(f"Injected opening-hours failure: {stage}")

    event.listen(Engine, "after_cursor_execute", inject)
    try:
        with pytest.raises(
            RuntimeError, match=f"Injected opening-hours failure: {stage}"
        ):
            command.upgrade(
                migration_config(migration_database), migration_target.revision
            )
    finally:
        event.remove(Engine, "after_cursor_execute", inject)
    assert injected == [stage], (
        "The intended SQL boundary must actually have been reached"
    )
    assert snapshot(migration_database) == before
    assert migration_database.read_bytes() == original_bytes
    assert_integrity(migration_database)


@pytest.mark.parametrize(
    "sequence", [None, 0, 999, 2**60], ids=["absent", "zero", "deleted-id", "large"]
)
def test_migration_preserves_empty_request_autoincrement_metadata(
    tmp_path, migration_target, sequence
):
    path = tmp_path / "fictional_empty_sequence.sqlite3"
    command.upgrade(migration_config(path), migration_target.down_revision)
    if sequence is not None:
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "INSERT INTO sqlite_sequence (name,seq) VALUES ('support_requests',?)",
                (sequence,),
            )
    before = query(
        path, "SELECT name,seq,typeof(seq) FROM sqlite_sequence ORDER BY name"
    )
    command.upgrade(migration_config(path), migration_target.revision)
    assert (
        query(path, "SELECT name,seq,typeof(seq) FROM sqlite_sequence ORDER BY name")
        == before
    )
    assert query(path, "SELECT * FROM support_requests") == []
    assert_integrity(path)


def register_historical_database(path):
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("DROP TABLE alembic_version")
    before = snapshot(path)
    adopt(path)
    after = snapshot(path)
    for section in (
        "schema",
        "raw_schema",
        "columns",
        "column_metadata",
        "data",
        "types",
        "foreign_keys",
    ):

        def without_registration(values):
            if section in ("schema", "raw_schema"):
                return {
                    key: value
                    for key, value in values.items()
                    if value[0] != "alembic_version"
                }
            return {
                key: value for key, value in values.items() if key != "alembic_version"
            }

        assert without_registration(after[section]) == without_registration(
            before[section]
        ), section
    assert after["user_version"] == before["user_version"]
    assert after["data"]["alembic_version"] == [(HISTORICAL_REVISION,)]


def test_populated_hs0003_registration_preserves_all_business_state(
    historical_database,
):
    register_historical_database(historical_database)
    assert_integrity(historical_database)


def test_registered_hs0003_database_upgrades_through_the_agreed_chain(
    tmp_path, migration_target
):
    path = create_historical_database(tmp_path / "fictional_registered_hours.sqlite3")
    register_historical_database(path)
    prepare_predecessor(path, migration_target)
    before = snapshot(path)
    command.upgrade(migration_config(path), migration_target.revision)
    assert_hours_preserved(before, snapshot(path), migration_target.revision)
    assert_integrity(path)


def test_migrated_schema_matches_fresh_orm_and_fresh_alembic_databases(
    tmp_path,
    migration_target,
    migration_database,
):
    command.upgrade(migration_config(migration_database), migration_target.revision)
    orm_path = tmp_path / "fictional_fresh_orm.sqlite3"
    app = create_app({"TESTING": True, "DATABASE": str(orm_path)})
    app.extensions["heatshield_engine"].dispose()
    alembic_path = tmp_path / "fictional_fresh_alembic.sqlite3"
    command.upgrade(migration_config(alembic_path), migration_target.revision)

    def business_schema(path):
        return {
            key: value
            for key, value in snapshot(path)["schema"].items()
            if value[0] != "alembic_version"
        }

    # First retain the exact historical hs_0004 comparison. Only then follow
    # head when comparing with current ORM metadata and startup validation.
    assert business_schema(migration_database) == business_schema(alembic_path)
    for path in (migration_database, alembic_path):
        command.upgrade(migration_config(path), "head")
    assert (
        business_schema(migration_database)
        == business_schema(orm_path)
        == business_schema(alembic_path)
    )
    for path in (migration_database, orm_path, alembic_path):
        assert_integrity(path)
    before, original_bytes = (
        snapshot(migration_database),
        migration_database.read_bytes(),
    )
    app = create_app({"TESTING": True, "DATABASE": str(migration_database)})
    app.extensions["heatshield_engine"].dispose()
    assert snapshot(migration_database) == before
    assert migration_database.read_bytes() == original_bytes
