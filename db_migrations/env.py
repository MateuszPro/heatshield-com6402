"""Configure Alembic migrations for the Flask business database.

This connects Alembic to the SQLAlchemy models and the selected SQLite file.
It uses a write transaction and protects unversioned databases from unsafe
upgrades. Django authentication has its own separate migration system.
"""

import os
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

from backend.heatshield_api.models import Base
from backend.sqlite_connections import configure_sqlite_writer

config = context.config
target_metadata = Base.metadata


def database_path():
    """Resolve the selected database without initialising the Flask schema."""
    override = config.attributes.get("database_path") or context.get_x_argument(
        as_dictionary=True
    ).get("db") or os.getenv("HEATSHIELD_MIGRATION_DB")
    if override:
        selected = Path(override).expanduser().resolve()
    else:
        from flask import Flask
        selected = Path(Flask("backend.heatshield_api").instance_path) / "heatshield.sqlite3"
    return selected


def run_migrations_offline():
    raise RuntimeError("SQLite migrations require a live database and safety checks; --sql is unsupported.")


def run_migrations_online():
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        URL.create("sqlite+pysqlite", database=str(path)),
        connect_args={"timeout": 5}, poolclass=NullPool,
    )

    @event.listens_for(engine, "connect")
    def configure_sqlite(connection, _record):
        connection.isolation_level = None
        configure_sqlite_writer(connection)

    @event.listens_for(engine, "begin")
    def begin_sqlite_transaction(connection):
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    try:
        with engine.connect() as connection:
            # Never interpret an existing, unversioned populated database as
            # an empty one. It must first be migrated from the recognised legacy
            # schema or validated and registered as the current baseline.
            existing = connection.exec_driver_sql(
                "SELECT type, name FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"
            ).all()
            connection.rollback()  # End the schema-inspection read transaction.
            if (existing and not config.attributes.get("validated_stamp")
                    and not any(kind == "table" and name == "alembic_version"
                                for kind, name in existing)):
                raise RuntimeError(
                    "An unversioned database already exists. Do not run upgrade: "
                    "use python -m scripts.migrate_legacy_database for legacy version 2, "
                    "or python -m scripts.stamp_current_schema to validate and register "
                    "an existing current SQLAlchemy schema. See README.md."
                )
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                render_as_batch=True,
                compare_type=True,
                compare_server_default=True,
                transactional_ddl=True,
            )
            with context.begin_transaction():
                # Registration must revalidate after acquiring the write lock;
                # its earlier read-only inspection cannot prevent a later writer.
                validate_registration = config.attributes.get("validate_registration")
                if validate_registration is not None:
                    validate_registration(connection)
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
