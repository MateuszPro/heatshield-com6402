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
HEAD = "hs_0002"  # US08b: AI suggestions table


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
        'revision="hs_0099"\ndown_revision="hs_0002"\n'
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

    command.upgrade(config, "head")

    assert values(path, "SELECT version_num FROM alembic_version") == [(HEAD,)]
    assert values(path, "SELECT name,capacity FROM cooling_centres") == [("Fictional Centre", 7)]
    assert values(path, "SELECT count(*) FROM ai_suggestions") == [(0,)]
    # The application validates the upgraded schema against the current models.
    app = create_app({"TESTING": True, "DATABASE": str(path)})
    app.extensions["heatshield_engine"].dispose()


def test_pre_us08b_database_is_registered_at_baseline_then_upgraded(tmp_path):
    """A five-table database created by the app before US08b keeps its records.

    It has no alembic_version table. The stamp command must register it at the
    baseline (not at head, which would wrongly claim ai_suggestions exists), and
    upgrade head must then add only the US08b table.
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
