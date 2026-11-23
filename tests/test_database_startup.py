"""Current metadata is the only supported Flask business schema."""

import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
from sqlalchemy import CheckConstraint, DDL, MetaData, create_engine, event, text
from sqlalchemy.engine import URL
from sqlalchemy.schema import DefaultClause

from backend.heatshield_api import create_app
from backend.heatshield_api.models import Base
from backend.heatshield_api.sqlite_integrity import (
    AUDIT_HISTORY_TRIGGERS, DUPLICATE_REVIEW_HISTORY_TRIGGERS,
)


def start(path):
    return create_app({'TESTING': True, 'DATABASE': str(path)})


def test_fresh_database_has_nullable_deletion_timestamp(db_path):
    start(db_path)
    with closing(sqlite3.connect(db_path)) as db:
        columns = {row[1]: row for row in db.execute('PRAGMA table_info(support_requests)')}
        assert columns['deleted_at'][2:4] == ('TEXT', 0)


@pytest.mark.parametrize('damage', [
    'DROP TABLE duplicate_reviews',
    'ALTER TABLE support_requests RENAME COLUMN phone_number TO contact',
    'DROP INDEX idx_bookings_one_active_per_request',
    'DROP TRIGGER audit_logs_no_update',
    'DROP TRIGGER audit_logs_no_delete',
    'DROP TRIGGER duplicate_reviews_no_update',
    'DROP TRIGGER duplicate_reviews_no_delete',
])
def test_incomplete_current_schema_fails_without_repair(db_path, damage):
    start(db_path)
    with closing(sqlite3.connect(db_path)) as db:
        db.execute(damage)
    before = db_path.read_bytes()
    with pytest.raises(RuntimeError, match='incompatible or incomplete'):
        start(db_path)
    assert db_path.read_bytes() == before


@pytest.mark.parametrize('marker', [0, 1, 2, 3, 999])
def test_current_schema_does_not_depend_on_old_version_markers(db_path, marker):
    start(db_path)
    with closing(sqlite3.connect(db_path)) as db:
        db.execute(f'PRAGMA user_version = {marker}')
    before = db_path.read_bytes()
    start(db_path)
    assert db_path.read_bytes() == before


@pytest.mark.parametrize('damage', [
    'nullability', 'default', 'check', 'foreign_key', 'unique_constraint',
    'partial_index', 'extra_column', 'extra_table', 'changed_trigger',
])
def test_incompatible_definitions_are_rejected_without_changes(db_path, damage):
    # Clone metadata to build deliberately incompatible temporary databases.
    # Production still has exactly one definition of the current schema.
    metadata = MetaData()
    for table in Base.metadata.sorted_tables:
        table.to_metadata(metadata)
    requests = metadata.tables['support_requests']
    if damage == 'nullability':
        requests.c.resident_name.nullable = True
    elif damage == 'default':
        requests.c.status.server_default = DefaultClause('OPEN')
    elif damage == 'check':
        requests.constraints.remove(next(
            item for item in requests.constraints
            if isinstance(item, CheckConstraint) and 'category IN' in str(item.sqltext)
        ))
    elif damage == 'foreign_key':
        bookings = metadata.tables['bookings']
        bookings.constraints.remove(next(iter(bookings.foreign_key_constraints)))
    elif damage == 'unique_constraint':
        from sqlalchemy import UniqueConstraint
        reviews = metadata.tables['duplicate_reviews']
        reviews.constraints.remove(next(item for item in reviews.constraints
                                        if isinstance(item, UniqueConstraint)))
    elif damage == 'partial_index':
        index = next(iter(metadata.tables['bookings'].indexes))
        index.dialect_options['sqlite']['where'] = text("status = 'cancelled'")

    for table_name, statements in [
        ('audit_logs', AUDIT_HISTORY_TRIGGERS),
        ('duplicate_reviews', DUPLICATE_REVIEW_HISTORY_TRIGGERS),
    ]:
        for statement in statements:
            event.listen(metadata.tables[table_name], 'after_create', DDL(statement))
    engine = create_engine(URL.create('sqlite+pysqlite', database=str(db_path)))
    try:
        metadata.create_all(engine)
    finally:
        engine.dispose()
    with closing(sqlite3.connect(db_path)) as db:
        if damage == 'extra_column':
            db.execute('ALTER TABLE cooling_centres ADD COLUMN unexpected TEXT')
        elif damage == 'extra_table':
            db.execute('CREATE TABLE unrelated (id INTEGER PRIMARY KEY)')
        elif damage == 'changed_trigger':
            db.execute('DROP TRIGGER audit_logs_no_update')
            db.execute('CREATE TRIGGER audit_logs_no_update BEFORE UPDATE ON audit_logs '
                       'BEGIN SELECT 1; END')
    before = db_path.read_bytes()
    with pytest.raises(RuntimeError, match='incompatible or incomplete'):
        start(db_path)
    assert db_path.read_bytes() == before


def test_internal_schema_remnants_are_not_an_empty_database(db_path):
    with closing(sqlite3.connect(db_path)) as db:
        db.execute('CREATE TABLE discarded (id INTEGER PRIMARY KEY AUTOINCREMENT)')
        db.execute('DROP TABLE discarded')
        assert db.execute('SELECT name FROM sqlite_schema').fetchall() == [('sqlite_sequence',)]
    before = db_path.read_bytes()
    with pytest.raises(RuntimeError, match='incompatible or incomplete'):
        start(db_path)
    assert db_path.read_bytes() == before


def test_schema_validation_survives_an_independent_python_process(db_path):
    start(db_path)
    before = db_path.read_bytes()
    result = subprocess.run([
        sys.executable, '-c',
        'import sys; from backend.heatshield_api import create_app; '
        'create_app({"TESTING": True, "DATABASE": sys.argv[1]})', str(db_path),
    ], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert db_path.read_bytes() == before


def test_authentication_database_is_rejected_without_changes(tmp_path):
    # A fictional separate authentication DB proves misconfiguration is safe.
    # The real Django development database is never opened by this test.
    path = tmp_path / 'django-auth.sqlite3'
    with closing(sqlite3.connect(path)) as db:
        db.execute('CREATE TABLE auth_user (id INTEGER PRIMARY KEY, username TEXT)')
        db.execute("INSERT INTO auth_user VALUES (1, 'fictional-staff')")
        db.commit()
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match='incompatible or incomplete'):
        start(path)
    assert path.read_bytes() == before
