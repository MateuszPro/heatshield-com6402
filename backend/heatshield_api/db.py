# This file manages the shared SQLite database for HeatShield.
# It creates the main tables for requests, cooling centres and bookings.
# It provides database connections for our Flask API.
# It enables foreign keys to protect relationships between records.
# It runs database migrations to add new features without losing existing data.
# It also closes database connections when they are no longer needed.

import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path

from flask import current_app, g

from .migrations import apply_migrations, validate_database_version


# Define the existing application tables and database rules.
SCHEMA = """
CREATE TABLE IF NOT EXISTS support_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    resident_name TEXT NOT NULL,
    phone_number TEXT NOT NULL,
    town_city TEXT NOT NULL,
    area TEXT NOT NULL,
    category TEXT NOT NULL
        CHECK (category IN (
            'cooling_space',
            'welfare_visit',
            'practical_assistance'
        )),
    status TEXT NOT NULL DEFAULT 'open',
    priority TEXT NOT NULL DEFAULT 'medium',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cooling_centres (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL
        CHECK (length(trim(name)) > 0),
    capacity INTEGER NOT NULL
        CHECK (capacity >= 0),
    is_open INTEGER NOT NULL DEFAULT 1
        CHECK (is_open IN (0, 1))
);

CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY,
    request_id INTEGER NOT NULL,
    centre_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'cancelled')),
    needs_reassignment INTEGER NOT NULL DEFAULT 0
        CHECK (needs_reassignment IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,

    FOREIGN KEY (request_id)
        REFERENCES support_requests(id),
    FOREIGN KEY (centre_id)
        REFERENCES cooling_centres(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS
idx_bookings_one_active_per_request
ON bookings(request_id)
WHERE status = 'active';
"""


def unicode_casefold(value):
    """Normalize Unicode text for case-insensitive SQLite comparisons."""
    return unicodedata.normalize("NFC", value).casefold()


def get_db():
    """Return the shared SQLite connection for the current Flask context."""

    # Open a connection only if one does not already exist.
    if "db" not in g:
        connection = sqlite3.connect(
            current_app.config["DATABASE"]
        )

        # Allow database columns to be accessed by their names.
        connection.row_factory = sqlite3.Row

        # Make SQLite check relationships between tables.
        connection.execute("PRAGMA foreign_keys = ON")

        # Support Unicode-aware searching on this connection.
        connection.create_function(
            "heatshield_casefold", 1, unicode_casefold, deterministic=True
        )

        # Store the connection for reuse during this Flask context.
        g.db = connection

    return g.db


def close_db(_error=None):
    """Close the database connection when the Flask context ends."""

    # Get and remove the current connection.
    db = g.pop("db", None)

    # Close the connection if it exists.
    if db is not None:
        db.close()


def init_db(app):
    """Create existing tables and apply new database migrations."""

    # Get the SQLite database location.
    database_path = Path(app.config["DATABASE"])

    # Create the database folder if it does not exist.
    database_path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    # Open a connection and close it automatically afterwards.
    with closing(sqlite3.connect(database_path)) as connection:

        # Check before executescript: it can commit an existing transaction.
        # A newer database must be rejected before any base tables are created.
        validate_database_version(connection)

        # Create missing application tables.
        # Existing tables and their records are preserved.
        connection.executescript(SCHEMA)

        # Apply pending database migrations.
        # These add audit storage and immutable duplicate-review history.
        apply_migrations(connection)

    # Register automatic connection cleanup.
    app.teardown_appcontext(close_db)
