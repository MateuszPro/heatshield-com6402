import sqlite3
from contextlib import closing
import pytest


def test_cooling_centres_table_has_required_columns(app, db_path):
    """Check that the Flask app creates the cooling centres table."""

    with closing(sqlite3.connect(db_path)) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(cooling_centres)")
        }

    assert columns == {
        "id",
        "name",
        "capacity",
        "is_open",
        "area",
        "opens_at_minutes",
        "closes_at_minutes",
        "deleted_at",
        "address",
        "postcode",
        "latitude",
        "longitude",
        "location_source",
    }


@pytest.mark.parametrize(
    "name, capacity, is_open",
    [
        ("   ", 10, 1),
        ("Cooling Centre A", -5, 1),
        ("Cooling Centre A", 10, 3),
    ],
)
def test_cooling_centres_reject_invalid_data(app, db_path, name, capacity, is_open):
    with closing(sqlite3.connect(db_path)) as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO cooling_centres
                (name, capacity, is_open)
                VALUES (?, ?, ?)
                """,
                (name, capacity, is_open),
            )


def test_new_centre_is_open_by_default(app, db_path):
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute(
            """
            INSERT INTO cooling_centres (name, capacity)
            VALUES (?, ?)
            """,
            ("Cooling Centre A", 10),
        )

        connection.commit()

        centre = connection.execute(
            """
            SELECT capacity, is_open
            FROM cooling_centres
            WHERE name = ?
            """,
            ("Cooling Centre A",),
        ).fetchone()

    assert centre == (10, 1)
