"""Register an existing HeatShield SQLAlchemy database with Alembic.

Checks SQLite integrity, foreign keys and the full schema before registering
it. A database matching current metadata is registered at the latest revision.
Recognised historical schemas are registered at hs_0001 or hs_0002, as appropriate;
run `alembic upgrade head` afterwards to apply outstanding migrations.
It does not rebuild tables or delete business records. Unknown or incompatible
databases are rejected without being stamped.
"""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

from backend.heatshield_api.db import validate_current_schema
from db_migrations.versions.hs_0001_initial_schema import BASELINE_DDL, revision as BASELINE_REVISION
from db_migrations.versions.hs_0002_ai_suggestions import AI_SUGGESTIONS_DDL, revision as AI_REVISION
from scripts.migrate_legacy_database import _schema

HEAD_REVISION = "head"
ROOT = Path(__file__).resolve().parents[1]


def historical_revision(raw):
    """Recognise complete frozen schemas, including their indexes and triggers."""
    actual = _schema(raw)
    with closing(sqlite3.connect(":memory:")) as reference:
        for statement in BASELINE_DDL:
            reference.execute(statement)
        if actual == _schema(reference):
            return BASELINE_REVISION
        for statement in AI_SUGGESTIONS_DDL:
            reference.execute(statement)
        if actual == _schema(reference):
            return AI_REVISION
    return None


def inspect_unversioned(raw):
    """Reject invalid data or an already registered schema before stamping."""
    if raw.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise RuntimeError("SQLite integrity_check failed; schema not stamped.")
    if raw.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise RuntimeError("Foreign key violations found; schema not stamped.")
    objects = raw.execute("SELECT type, name, sql FROM sqlite_schema").fetchall()
    if any(name == "alembic_version" for _kind, name, _sql in objects):
        raise RuntimeError("An Alembic version table already exists; do not restamp it.")
    return objects, _schema(raw)


def adopt(path):
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise RuntimeError(f"The existing database does not exist: {path}")

    # A read-only connection guarantees that the preflight cannot create
    # database objects or alter data if the user selects the wrong file.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as raw:
        raw.execute("BEGIN")  # Classify one consistent read-only snapshot.
        objects, expected_schema = inspect_unversioned(raw)
        revision = historical_revision(raw)

    if revision is None:
        engine = create_engine(URL.create("sqlite+pysqlite", database=str(path)), poolclass=NullPool)
        try:
            with engine.connect() as conn:
                validate_current_schema(conn, objects)
        finally:
            engine.dispose()
        revision = HEAD_REVISION

    def validate_registration(connection):
        # Alembic calls this under its BEGIN IMMEDIATE lock, in the same
        # transaction as stamping. A change since preflight cannot be adopted.
        _objects, actual_schema = inspect_unversioned(connection.connection.driver_connection)
        if actual_schema != expected_schema:
            raise RuntimeError("The database schema changed during registration; schema not stamped.")

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["database_path"] = str(path)
    cfg.attributes["validated_stamp"] = True
    cfg.attributes["validate_registration"] = validate_registration
    command.stamp(cfg, revision)
    if revision != HEAD_REVISION:
        print(f"Registered the verified historical schema as Alembic {revision}. "
              "Now run: python -m alembic -c alembic.ini upgrade head")
    else:
        print("Registered the verified HeatShield schema at the latest Alembic revision.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="Existing Flask SQLite database path")
    options = parser.parse_args()
    adopt(options.database)


if __name__ == "__main__":
    main()
