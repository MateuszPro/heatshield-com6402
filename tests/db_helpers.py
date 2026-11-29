"""Independent SQLite fixture setup/inspection, never application data access.

The shared app fixture registers cleanup for each Flask context. Keeping this
outside the application lets tests verify ORM writes using a separate reader.
"""

import sqlite3
from contextlib import closing

from flask import current_app, g

from backend.heatshield_api.db import unicode_casefold


def database_state(db_path):
    """Read all business rows independently, retaining private and internal fields."""
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        return {
            table: [dict(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in ("support_requests", "bookings", "cooling_centres", "duplicate_reviews", "audit_logs")
        }


def get_db():
    """Return a test inspection connection for this temporary Flask database."""
    if 'inspection_db' not in g:
        connection = sqlite3.connect(current_app.config['DATABASE'])
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys = ON')
        connection.create_function(
            'heatshield_casefold', 1, unicode_casefold, deterministic=True,
        )
        g.inspection_db = connection
    return g.inspection_db


def close_inspection_db(_error=None):
    connection = g.pop('inspection_db', None)
    if connection is not None:
        connection.close()


def as_stored(request_response):
    """The database row behind a request response, for comparing the two.

    The response's `emergency` field (US10c) is read from emergency_flags, not
    stored on the request. These ordinary fixtures have no resident location.
    """
    row = {field: value for field, value in request_response.items() if field != "emergency"}
    return {**row, "deleted_at": None, "postcode": None, "latitude": None, "longitude": None}
