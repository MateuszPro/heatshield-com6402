"""Fictional, disposable Phase 3 index experiments; never migration utilities.

Capture executed SQL at the SQLAlchemy/DBAPI boundary. Flask creates and validates
the implemented candidate schema. Only its isolated baseline copy has the three
new indexes removed; the application is never opened against that older schema.
"""

import random
import sqlite3
from contextlib import closing, contextmanager

from sqlalchemy import event

from auth_helpers import staff_headers
from backend.heatshield_api import create_app
from backend.heatshield_api.db import normalise_schema_sql, unicode_casefold


INDEX_DEFINITIONS = {
    "idx_bookings_active_centre": (
        "CREATE INDEX idx_bookings_active_centre ON bookings (centre_id) "
        "WHERE status = 'active'"
    ),
    "idx_bookings_request": "CREATE INDEX idx_bookings_request ON bookings (request_id)",
    "idx_bookings_reassignment": (
        "CREATE INDEX idx_bookings_reassignment ON bookings (id) "
        "WHERE needs_reassignment = 1"
    ),
}
BUSINESS_TABLES = (
    "support_requests", "cooling_centres", "bookings", "audit_logs",
    "duplicate_reviews", "ai_suggestions",
)
NOW = "2026-11-27T12:00:00.000Z"


