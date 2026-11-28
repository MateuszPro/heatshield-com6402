"""Register an existing HeatShield SQLAlchemy database with Alembic.

Checks SQLite integrity, foreign keys and the full schema before registering
it. Recognised frozen schemas are registered at hs_0001 through hs_0008.
It does not rebuild tables or delete business records. Unknown or incompatible
databases are rejected without being stamped. Current ORM metadata alone is not
evidence that a released migration represents that schema.
"""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from alembic import command
from alembic.config import Config
from db_migrations.versions.hs_0001_initial_schema import (
    BASELINE_DDL,
    revision as BASELINE_REVISION,
)
from db_migrations.versions.hs_0002_ai_suggestions import (
    AI_SUGGESTIONS_DDL,
    revision as AI_REVISION,
)
from db_migrations.versions.hs_0003_database_integrity import (
    CURRENT_DDL as INTEGRITY_DDL,
    revision as INTEGRITY_REVISION,
)
from db_migrations.versions.hs_0004_opening_hours_and_booking_indexes import (
    CURRENT_DDL as HOURS_INDEX_DDL,
    revision as HOURS_INDEX_REVISION,
)
from db_migrations.versions.hs_0005_emergency_flags import (
    CURRENT_DDL as EMERGENCY_FLAGS_DDL,
    revision as EMERGENCY_FLAGS_REVISION,
)
from db_migrations.versions.hs_0006_centre_archival import (
    CURRENT_DDL as ARCHIVAL_DDL,
    revision as ARCHIVAL_REVISION,
)
from db_migrations.versions.hs_0007_centre_location import (
    CURRENT_DDL as LOCATION_DDL,
    revision as LOCATION_REVISION,
)
from db_migrations.versions.hs_0008_request_location import (
    CURRENT_DDL as REQUEST_LOCATION_DDL,
    revision as REQUEST_LOCATION_REVISION,
)
from scripts.migrate_legacy_database import _schema

ROOT = Path(__file__).resolve().parents[1]


def historical_revision(raw):
    """Recognise complete frozen schemas, including their indexes and triggers."""
    actual = _schema(raw)
    recognised = (
        (BASELINE_REVISION, BASELINE_DDL),
        (AI_REVISION, BASELINE_DDL + AI_SUGGESTIONS_DDL),
        (INTEGRITY_REVISION, INTEGRITY_DDL),
        (HOURS_INDEX_REVISION, HOURS_INDEX_DDL),
        (EMERGENCY_FLAGS_REVISION, EMERGENCY_FLAGS_DDL),
        (ARCHIVAL_REVISION, ARCHIVAL_DDL),
        (LOCATION_REVISION, LOCATION_DDL),
        (REQUEST_LOCATION_REVISION, REQUEST_LOCATION_DDL),
    )
    for revision, definitions in recognised:
        with closing(sqlite3.connect(":memory:")) as reference:
            for statement in definitions:
                reference.execute(statement)
            if actual == _schema(reference):
                return revision
    return None


def inspect_unversioned(raw):
    """Reject invalid data or an already registered schema before stamping."""
    if raw.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise RuntimeError("SQLite integrity_check failed; schema not stamped.")
    if raw.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise RuntimeError("Foreign key violations found; schema not stamped.")
    objects = raw.execute("SELECT type, name, sql FROM sqlite_schema").fetchall()
    if any(name == "alembic_version" for _kind, name, _sql in objects):
        raise RuntimeError(
            "An Alembic version table already exists; do not restamp it."
        )
    return objects, _schema(raw)


def adopt(path):
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise RuntimeError(f"The existing database does not exist: {path}")

    # A read-only connection guarantees that the preflight cannot create
    # database objects or alter data if the user selects the wrong file.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as raw:
        raw.execute("BEGIN")  # Classify one consistent read-only snapshot.
        _objects, expected_schema = inspect_unversioned(raw)
        revision = historical_revision(raw)

    if revision is None:
        raise RuntimeError(
            "The database schema is incompatible or incomplete for registration: "
            "no recognised frozen Alembic revision matches it. Schema not stamped. "
            "Current ORM metadata may require an outstanding migration."
        )

    def validate_registration(connection):
        # Alembic calls this under its BEGIN IMMEDIATE lock, in the same
        # transaction as stamping. A change since preflight cannot be adopted.
        _objects, actual_schema = inspect_unversioned(
            connection.connection.driver_connection
        )
        if actual_schema != expected_schema:
            raise RuntimeError(
                "The database schema changed during registration; schema not stamped."
            )

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["database_path"] = str(path)
    cfg.attributes["validated_stamp"] = True
    cfg.attributes["validate_registration"] = validate_registration
    command.stamp(cfg, revision)
    print(
        f"Registered the verified frozen schema as Alembic {revision}. "
        "Upgrade the same explicit database path separately; registration does not migrate data."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", required=True, help="Existing Flask SQLite database path"
    )
    options = parser.parse_args()
    adopt(options.database)


if __name__ == "__main__":
    main()
