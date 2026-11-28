"""Inspect implemented ORM indexes on fresh and normally reopened databases.

The original RED assertions remain unchanged. Neither fixture case installs
index DDL: normal Flask initialisation must create or validate the real schema.
"""

import re
import sqlite3
from contextlib import closing

import pytest

from backend.heatshield_api import create_app


@pytest.fixture(params=(False, True), ids=("fresh-orm-schema", "reopened-orm-schema"))
def index_database(request, app, db_path):
    """Keep schema creation and startup validation as independent controls."""
    reopened = None
    try:
        if request.param:
            app.extensions["heatshield_engine"].dispose()
            before = db_path.read_bytes()
            reopened = create_app(dict(app.config))
            assert db_path.read_bytes() == before, "Startup must validate without repairing the schema."
        with closing(sqlite3.connect(db_path)) as connection:
            connection.row_factory = sqlite3.Row
            yield connection
    finally:
        if reopened is not None:
            reopened.extensions["heatshield_engine"].dispose()


def predicate_tokens(statement):
    """Ignore SQL formatting while preserving literals and predicate structure."""
    match = re.search(r"\bWHERE\b(.*)$", statement, flags=re.IGNORECASE | re.DOTALL)
    if match is None:
        return ()
    tokens = re.findall(
        r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|[A-Za-z_]\w*|\d+|[^\s]",
        match.group(1).strip().rstrip(";"),
    )
    tokens = [
        token if token.startswith("'") else token.strip('"').casefold()
        for token in tokens
    ]
    # Parentheses wrapping the complete expression do not change its meaning.
    while tokens and tokens[0] == "(" and tokens[-1] == ")":
        depth = 0
        for position, token in enumerate(tokens):
            depth += (token == "(") - (token == ")")
            if depth == 0:
                break
        if position != len(tokens) - 1:
            break
        tokens = tokens[1:-1]
    return tuple(tokens)


def assert_index(connection, name, columns, *, unique, predicate):
    """Check SQLite's stored definition rather than an ORM declaration alone."""
    indexes = {
        row["name"]: row for row in connection.execute("PRAGMA index_list(bookings)")
    }
    assert name in indexes, (
        f"Unimplemented booking index requirement: {name} is missing from "
        "the current database schema. Booking behaviour has not failed."
    )
    index = indexes[name]
    assert bool(index["unique"]) is unique, f"Unexpected uniqueness for {name}"
    assert bool(index["partial"]) is bool(predicate), f"Unexpected partial flag for {name}"
    assert index["origin"] == "c", f"Expected an explicitly named index: {name}"

    # Names come solely from the fixed test cases below, not user input.
    actual_columns = [
        row["name"] for row in connection.execute(f'PRAGMA index_info("{name}")')
    ]
    assert actual_columns == columns, f"Unexpected indexed columns for {name}"
    stored = connection.execute(
        "SELECT tbl_name, sql FROM sqlite_schema WHERE type = 'index' AND name = ?",
        (name,),
    ).fetchone()
    assert stored["tbl_name"] == "bookings"
    assert predicate_tokens(stored["sql"]) == predicate, (
        f"Unexpected stored predicate for {name}: {stored['sql']}"
    )


@pytest.mark.parametrize(
    "name, columns, predicate",
    (
        ("idx_bookings_active_centre", ["centre_id"], ("status", "=", "'active'")),
        ("idx_bookings_request", ["request_id"], ()),
        ("idx_bookings_reassignment", ["id"], ("needs_reassignment", "=", "1")),
    ),
    ids=("active-centre", "complete-request-history", "reassignment-queue"),
)
def test_proposed_booking_indexes_have_exact_columns_and_predicates(
    index_database, name, columns, predicate,
):
    assert_index(index_database, name, columns, unique=False, predicate=predicate)


def test_existing_active_booking_unique_index_is_preserved(index_database):
    assert_index(
        index_database,
        "idx_bookings_one_active_per_request",
        ["request_id"],
        unique=True,
        predicate=("status", "=", "'active'"),
    )