@contextmanager
def inspection_connection(path):
    """Open an existing experiment file, retaining FK enforcement and the UDF."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.create_function("heatshield_casefold", 1, unicode_casefold, deterministic=True)
        yield db


def inspect_schema(db):
    """Read DDL and PRAGMA metadata independently of SQLAlchemy declarations."""
    objects = db.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"
    ).fetchall()
    tables, indexes = {}, {}
    for kind, name, _table, _sql in objects:
        quoted = '"' + name.replace('"', '""') + '"'
        if kind == "table":
            tables[name] = {
                "columns": db.execute(f"PRAGMA table_xinfo({quoted})").fetchall(),
                "foreign_keys": db.execute(f"PRAGMA foreign_key_list({quoted})").fetchall(),
            }
            for _sequence, index_name, unique, origin, partial in db.execute(f"PRAGMA index_list({quoted})"):
                indexes[index_name] = {"unique": unique, "origin": origin, "partial": partial}
        elif kind == "index":
            # Table objects sort after indexes; fill key details in a second pass.
            continue
    for name, details in indexes.items():
        quoted = '"' + name.replace('"', '""') + '"'
        details["columns"] = db.execute(f"PRAGMA index_info({quoted})").fetchall()
        details["storage_keys"] = db.execute(f"PRAGMA index_xinfo({quoted})").fetchall()
    return {"objects": objects, "tables": tables, "indexes": indexes}


def inspect_candidate_schema(db):
    """Reject absent or incorrect implemented indexes before making a baseline."""
    inspected = inspect_schema(db)
    expected_columns = {
        "idx_bookings_active_centre": ["centre_id"],
        "idx_bookings_request": ["request_id"],
        "idx_bookings_reassignment": ["id"],
    }
    definitions = {name: (table, sql) for kind, name, table, sql in inspected["objects"] if kind == "index"}
    for name, expected_sql in INDEX_DEFINITIONS.items():
        assert name in definitions, f"Implemented ORM candidate is missing {name}; no comparison is possible."
        table, actual_sql = definitions[name]
        assert table == "bookings"
        assert normalise_schema_sql(actual_sql) == normalise_schema_sql(expected_sql), name
        index = inspected["indexes"][name]
        assert index["unique"] == 0 and index["origin"] == "c", name
        assert index["partial"] == int(" WHERE " in expected_sql), name
        assert [column[2] for column in index["columns"]] == expected_columns[name], name
    return inspected


def remove_new_indexes_from_baseline(db_path):
    """Remove exactly three implemented indexes from a disposable control copy."""
    with inspection_connection(db_path.resolve()) as db, db:
        inspect_candidate_schema(db)
        # Explicit BEGIN also makes DDL atomic under sqlite3's legacy mode.
        db.execute("BEGIN IMMEDIATE")
        for name in INDEX_DEFINITIONS:
            db.execute(f'DROP INDEX "{name}"')


def inspect_experiment_pair(baseline, candidate):
    """Fail if the comparison is a no-op or differs beyond the approved indexes."""
    before, after = inspect_schema(baseline), inspect_candidate_schema(candidate)
    assert not set(INDEX_DEFINITIONS).intersection(before["indexes"]), "Baseline still contains new indexes: no-op comparison."
    assert set(after["indexes"]) - set(before["indexes"]) == set(INDEX_DEFINITIONS), (
        "Index difference is not exactly the three approved indexes."
    )
    assert before["objects"] == [
        row for row in after["objects"]
        if not (row[0] == "index" and row[1] in INDEX_DEFINITIONS)
    ], "Baseline differs in existing DDL, constraints, triggers or other objects."
    assert before["tables"] == after["tables"]
    assert before["indexes"] == {
        name: details for name, details in after["indexes"].items() if name not in INDEX_DEFINITIONS
    }, "Existing index definitions changed."
    for table in BUSINESS_TABLES:
        columns = before["tables"][table]["columns"]
        types = ",".join('typeof("' + column[1].replace('"', '""') + '")' for column in columns)
        statement = f'SELECT *,{types} FROM "{table}" ORDER BY id'
        assert baseline.execute(statement).fetchall() == candidate.execute(statement).fetchall(), (
            f"Business records or storage types differ: {table}"
        )
    assert baseline.execute("SELECT * FROM sqlite_sequence ORDER BY name").fetchall() == candidate.execute(
        "SELECT * FROM sqlite_sequence ORDER BY name"
    ).fetchall(), "Autoincrement metadata differs."
    for db in (baseline, candidate):
        assert_integrity(db)
    return {"baseline": before, "candidate": after, "only_removed_indexes": list(INDEX_DEFINITIONS)}


def copy_database(source, destination):
    assert not destination.exists(), "Experiment destinations must be new files."
    with inspection_connection(source.resolve()) as original:
        with closing(sqlite3.connect(destination)) as copied:
            original.backup(copied)


def populate_workload(path, request_count, history_per_request):
    """Deterministic history-heavy or active-heavy data across all six entities."""
    assert request_count >= 1000
    rng = random.Random(314159)
    requests, eligible = [], []
    for identifier in range(1, request_count + 1):
        category = rng.choices(
            ["cooling_space", "welfare_visit", "practical_assistance"], [60, 25, 15],
        )[0]
        status = rng.choices(["open", "in_progress", "resolved", "cancelled"], [50, 20, 20, 10])[0]
        deleted = NOW if rng.random() < .1 else None
        if identifier in (101, request_count - 1, request_count):
            category, status, deleted = "cooling_space", "open", None
        requests.append((
            identifier, f"Fictional Resident {identifier}", "07700 900123",
            f"Fictional Town {identifier % 10}", f"Fictional Area {identifier % 100}",
            category, status, "medium", NOW, NOW, "Fictional support details. " * 6, deleted,
        ))
        if category == "cooling_space" and status in ("open", "in_progress") and not deleted:
            eligible.append(identifier)

    rng = random.Random(271828)
    def centre_id():
        return 1 if rng.random() < .2 else rng.randrange(2, 101)

    bookings = []
    for identifier in range(1, request_count + 1):
        for _ in range(history_per_request):
            bookings.append((len(bookings) + 1, identifier, centre_id(), "cancelled", 0, NOW, NOW))
    for identifier in eligible:
        if identifier >= request_count - 1:
            continue  # Two eligible requests reserved for actual creation calls.
        if rng.random() < .8 or identifier == 101:
            cid = centre_id()
            bookings.append((
                len(bookings) + 1, identifier, cid, "active",
                int(cid % 10 == 0 or rng.random() < .02), NOW, NOW,
            ))
    with inspection_connection(path.resolve()) as db, db:
        db.executemany(
            "INSERT INTO support_requests (id,resident_name,phone_number,town_city,area,"
            "category,status,priority,created_at,updated_at,description,deleted_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", requests,
        )
        db.executemany(
            "INSERT INTO cooling_centres (id,name,capacity,is_open,area) VALUES (?,?,?,?,?)",
            [(i, f"Fictional Centre {i}", request_count, int(i % 10 != 0), "Fictional Ward")
             for i in range(1, 101)],
        )
        db.executemany(
            "INSERT INTO bookings (id,request_id,centre_id,status,needs_reassignment,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?)", bookings,
        )
        db.executemany(
            "INSERT INTO audit_logs (action,entity_type,entity_id,staff_user_id,created_at,after_json) "
            "VALUES ('booking.created','booking',?,'fictional-staff',?,'{}')",
            [(1 + i % len(bookings), NOW) for i in range(request_count * 4)],
        )
        db.executemany(
            "INSERT INTO duplicate_reviews (request_id_low,request_id_high,version_low,version_high,"
            "decision,staff_user_id,created_at) VALUES (?,?,?,?,'accepted','fictional-staff',?)",
            [(i, i + 1, NOW, NOW, NOW) for i in range(1, request_count, 2)],
        )
        db.executemany(
            "INSERT INTO ai_suggestions (request_id,status,source,summary,reason,support_option,"
            "missing_information,created_at,created_by,request_updated_at) "
            "VALUES (?,?,'test_fixture','Fictional assessment','Fictional reason',"
            "'Staff choose manually','[]',?,'fictional-staff',?)",
            [(i, "pending" if i % 10 == 1 else "approved", NOW, NOW)
             for i in range(1, request_count // 2 + 1)],
        )


def capture_workload(app, request_count):
    """Observe real authorised API calls, including creation and closure.

    These calls change only the capture database. The benchmark copies are made
    beforehand, so every captured SELECT is replayed against identical data.
    """
    engine = app.extensions["heatshield_engine"]
    client = app.test_client()
    headers = staff_headers(app, "fictional-index-reviewer", [
        "bookings:read", "bookings:write", "requests:read", "requests:write",
    ])
    captured = []
    operations = [
        ("request_history", "get", "/api/bookings?request_id=101", None, 200),
        ("centre_history", "get", "/api/bookings?centre_id=42", None, 200),
        ("hot_centre_history", "get", "/api/bookings?centre_id=1", None, 200),
        ("reassignment_queue", "get", "/api/bookings?needs_reassignment=true", None, 200),
        ("unfiltered_bookings", "get", "/api/bookings", None, 200),
        ("centre_list", "get", "/api/centres", None, 200),
        ("centre_detail", "get", "/api/centres/42", None, 200),
        ("report", "get", "/api/reports/summary", None, 200),
        ("requests_open", "get", "/api/requests?status=open", None, 200),
        ("duplicate_history", "get", "/api/requests/101/duplicate-reviews", None, 200),
        ("ai_history", "get", "/api/ai/suggestions?request_id=101", None, 200),
        ("create_cold", "post", "/api/bookings", {"request_id": request_count, "centre_id": 42}, 201),
        ("create_hot", "post", "/api/bookings", {"request_id": request_count - 1, "centre_id": 1}, 201),
        ("duplicate_active", "post", "/api/bookings", {"request_id": 101, "centre_id": 42}, 409),
        ("closure", "post", "/api/centres/42/close", {}, 200),
    ]
    for source, method, url, payload, status in operations:
        statements = []
        def before_execute(_connection, _cursor, statement, parameters, _context, many):
            if statement.lstrip().upper().startswith("SELECT"):
                assert not many
                statements.append({
                    "name": f"{source}:{len(statements)}", "source": source,
                    "sql": statement, "parameters": tuple(parameters),
                    "ordered": "ORDER BY" in statement.upper(),
                })
        event.listen(engine, "before_cursor_execute", before_execute)
        try:
            response = getattr(client, method)(url, headers=headers, **({"json": payload} if payload is not None else {}))
            assert response.status_code == status, (url, response.status_code, response.get_json())
        finally:
            event.remove(engine, "before_cursor_execute", before_execute)
        assert statements, f"No actual SQL captured for {url}"
        captured.extend(statements)
    return captured


def prepare_experiment(directory, request_count=3000, history_per_request=2):
    """Validate the ORM candidate; remove new indexes only from its control copy."""
    candidate = directory / "candidate.sqlite3"
    assert not candidate.exists()
    config = {
        "TESTING": True, "DATABASE": str(candidate),
        "API_JWT_SECRET": "fictional-index-benchmark-secret",
        "API_JWT_ISSUER": "heatshield-django", "API_JWT_AUDIENCE": "heatshield-flask",
    }
    app = create_app(config)
    try:
        populate_workload(candidate, request_count, history_per_request)
    finally:
        app.extensions["heatshield_engine"].dispose()
    # Reopen the populated candidate through the unmodified startup validator.
    validated = create_app(config)
    validated.extensions["heatshield_engine"].dispose()
    with inspection_connection(candidate.resolve()) as db:
        inspect_candidate_schema(db)
    baseline, capture_path = directory / "baseline.sqlite3", directory / "capture.sqlite3"
    copy_database(candidate, baseline)
    copy_database(candidate, capture_path)
    remove_new_indexes_from_baseline(baseline)
    with inspection_connection(baseline.resolve()) as left, inspection_connection(candidate.resolve()) as right:
        inspect_experiment_pair(left, right)
    # The deliberately old baseline is only queried with sqlite3; it is never
    # passed to Flask or accepted by a weakened application schema validator.
    capture_app = create_app({**config, "DATABASE": str(capture_path)})
    try:
        queries = capture_workload(capture_app, request_count)
    finally:
        capture_app.extensions["heatshield_engine"].dispose()
    return baseline, candidate, queries


def explain(db, query):
    return [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + query["sql"], query["parameters"])]


def rows_for_comparison(db, query):
    rows = db.execute(query["sql"], query["parameters"]).fetchall()
    return rows if query["ordered"] else sorted(rows, key=repr)


def business_snapshot(db):
    return {table: db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
            for table in BUSINESS_TABLES}


def assert_integrity(db):
    assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
