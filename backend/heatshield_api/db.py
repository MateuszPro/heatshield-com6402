
# This module manages the Flask application's SQLite database.
# SQLAlchemy handles database connections and ORM sessions.
# Transactions keep related database operations consistent.
# Write transactions lock the database before validation,
# helping prevent conflicting bookings and updates.
# The current schema is checked when the application starts.
# Sessions are closed when the Flask context finishes.
# Alembic handles versioned schema upgrades separately from application startup.
# The application checks schema compatibility but does not apply migrations.




import re
from contextlib import contextmanager
from pathlib import Path

from flask import current_app, g
from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateIndex, CreateTable

from backend.audit_representation import audit_timestamp
from backend.report_metrics import unicode_casefold
from backend.sqlite_connections import configure_sqlite_writer

from .models import Base
from .sqlite_integrity import (
    AUDIT_HISTORY_TRIGGERS, DUPLICATE_REVIEW_HISTORY_TRIGGERS, EMERGENCY_FLAG_TRIGGERS,
)


def get_engine():
    """Return this application's engine; applications never share test databases."""
    return current_app.extensions['heatshield_engine']


def get_session():
    """Reuse one ORM session within a Flask context and close it at teardown."""
    if 'orm_session' not in g:
        g.orm_session = current_app.extensions['heatshield_session_factory']()
    return g.orm_session


@contextmanager
def transaction(session, *, write=True):
    """Own one transaction, acquiring SQLite's write lock before validation.

    Readers explicitly BEGIN too, so reports and duplicate listings see one
    consistent snapshot. Never silently commit or discard a caller's work.
    """
    if session.in_transaction():
        raise RuntimeError('Database operations require a free connection/session.')
    # A previous read may have cached entities in this context. Re-read their
    # state after obtaining the lock instead of validating a stale ORM object.
    session.expire_all()
    with session.begin():
        session.connection(execution_options={'heatshield_write': write})
        yield session


def close_db(_error=None):
    """Close the database connection when the Flask context ends."""

    session = g.pop('orm_session', None)
    if session is not None:
        # Session.close rolls back unfinished work and returns its connection.
        session.close()


def normalise_schema_sql(statement):
    """Ignore DDL formatting, preserving exact quoted identifiers and literals.

    Only schemas defined by the current metadata are supported. This deliberately
    conservative comparison may reject equivalent hand-written SQL; it cannot
    mistake changed constraints or trigger bodies for a compatible schema.
    """
    tokens = re.findall(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|[^\s]", statement)
    return ''.join(token if token.startswith(("'", '"')) else token.casefold()
                   for token in tokens).rstrip(';')


def validate_current_schema(connection, objects):
    """Compare stored DDL with compiled metadata, without creating or repairing it."""
    expected = {}
    for table in Base.metadata.sorted_tables:
        expected['table', table.name] = str(CreateTable(table).compile(dialect=connection.dialect))
        for index in table.indexes:
            expected['index', index.name] = str(CreateIndex(index).compile(dialect=connection.dialect))
    for statement in (AUDIT_HISTORY_TRIGGERS + DUPLICATE_REVIEW_HISTORY_TRIGGERS
                      + EMERGENCY_FLAG_TRIGGERS):
        # Each shared statement begins CREATE TRIGGER followed by its fixed name.
        expected['trigger', statement.split()[2]] = statement

    # Alembic's revision table is migration metadata, not a business entity.
    # Accept only its standard single-column primary-key structure.
    if any(kind == 'table' and name == 'alembic_version' for kind, name, _sql in objects):
        version_columns = connection.exec_driver_sql(
            'PRAGMA table_info(alembic_version)'
        ).all()
        if (len(version_columns) != 1 or version_columns[0][1].lower() != 'version_num'
                or version_columns[0][2].upper() != 'VARCHAR(32)'
                or version_columns[0][3] != 1 or version_columns[0][5] != 1):
            raise RuntimeError('The Alembic version table is invalid.')

    actual = {(kind, name): sql for kind, name, sql in objects
              if not name.startswith('sqlite_') and name != 'alembic_version'}
    differing = sorted(
        name for kind, name in expected.keys() | actual.keys()
        if (kind, name) not in expected or (kind, name) not in actual
        or normalise_schema_sql(expected[kind, name]) != normalise_schema_sql(actual[kind, name])
    )
    if differing:
        raise RuntimeError(
            'The Flask business database schema is incompatible or incomplete '
            f"({', '.join(differing)}). Existing data has not been changed. "
            'Follow the documented legacy migration or verified registration procedure; '
            'application startup does not apply schema upgrades.'
        )


def initialise_database(connection):
    """Create an empty database or validate the current schema under a write lock."""
    if connection.in_transaction():
        raise RuntimeError("Database initialisation requires a free connection.")

    with connection.execution_options(heatshield_write=True).begin():
        objects = connection.exec_driver_sql(
            'SELECT type, name, sql FROM sqlite_schema'
        ).all()

        if not objects:
            # Only a genuinely empty database is created from current metadata.
            # Table DDL events install the immutable-history protections.
            Base.metadata.create_all(connection)
        else:
            # Even internal schema remnants mean this is not a new database.
            # Complete current databases need no DDL or schema-marker writes.
            validate_current_schema(connection, objects)


def init_db(app):
    """Configure the engine, initialise its schema and register session cleanup."""
    # Get the SQLite database location.
    database_path = Path(app.config["DATABASE"])
    # Create the database folder if it does not exist.
    database_path.parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(
        URL.create('sqlite+pysqlite', database=str(database_path.resolve())),
        connect_args={'timeout': 5, 'check_same_thread': False},
        poolclass=NullPool,
    )

    @event.listens_for(engine, 'connect')
    def configure_connection(connection, _record):
        # Disable sqlite3's implicit BEGIN: SQLAlchemy controls every boundary.
        connection.isolation_level = None
        configure_sqlite_writer(connection)
        connection.create_function(
            'heatshield_casefold', 1, unicode_casefold, deterministic=True,
        )
        # The audit reader supplies bounded bytes to handle legacy invalid UTF-8.
        connection.create_function(
            'heatshield_audit_timestamp', 1,
            lambda raw: audit_timestamp(raw.decode('ascii', 'replace')) if isinstance(raw, bytes) else None,
            deterministic=True,
        )

    @event.listens_for(engine, 'begin')
    def begin_transaction(connection):
        statement = ('BEGIN IMMEDIATE' if connection.get_execution_options().get(
            'heatshield_write', False,
        ) else 'BEGIN')
        connection.exec_driver_sql(statement)

    try:
        with engine.connect() as connection:
            initialise_database(connection)
    except Exception:
        engine.dispose()
        raise

    app.extensions['heatshield_engine'] = engine
    app.extensions['heatshield_session_factory'] = sessionmaker(
        bind=engine, expire_on_commit=False, autoflush=False,
    )

    # Register automatic connection cleanup.
    app.teardown_appcontext(close_db)
