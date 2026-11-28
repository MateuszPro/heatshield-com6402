"""Immutable-history protection on supported application writers.

The application cases never set recursive_triggers: production connection
configuration must supply the protection. External-writer cases deliberately
disable it to document the boundary of the selected connection-level approach.
All databases and records are isolated and fictional.
"""

import sqlite3
from contextlib import closing

import pytest
from sqlalchemy.exc import IntegrityError

from opening_hours_migration_helpers import snapshot


STAMP = "2026-11-27T12:00:00.000Z"
COLUMNS = {
    "audit_logs": ("id", "action", "entity_type", "entity_id", "staff_user_id",
                   "created_at", "before_json", "after_json"),
    "duplicate_reviews": ("id", "request_id_low", "request_id_high", "version_low",
                          "version_high", "decision", "staff_user_id", "created_at"),
}
AUDIT_ROW = (10, "request.updated", "support_request", 1, "fictional-original",
             STAMP, '{"priority":"low"}', '{"priority":"high"}')
REVIEW_ROW = (20, 1, 2, "version-1", "version-1", "accepted", "fictional-original", STAMP)
SECOND_REVIEW = (30, 1, 2, "version-2", "version-2", "accepted", "fictional-original", STAMP)
PREFIXES = ("INSERT OR REPLACE", "REPLACE")


def insert_statement(table, rows, prefix="INSERT", *, omit_id=False):
    columns = COLUMNS[table][1:] if omit_id else COLUMNS[table]
    placeholders = "(" + ",".join("?" for _ in columns) + ")"
    return (
        f"{prefix} INTO {table} ({','.join(columns)}) VALUES "
        + ",".join(placeholders for _ in rows),
        tuple(value for row in rows for value in (row[1:] if omit_id else row)),
    )


def fresh_row(table, identifier=50):
    if table == "audit_logs":
        return (identifier, *AUDIT_ROW[1:4], "fictional-new", STAMP, None, '{"priority":"urgent"}')
    return (identifier, 1, 3, "version-new", "version-new", "rejected", "fictional-new", STAMP)


@pytest.fixture
def history_database(app, db_path):
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executemany(
            "INSERT INTO support_requests "
            "(id,resident_name,phone_number,town_city,area,category,created_at,updated_at) "
            "VALUES (?,'Fictional Resident','07700 900123','Bolton','Fictional Ward',"
            "'cooling_space',?,?)", [(identifier, STAMP, STAMP) for identifier in (1, 2, 3)],
        )
        for table, rows in (
            ("audit_logs", [AUDIT_ROW, (-1, *AUDIT_ROW[1:])]),
            ("duplicate_reviews", [REVIEW_ROW, SECOND_REVIEW,
                                   (-1, 1, 3, "version-old", "version-old", "accepted", "fictional-original", STAMP)]),
        ):
            db.execute(*insert_statement(table, rows))
    return db_path


def assert_rejected_and_preserved(app, path, statement, parameters=()):
    """Commit the attempted statement's transaction, then inspect independently.

    Catch inside the transaction so an automatic context-manager rollback cannot
    hide a partial write. ABORT must itself undo every row of the statement.
    """
    before = snapshot(path)
    error = None
    with app.extensions["heatshield_engine"].begin() as connection:
        try:
            connection.exec_driver_sql(statement, parameters)
        except IntegrityError as exc:
            error = exc
    after = snapshot(path)
    assert after == before, "Supported writer changed persisted immutable history"
    assert error is not None, "Conflicting history write must be rejected, even with identical values"
    assert "cannot be" in str(error)


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("identifier", [10, -1], ids=["positive-id", "negative-id"])
@pytest.mark.parametrize("identical", [False, True], ids=["changed-payload", "identical-payload"])
def test_application_rejects_audit_primary_key_replacement(app, history_database, prefix, identifier, identical):
    row = (identifier, *AUDIT_ROW[1:]) if identical else (identifier, *fresh_row("audit_logs")[1:])
    assert_rejected_and_preserved(app, history_database, *insert_statement("audit_logs", [row], prefix))


REVIEW_CONFLICTS = (
    pytest.param((20, *fresh_row("duplicate_reviews")[1:]), False, id="primary-key-only"),
    pytest.param((-1, *fresh_row("duplicate_reviews")[1:]), False, id="negative-primary-key"),
    pytest.param((40, *REVIEW_ROW[1:5], "rejected", "fictional-new", STAMP), False, id="composite-key-new-id"),
    pytest.param((None, *REVIEW_ROW[1:5], "rejected", "fictional-new", STAMP), True, id="composite-key-generated-id"),
    pytest.param((20, *SECOND_REVIEW[1:5], "rejected", "fictional-new", STAMP), False, id="two-existing-records"),
    pytest.param(REVIEW_ROW, False, id="identical-payload"),
)


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("row,omit_id", REVIEW_CONFLICTS)
def test_application_rejects_review_primary_and_composite_key_replacement(
    app, history_database, prefix, row, omit_id,
):
    assert_rejected_and_preserved(
        app, history_database, *insert_statement("duplicate_reviews", [row], prefix, omit_id=omit_id),
    )


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("table", COLUMNS)
def test_application_rejected_multirow_replacement_preserves_every_record(
    app, history_database, prefix, table,
):
    original_id = 10 if table == "audit_logs" else 20
    # The valid first row must not survive when the second row conflicts.
    rows = [fresh_row(table), fresh_row(table, original_id)]
    assert_rejected_and_preserved(app, history_database, *insert_statement(table, rows, prefix))


