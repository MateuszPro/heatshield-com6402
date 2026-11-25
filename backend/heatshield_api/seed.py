# This file adds fictional cooling centres to the database.
# We use these centres for development and demonstrations.
# Each centre has a name, capacity and open/closed status.
# The function avoids adding the same centre twice.
# All data is saved in our shared SQLite database.

import click

from flask.cli import with_appcontext
from sqlalchemy import select

from .db import get_session, transaction
from .models import CoolingCentre

# Sample cooling centres.
# True means open, and False means closed.
DEMO_CENTRES = (
    ("Cooling Centre A", 10, True, "Bolton", "09:00-18:00"),
    ("Cooling Centre B", 15, True, "Farnworth", "08:00-20:00"),
    ("Cooling Centre C", 8, False, "Horwich", "10:00-17:00"),
)


def seed_cooling_centres(session):
    """Add sample cooling centres without creating duplicates."""
    # Use the same write lock as other centre changes, including concurrent seeds.
    with transaction(session, write=True):
        for name, capacity, is_open, area, opening_hours in DEMO_CENTRES:
            existing = session.scalar(select(CoolingCentre.id).where(
                CoolingCentre.name == name
            ))
            if existing is None:
                session.add(CoolingCentre(
                    name=name, capacity=capacity, is_open=is_open,
                    area=area, opening_hours=opening_hours,
                ))
        session.flush()


@click.command("seed-centres")
@with_appcontext
def seed_centres_command():
    """Run the cooling centre seeding function from the terminal."""
    # Get the shared SQLAlchemy session for SQLite.
    session = get_session()
    # Add fictional centres without creating duplicates.
    seed_cooling_centres(session)
    # Show a message when the command finishes.
    click.echo("Demo cooling centres are ready.")
