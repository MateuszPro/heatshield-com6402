"""Register an existing HeatShield SQLAlchemy database with Alembic.

Checks SQLite integrity, foreign keys and the full current schema before
registering the latest revision (a database created from the current models
already has every table). It does not rebuild tables or delete business records.
Unknown or incompatible databases are rejected without being stamped.
"""

import argparse
import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

from backend.heatshield_api.db import validate_current_schema

HEAD_REVISION = "head"
ROOT = Path(__file__).resolve().parents[1]


def adopt(path):
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise RuntimeError(f"The existing database does not exist: {path}")

    # A read-only connection guarantees that the preflight cannot create
    # database objects or alter data if the user selects the wrong file.
    with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as raw:
        if raw.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise RuntimeError("SQLite integrity_check failed; schema not stamped.")
        if raw.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise RuntimeError("Foreign key violations found; schema not stamped.")
        objects = raw.execute("SELECT type, name, sql FROM sqlite_schema").fetchall()
        if any(name == "alembic_version" for _kind, name, _sql in objects):
            raise RuntimeError("An Alembic version table already exists; do not restamp it.")

    engine = create_engine(URL.create("sqlite+pysqlite", database=str(path)), poolclass=NullPool)
    try:
        with engine.connect() as conn:
            validate_current_schema(conn, objects)
    finally:
        engine.dispose()

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["database_path"] = str(path)
    cfg.attributes["validated_stamp"] = True
    command.stamp(cfg, HEAD_REVISION)
    print("Registered the verified HeatShield schema at the latest Alembic revision.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="Existing Flask SQLite database path")
    options = parser.parse_args()
    adopt(options.database)


if __name__ == "__main__":
    main()
