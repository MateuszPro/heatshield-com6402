# This file adds fictional cooling centres to the database.
# We use these centres for development and demonstrations.
# Each centre has a name, capacity and open/closed status.
# The function avoids adding the same centre twice.
# All data is saved in our shared SQLite database.

import click

from flask.cli import with_appcontext
from .db import get_db

# Sample cooling centres.
# 1 means open, and 0 means closed.
DEMO_CENTRES = (
    ("Cooling Centre A", 10, 1),
    ("Cooling Centre B", 15, 1),
    ("Cooling Centre C", 8, 0),
)


def seed_cooling_centres(connection):
    """Add sample cooling centres without creating duplicates."""

    for name, capacity, is_open in DEMO_CENTRES:
        connection.execute(
            """
            INSERT INTO cooling_centres (name, capacity, is_open)
            SELECT ?, ?, ?
            WHERE NOT EXISTS (
                SELECT 1
                FROM cooling_centres
                WHERE name = ?
            )
            """,
            (name, capacity, is_open, name),
        )

    connection.commit()

@click.command("seed-centres")
@with_appcontext
def seed_centres_command():
    """Run the cooling centre seeding function from the terminal."""

    # Get the shared SQLite connection.
    connection = get_db()

    # Add fictional centres without creating duplicates.
    seed_cooling_centres(connection)

    # Show a message when the command finishes.
    click.echo("Demo cooling centres are ready.")