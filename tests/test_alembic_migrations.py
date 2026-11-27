"""Verify Alembic migrations with isolated fictional SQLite databases.

Tests check initial schema creation, safe baseline registration and rejection
of incompatible databases. A future-column test confirms existing records
survive an upgrade. These tests never change the local development database.
"""

import shutil
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from backend.heatshield_api import create_app
from backend.heatshield_api.db import get_engine
from scripts.stamp_current_schema import adopt

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BASELINE = "hs_0001"
AI_REVISION = "hs_0002"
HEAD = "hs_0003"  # Phase 1: capacity and request-choice storage constraints.


def migration_config(path, directory=None):
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.attributes["database_path"] = str(path)
    if directory:
        config.set_main_option("script_location", str(directory))
    return config


def values(path, query):
    with sqlite3.connect(path) as connection:
        return connection.execute(query).fetchall()


def test_alembic_initialises_empty_business_database(tmp_path):
    path = tmp_path / "fresh.sqlite3"
    command.upgrade(migration_config(path), "head")
    assert values(path, "SELECT version_num FROM alembic_version") == [(HEAD,)]
    app = create_app({"TESTING": True, "DATABASE": str(path)})
    with app.app_context():
        with get_engine().connect() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    app.extensions["heatshield_engine"].dispose()


def test_current_orm_database_is_stamped_without_data_changes(tmp_path):
    path = tmp_path / "current.sqlite3"
    app = create_app({"TESTING": True, "DATABASE": str(path)})
    app.extensions["heatshield_engine"].dispose()
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO cooling_centres (name,capacity) VALUES ('Fictional Centre', 7)")
        connection.commit()
    before = values(path, "SELECT name,capacity FROM cooling_centres")
    adopt(path)
    # A database created from the current models already has every table, so it
    # is registered at the latest revision, not at the baseline.
    assert values(path, "SELECT version_num FROM alembic_version") == [(HEAD,)]
    assert values(path, "SELECT name,capacity FROM cooling_centres") == before
    app = create_app({"TESTING": True, "DATABASE": str(path)})
    app.extensions["heatshield_engine"].dispose()


def test_unknown_existing_schema_is_never_stamped(tmp_path):
    path = tmp_path / "unknown.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE django_auth (id INTEGER PRIMARY KEY)")
    with pytest.raises(RuntimeError, match="incompatible|incomplete"):
        adopt(path)
    assert values(path, "SELECT name FROM sqlite_schema WHERE name='alembic_version'") == []


def test_unversioned_populated_database_requires_verified_stamp(tmp_path):
    path = tmp_path / "not_stamped.sqlite3"
    app = create_app({"TESTING": True, "DATABASE": str(path)})
    app.extensions["heatshield_engine"].dispose()
    with pytest.raises(RuntimeError, match="unversioned"):
        command.upgrade(migration_config(path), "head")
    assert values(path, "SELECT name FROM sqlite_schema WHERE name='alembic_version'") == []


def test_future_nullable_column_upgrade_preserves_existing_data(tmp_path):
    """Simulate a future migration in a temporary copy, not real schema history."""
    path = tmp_path / "future.sqlite3"
    migration_dir = tmp_path / "migration_fixture"
    shutil.copytree(PROJECT_ROOT / "db_migrations", migration_dir)
    (migration_dir / "versions" / "hs_0099_example.py").write_text(
        'from alembic import op\nimport sqlalchemy as sa\n'
        f'revision="hs_0099"\ndown_revision="{HEAD}"\n'
        'branch_labels=None\ndepends_on=None\n'
        'def upgrade():\n'
        '    with op.batch_alter_table("cooling_centres") as batch:\n'
        '        batch.add_column(sa.Column("example_notes", sa.Text(), nullable=True))\n'
        'def downgrade():\n'
        '    with op.batch_alter_table("cooling_centres") as batch:\n'
        '        batch.drop_column("example_notes")\n', encoding="utf-8"
    )
    config = migration_config(path, migration_dir)
    command.upgrade(config, BASELINE)
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO cooling_centres (name,capacity) VALUES ('Fictional Centre', 7)")
        connection.commit()
    command.upgrade(config, "head")
    assert values(path, "SELECT name,capacity,example_notes FROM cooling_centres") == [
        ("Fictional Centre", 7, None)
    ]
    assert values(path, "SELECT version_num FROM alembic_version") == [("hs_0099",)]


def test_ai_suggestions_migration_keeps_existing_data_and_matches_the_models(tmp_path):
    """Upgrading a baseline database adds the US08b table without touching records."""
    path = tmp_path / "baseline.sqlite3"
    config = migration_config(path)
    command.upgrade(config, BASELINE)
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO cooling_centres (name,capacity) VALUES ('Fictional Centre', 7)")
        connection.commit()

    command.upgrade(config, AI_REVISION)

    assert values(path, "SELECT version_num FROM alembic_version") == [(AI_REVISION,)]
    assert values(path, "SELECT name,capacity FROM cooling_centres") == [("Fictional Centre", 7)]
    assert values(path, "SELECT count(*) FROM ai_suggestions") == [(0,)]
    # Historical US08b remains reproducible; only the subsequent upgrade must
    # match today's models and their stricter request/capacity constraints.
    command.upgrade(config, "head")
    assert values(path, "SELECT version_num FROM alembic_version") == [(HEAD,)]
    assert values(path, "SELECT name,capacity FROM cooling_centres") == [("Fictional Centre", 7)]
    app = create_app({"TESTING": True, "DATABASE": str(path)})
    app.extensions["heatshield_engine"].dispose()