@pytest.mark.parametrize("table", COLUMNS)
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE", "UPSERT"])
def test_application_preserves_existing_update_delete_and_upsert_protection(
    app, history_database, table, operation,
):
    identifier = 10 if table == "audit_logs" else 20
    if operation == "UPDATE":
        sql, parameters = f"UPDATE {table} SET staff_user_id='fictional-change' WHERE id=?", (identifier,)
    elif operation == "DELETE":
        sql, parameters = f"DELETE FROM {table} WHERE id=?", (identifier,)
    else:
        original = AUDIT_ROW if table == "audit_logs" else REVIEW_ROW
        sql, parameters = insert_statement(table, [original])
        sql += " ON CONFLICT(id) DO UPDATE SET staff_user_id='fictional-change'"
    assert_rejected_and_preserved(app, history_database, sql, parameters)


@pytest.mark.parametrize("table", COLUMNS)
@pytest.mark.parametrize("identifier", ["omitted", None, -5, 0, 50], ids=["omitted", "null", "negative", "zero", "positive"])
def test_application_allows_new_history_with_every_supported_id_form(app, history_database, table, identifier):
    before = snapshot(history_database)
    row = fresh_row(table, None if identifier == "omitted" else identifier)
    with app.extensions["heatshield_engine"].begin() as connection:
        connection.exec_driver_sql(*insert_statement(table, [row], omit_id=identifier == "omitted"))
    after = snapshot(history_database)
    old_rows = {record[0]: record for record in before["data"][table]}
    new_rows = {record[0]: record for record in after["data"][table]}
    assert all(new_rows[key] == record for key, record in old_rows.items())
    assert len(new_rows) == len(old_rows) + 1
    added = [record for key, record in new_rows.items() if key not in old_rows]
    assert len(added) == 1 and added[0][1:] == row[1:]
    if identifier not in ("omitted", None):
        assert added[0][0] == identifier
    else:
        assert type(added[0][0]) is int and added[0][0] > max(old_rows)
    # The fixture includes historical ID -1 in both tables. It must not prevent
    # legitimate generated identifiers or be altered to make insertion succeed.
    assert new_rows[-1] == old_rows[-1]
    for section in ("schema", "raw_schema", "columns", "column_metadata", "foreign_keys", "user_version"):
        assert after[section] == before[section]
    for other_table in before["data"]:
        if other_table != table:
            assert after["data"][other_table] == before["data"][other_table]
            assert after["types"][other_table] == before["types"][other_table]


@pytest.mark.parametrize("table", COLUMNS)
@pytest.mark.parametrize("operation", ["OR IGNORE", "DO NOTHING", "DO UPDATE WHERE FALSE"])
def test_application_preserves_harmless_conflict_noops(app, history_database, table, operation):
    before = snapshot(history_database)
    original = AUDIT_ROW if table == "audit_logs" else REVIEW_ROW
    sql, parameters = insert_statement(table, [original], "INSERT OR IGNORE" if operation == "OR IGNORE" else "INSERT")
    if operation == "DO NOTHING":
        sql += " ON CONFLICT DO NOTHING"
    elif operation == "DO UPDATE WHERE FALSE":
        sql += " ON CONFLICT DO UPDATE SET staff_user_id='fictional-change' WHERE 0"
    with app.extensions["heatshield_engine"].begin() as connection:
        connection.exec_driver_sql(sql, parameters)
    assert snapshot(history_database) == before


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("table", COLUMNS)
def test_external_connection_with_recursion_disabled_can_replace_history(
    history_database, prefix, table,
):
    """Document an unsupported writer setting, not an application requirement.

    This remains a passing boundary demonstration after application connections
    enable recursion. It must not be mistaken for proof of immutable history.
    """
    before = snapshot(history_database)
    row = ((10, *fresh_row(table)[1:]) if table == "audit_logs" else
           (20, *SECOND_REVIEW[1:5], "rejected", "fictional-new", STAMP))
    with closing(sqlite3.connect(history_database)) as external, external:
        external.execute("PRAGMA foreign_keys=ON")
        external.execute("PRAGMA recursive_triggers=OFF")
        assert external.execute("PRAGMA recursive_triggers").fetchone() == (0,)
        external.execute(*insert_statement(table, [row], prefix))
    after = snapshot(history_database)
    victims = {10} if table == "audit_logs" else {20, 30}
    expected = sorted([record for record in before["data"][table] if record[0] not in victims] + [row])
    assert after["data"][table] == expected
    for other_table in before["data"]:
        if other_table != table:
            assert after["data"][other_table] == before["data"][other_table]
    assert after["schema"] == before["schema"]
    with closing(sqlite3.connect(history_database)) as reader:
        assert reader.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert reader.execute("PRAGMA foreign_key_check").fetchall() == []
