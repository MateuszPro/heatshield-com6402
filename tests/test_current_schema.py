"""Inspect and exercise the actual SQLite schema created by ORM metadata."""

import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event, Lock, local

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, URL
from sqlalchemy.pool import NullPool

from backend.heatshield_api import create_app
from backend.heatshield_api.models import Base


def start(path):
    return create_app({'TESTING': True, 'DATABASE': str(path)})


def schema(path):
    """Compare actual canonical SQLite DDL, including every index and trigger."""
    with closing(sqlite3.connect(path)) as db:
        objects = db.execute(
            'SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name'
        ).fetchall()
    # Both creation paths use the same canonical metadata. Exact stored SQL is
    # sufficient here; parsing or treating hand-written DDL as equivalent is not.
    return {
        'tables': {name: sql for kind, name, _table, sql in objects
                   if kind == 'table' and not name.startswith('sqlite_')},
        'objects': objects,
    }


@pytest.mark.parametrize('existing_file', [False, True])
def test_empty_database_uses_current_metadata(tmp_path, monkeypatch, existing_file):
    path = tmp_path / 'empty.sqlite3'
    if existing_file:
        path.touch()
    original = Base.metadata.create_all
    calls = []

    def record(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(Base.metadata, 'create_all', record)
    start(path)
    assert calls == [True]
    assert set(schema(path)['tables']) == set(Base.metadata.tables)


def test_fresh_creation_failure_rolls_back_all_schema_objects(tmp_path):
    path = tmp_path / 'failed.sqlite3'

    def fail_after_tables(_metadata, _connection, **_kwargs):
        raise RuntimeError('deliberate fresh creation failure')

    event.listen(Base.metadata, 'after_create', fail_after_tables)
    try:
        with pytest.raises(RuntimeError, match='deliberate fresh creation failure'):
            start(path)
    finally:
        event.remove(Base.metadata, 'after_create', fail_after_tables)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT name FROM sqlite_master').fetchall() == []
    # A retry succeeds after the failure is removed.
    start(path)
    assert set(schema(path)['tables']) == set(Base.metadata.tables)


def test_current_schema_startup_is_a_no_op(tmp_path, monkeypatch):
    path = tmp_path / 'current.sqlite3'
    start(path)
    before = path.read_bytes()

    def forbidden(*_args, **_kwargs):
        pytest.fail('Current databases must not be created again.')

    monkeypatch.setattr(Base.metadata, 'create_all', forbidden)
    start(path)
    assert hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(before).digest()


def test_concurrent_fresh_startup_classifies_after_acquiring_the_write_lock(tmp_path):
    path = tmp_path / 'simultaneous.sqlite3'
    first_locked, second_attempted = Event(), Event()
    state, guard = local(), Lock()
    connection_ids, created_by = set(), []

    def before_execute(connection, _cursor, statement, _parameters, _context, _many):
        if statement != 'BEGIN IMMEDIATE':
            return
        with guard:
            connection_ids.add(id(connection.connection.driver_connection))
        if state.position == 1:
            assert first_locked.wait(timeout=10)
            second_attempted.set()

    def after_execute(_connection, _cursor, statement, _parameters, _context, _many):
        if statement == 'BEGIN IMMEDIATE' and state.position == 0:
            first_locked.set()
            assert second_attempted.wait(timeout=10)

    def record_creation(_metadata, _connection, **_kwargs):
        created_by.append(state.position)

    def initialise(position):
        state.position = position
        application = start(path)
        application.extensions['heatshield_engine'].dispose()

    event.listen(Engine, 'before_cursor_execute', before_execute)
    event.listen(Engine, 'after_cursor_execute', after_execute)
    event.listen(Base.metadata, 'after_create', record_creation)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(initialise, 0)
            second = pool.submit(initialise, 1)
            first.result(timeout=15)
            second.result(timeout=15)
    finally:
        event.remove(Engine, 'before_cursor_execute', before_execute)
        event.remove(Engine, 'after_cursor_execute', after_execute)
        event.remove(Base.metadata, 'after_create', record_creation)
    assert len(connection_ids) == 2
    assert created_by == [0]
    assert set(schema(path)['tables']) == set(Base.metadata.tables)


@pytest.fixture
def protected_database(tmp_path):
    path = tmp_path / 'protected.sqlite3'
    start(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute('PRAGMA foreign_keys = ON')
        db.executemany(
            'INSERT INTO support_requests (id, resident_name, phone_number, town_city, area, '
            'category, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            [(identifier, 'Fictional Resident', '07700 900123', 'Bolton', 'Test District',
              'cooling_space', '2026-11-23T12:00:00Z', '2026-11-23T12:00:00Z')
             for identifier in (1, 2)],
        )
        db.execute("INSERT INTO cooling_centres (id,name,capacity) VALUES (1,'Fictional Hall',2)")
        db.execute("INSERT INTO bookings (id,request_id,centre_id,created_at,updated_at) VALUES (1,1,1,'x','x')")
        db.execute("INSERT INTO audit_logs (id,action,entity_type,entity_id,staff_user_id,created_at) "
                   "VALUES (1,'booking.created','booking',1,'fictional-staff','x')")
        db.execute("INSERT INTO duplicate_reviews (id,request_id_low,request_id_high,version_low,version_high,"
                   "decision,staff_user_id,created_at) VALUES (1,1,2,'v1','v1','accepted','fictional-staff','x')")
        db.commit()
        yield db