def test_pre_us08b_database_is_registered_at_baseline_then_upgraded(tmp_path):
    """A five-table database created by the app before US08b keeps its records.

    It has no alembic_version table. The stamp command must register it at the
    baseline (not at head, which would wrongly claim ai_suggestions exists), and
    upgrading must then add US08b and apply later constraints without data loss.
    """
    path = tmp_path / "pre_us08b.sqlite3"
    command.upgrade(migration_config(path), BASELINE)
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE alembic_version")
        connection.execute("INSERT INTO cooling_centres (name,capacity) VALUES ('Fictional Centre', 7)")
        connection.commit()

    adopt(path)

    assert values(path, "SELECT version_num FROM alembic_version") == [(BASELINE,)]
    assert values(path, "SELECT name FROM sqlite_schema WHERE name='ai_suggestions'") == []
    command.upgrade(migration_config(path), "head")
    assert values(path, "SELECT version_num FROM alembic_version") == [(HEAD,)]
    assert values(path, "SELECT name,capacity FROM cooling_centres") == [("Fictional Centre", 7)]
    app = create_app({"TESTING": True, "DATABASE": str(path)})
    app.extensions["heatshield_engine"].dispose()


def test_stamp_rejects_a_schema_that_is_neither_baseline_nor_current(tmp_path):
    path = tmp_path / "unknown.sqlite3"
    command.upgrade(migration_config(path), BASELINE)
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE alembic_version")
        connection.execute("CREATE TABLE fictional_extra (id INTEGER PRIMARY KEY)")
        connection.commit()
    with pytest.raises(RuntimeError):
        adopt(path)
    assert values(path, "SELECT name FROM sqlite_schema WHERE name='alembic_version'") == []


def test_pre_integrity_database_is_registered_at_historical_revision_then_upgraded(tmp_path):
    """An unversioned six-table database must receive hs_0002, not the new head."""
    path = tmp_path / "pre_integrity.sqlite3"
    config = migration_config(path)
    command.upgrade(config, AI_REVISION)
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE alembic_version")
        connection.execute("INSERT INTO cooling_centres (id,name,capacity) VALUES (7,'Fictional Hall',10)")
        connection.execute(
            "INSERT INTO support_requests "
            "(id,resident_name,phone_number,town_city,area,category,created_at,updated_at) "
            "VALUES (11,'Fictional Resident','07700 900123','Bolton','Centre','cooling_space',"
            "'2026-11-27T12:00:00Z','2026-11-27T12:00:00Z')"
        )
        connection.execute(
            "INSERT INTO ai_suggestions "
            "(id,request_id,source,summary,reason,support_option,missing_information,"
            "created_at,created_by,request_updated_at) VALUES "
            "(5,11,'test_fixture','Fictional summary','Fictional reason','Staff to review','[]',"
            "'2026-11-27T12:00:00Z','fictional-staff','2026-11-27T12:00:00Z')"
        )
        connection.execute("UPDATE sqlite_sequence SET seq=50 WHERE name='support_requests'")
        connection.commit()
    tables = ("support_requests", "cooling_centres", "ai_suggestions", "sqlite_sequence")
    before = {table: values(path, f"SELECT * FROM {table}") for table in tables}
    old_schema = values(path, "SELECT type,name,sql FROM sqlite_schema ORDER BY type,name")

    adopt(path)

    assert values(path, "SELECT version_num FROM alembic_version") == [(AI_REVISION,)]
    assert {table: values(path, f"SELECT * FROM {table}") for table in tables} == before
    assert values(
        path, "SELECT type,name,sql FROM sqlite_schema "
        "WHERE tbl_name != 'alembic_version' ORDER BY type,name",
    ) == old_schema

    command.upgrade(config, "head")

    assert values(path, "SELECT version_num FROM alembic_version") == [(HEAD,)]
    assert {table: values(path, f"SELECT * FROM {table}") for table in tables} == before
    app = create_app({"TESTING": True, "DATABASE": str(path)})
    app.extensions["heatshield_engine"].dispose()


@pytest.mark.parametrize("damage", [
    "CREATE TABLE fictional_extra (id INTEGER PRIMARY KEY)",
    "DROP INDEX idx_ai_suggestions_request",
    "DROP TRIGGER audit_logs_no_delete",
])
def test_changed_historical_schema_is_rejected_without_registration(tmp_path, damage):
    path = tmp_path / "unknown_historical.sqlite3"
    command.upgrade(migration_config(path), AI_REVISION)
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE alembic_version")
        connection.execute(damage)
        connection.commit()
    before = path.read_bytes()

    with pytest.raises(RuntimeError, match="incompatible|incomplete"):
        adopt(path)

    assert path.read_bytes() == before
    assert values(path, "SELECT name FROM sqlite_schema WHERE name='alembic_version'") == []


def test_registration_rechecks_schema_under_the_stamp_transaction(tmp_path, monkeypatch):
    path = tmp_path / "changed_during_registration.sqlite3"
    command.upgrade(migration_config(path), AI_REVISION)
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE alembic_version")
    original_stamp = command.stamp
    changed = []

    def change_before_stamp(config, revision):
        with sqlite3.connect(path) as connection:
            connection.execute("CREATE TABLE fictional_concurrent_change (id INTEGER PRIMARY KEY)")
        changed.append(path.read_bytes())
        return original_stamp(config, revision)

    monkeypatch.setattr(command, "stamp", change_before_stamp)

    with pytest.raises(RuntimeError, match="schema changed during registration"):
        adopt(path)

    assert len(changed) == 1
    assert path.read_bytes() == changed[0]
    assert values(path, "SELECT name FROM sqlite_schema WHERE name='alembic_version'") == []
