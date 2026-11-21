import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS support_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    resident_name TEXT NOT NULL,
    phone_number TEXT NOT NULL,
    town_city TEXT NOT NULL,
    area TEXT NOT NULL,
    category TEXT NOT NULL
        CHECK (category IN ('cooling_space', 'welfare_visit', 'practical_assistance')),
    status TEXT NOT NULL DEFAULT 'open',
    priority TEXT NOT NULL DEFAULT 'medium',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cooling_centres (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    capacity INTEGER NOT NULL CHECK (capacity >= 0),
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

    FOREIGN KEY (request_id) REFERENCES support_requests(id),
    FOREIGN KEY (centre_id) REFERENCES cooling_centres(id)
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
    """Return the SQLite connection for the current request."""
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])

         # Enforce relationships between database tables.
        g.db.execute("PRAGMA foreign_keys = ON")

        g.db.row_factory = sqlite3.Row
        g.db.create_function(
            "heatshield_casefold", 1, unicode_casefold, deterministic=True
        )
    return g.db




def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(app):
    """Create the tables if needed and close the connection after each request."""
    Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(app.config["DATABASE"])) as connection:
        connection.executescript(SCHEMA)
    app.teardown_appcontext(close_db)