@pytest.mark.parametrize('statement,parameters', [
    ("UPDATE audit_logs SET staff_user_id='changed' WHERE id=1", ()),
    ('DELETE FROM audit_logs WHERE id=1', ()),
    ("UPDATE duplicate_reviews SET decision='rejected' WHERE id=1", ()),
    ('DELETE FROM duplicate_reviews WHERE id=1', ()),
    ("INSERT INTO bookings (request_id,centre_id,created_at,updated_at) VALUES (1,1,'x','x')", ()),
    ("INSERT INTO bookings (request_id,centre_id,created_at,updated_at) VALUES (2,999,'x','x')", ()),
    ("INSERT INTO bookings (request_id,centre_id,created_at,updated_at) VALUES (999,1,'x','x')", ()),
    ("UPDATE support_requests SET category='invalid' WHERE id=1", ()),
    ('UPDATE cooling_centres SET capacity=-1 WHERE id=1', ()),
    ("UPDATE bookings SET status='invalid' WHERE id=1", ()),
    ('UPDATE cooling_centres SET is_open=2 WHERE id=1', ()),
    ('UPDATE bookings SET needs_reassignment=2 WHERE id=1', ()),
    ('UPDATE support_requests SET description=? WHERE id=1', ('x' * 2001,)),
    ('UPDATE support_requests SET description=? WHERE id=1', ('invalid\x00text',)),
    ('UPDATE cooling_centres SET area=? WHERE id=1', ('x' * 101,)),
    ('UPDATE cooling_centres SET area=? WHERE id=1', ('fictional\x00area',)),
    ("UPDATE cooling_centres SET opens_at_minutes=1440,closes_at_minutes=1080 WHERE id=1", ()),
    ("UPDATE cooling_centres SET opens_at_minutes=540.5,closes_at_minutes=1080 WHERE id=1", ()),
    ("UPDATE cooling_centres SET opens_at_minutes=540,closes_at_minutes=1500 WHERE id=1", ()),
    ("UPDATE cooling_centres SET opens_at_minutes='9:00',closes_at_minutes=1080 WHERE id=1", ()),
    ("INSERT INTO duplicate_reviews (request_id_low,request_id_high,version_low,version_high,decision,"
     "staff_user_id,created_at) VALUES (1,2,'v1','v1','accepted','fictional-staff','x')", ()),
])
def test_current_schema_rejects_invalid_writes(protected_database, statement, parameters):
    db = protected_database
    tables = sorted(Base.metadata.tables)
    before = {table: db.execute(f'SELECT * FROM {table} ORDER BY id').fetchall() for table in tables}
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(statement, parameters)
    db.rollback()
    assert {table: db.execute(f'SELECT * FROM {table} ORDER BY id').fetchall() for table in tables} == before


def test_rowid_defaults_and_partial_unique_index(protected_database):
    db = protected_database
    # Explicit NULL rowid means allocate an ID; it never becomes a stored NULL.
    centre = db.execute("INSERT INTO cooling_centres (id,name,capacity) VALUES (NULL,'Fictional New Hall',1)").lastrowid
    assert centre > 1
    assert db.execute(
        'SELECT is_open,area,opens_at_minutes,closes_at_minutes FROM cooling_centres WHERE id=?',
        (centre,),
    ).fetchone() == (1, None, None, None)
    # Cancelled history does not conflict with an active booking for the request.
    db.execute("INSERT INTO bookings (request_id,centre_id,status,created_at,updated_at) VALUES (1,1,'cancelled','x','x')")
    assert db.execute('SELECT count(*) FROM bookings WHERE request_id=1').fetchone()[0] == 2
    db.commit()
    with pytest.raises(sqlite3.IntegrityError):
        db.execute('UPDATE cooling_centres SET id=NULL WHERE id=?', (centre,))
    db.rollback()
    assert db.execute('SELECT id FROM cooling_centres WHERE id=?', (centre,)).fetchone() == (centre,)


def test_metadata_alone_reproduces_the_application_schema(tmp_path):
    metadata_path, app_path = tmp_path / 'metadata.sqlite3', tmp_path / 'app.sqlite3'
    engine = create_engine(URL.create('sqlite+pysqlite', database=str(metadata_path)), poolclass=NullPool)
    try:
        with engine.begin() as connection:
            Base.metadata.create_all(connection)
    finally:
        engine.dispose()
    start(app_path)
    assert schema(metadata_path) == schema(app_path)
    # Direct metadata creation must also pass subsequent application validation.
    before = metadata_path.read_bytes()
    start(metadata_path)
    assert metadata_path.read_bytes() == before


def test_all_models_and_columns_are_created(protected_database):
    assert set(Base.metadata.tables) == {
        'support_requests', 'cooling_centres', 'bookings', 'audit_logs', 'duplicate_reviews',
        'ai_suggestions', 'emergency_flags',
    }
    for table in Base.metadata.sorted_tables:
        columns = protected_database.execute(f'PRAGMA table_info("{table.name}")').fetchall()
        assert [row[1] for row in columns] == [column.name for column in table.columns]
        assert sum(bool(row[5]) for row in columns) == 1
    assert protected_database.execute('PRAGMA integrity_check').fetchone() == ('ok',)
    assert protected_database.execute('PRAGMA foreign_key_check').fetchall() == []


def test_each_application_connection_enforces_foreign_keys(app):
    from backend.heatshield_api.db import get_engine
    with app.app_context():
        with get_engine().connect() as first, get_engine().connect() as second:
            assert first.connection.driver_connection is not second.connection.driver_connection
            assert first.exec_driver_sql('PRAGMA foreign_keys').scalar_one() == 1
            assert second.exec_driver_sql('PRAGMA foreign_keys').scalar_one() == 1
