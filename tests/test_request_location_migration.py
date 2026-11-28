"""Resident geography is optional, private and data-preserving at hs_0008."""

from contextlib import closing
import shutil
import sqlite3

from alembic import command
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from backend.heatshield_api import create_app
from backend.heatshield_api.models import SupportRequest
from opening_hours_migration_helpers import (
    TABLES,
    create_historical_database,
    migration_config,
    query,
    snapshot,
)
from scripts.stamp_current_schema import adopt


PREVIOUS, REVISION = "hs_0007", "hs_0008"
FIELDS = ["postcode", "latitude", "longitude"]


@pytest.fixture(scope="module")
def populated_predecessor(tmp_path_factory):
    path = create_historical_database(
        tmp_path_factory.mktemp("request_location") / "fictional_hs0007.sqlite3"
    )
    command.upgrade(migration_config(path), PREVIOUS)
    # Include a confirmed centre location and a closed emergency decision in
    # addition to the historical booking, duplicate-review, AI and audit fixtures.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA recursive_triggers=ON")
        db.execute(
            "UPDATE cooling_centres SET postcode='GIR 0AA',latitude=0,longitude=0,"
            "location_source='postcode',is_open=0,deleted_at='2026-11-28T12:00:00.000Z' WHERE id=73"
        )
        db.execute(
            "INSERT INTO emergency_flags(request_id,groups,raised_for_revision,raised_at,"
            "status,closed_by,closed_at,closed_for_revision,note) "
            "VALUES (3,'[\"confusion\"]',1,'2026-11-26T11:12:14.000Z','dismissed',"
            "'fictional-staff','2026-11-26T11:12:15.000Z',1,'Fictional review')"
        )
    return path


@pytest.fixture
def historical(populated_predecessor, tmp_path):
    return shutil.copyfile(populated_predecessor, tmp_path / "fictional.sqlite3")


def test_request_location_follows_centre_location_and_is_the_only_head(tmp_path):
    scripts = ScriptDirectory.from_config(migration_config(tmp_path / "unused.sqlite3"))
    assert scripts.get_heads() == [REVISION]
    assert scripts.get_revision(REVISION).down_revision == PREVIOUS


def test_populated_upgrade_preserves_every_nonlocation_value_and_storage_type(
    historical,
):
    before = snapshot(historical)
    assert all(before["data"][table] for table in (*TABLES, "emergency_flags"))
    roots = "SELECT type,name,rootpage FROM sqlite_schema ORDER BY 1,2"
    pages = query(historical, roots)
    command.upgrade(migration_config(historical), REVISION)
    after = snapshot(historical)
    assert after["data"].keys() == before["data"].keys()
    for table, old_rows in before["data"].items():
        if table == "support_requests":
            assert after["columns"][table] == before["columns"][table] + FIELDS
            assert (
                after["column_metadata"][table][:-3] == before["column_metadata"][table]
            )
            assert after["data"][table] == [
                (*row, None, None, None) for row in old_rows
            ]
            assert after["types"][table] == [
                (*row, "null", "null", "null") for row in before["types"][table]
            ]
        else:
            assert after["column_metadata"][table] == before["column_metadata"][table]
            assert after["types"][table] == before["types"][table]
            assert after["data"][table] == (
                [(REVISION,)] if table == "alembic_version" else old_rows
            )
    assert after["foreign_keys"] == before["foreign_keys"]
    assert after["user_version"] == before["user_version"]
    assert query(historical, roots) == pages
    excluded = ("table", "support_requests")
    assert {k: v for k, v in after["raw_schema"].items() if k != excluded} == {
        k: v for k, v in before["raw_schema"].items() if k != excluded
    }
    assert query(historical, "PRAGMA integrity_check") == [("ok",)]
    assert query(historical, "PRAGMA foreign_key_check") == []


@pytest.mark.parametrize(
    "stage", ["ADD COLUMN latitude", "ADD COLUMN longitude", "UPDATE alembic_version"]
)
def test_failed_migration_restores_exact_predecessor_bytes(historical, stage):
    before = historical.read_bytes()

    def inject(connection, cursor, sql, parameters, context, many):
        if stage in sql:
            assert connection.connection.driver_connection.in_transaction
            raise RuntimeError("Fictional interruption")

    event.listen(Engine, "after_cursor_execute", inject)
    try:
        with pytest.raises(RuntimeError, match="Fictional interruption"):
            command.upgrade(migration_config(historical), REVISION)
    finally:
        event.remove(Engine, "after_cursor_execute", inject)
    assert historical.read_bytes() == before


def test_historical_registration_head_orm_equivalence_and_startup(
    historical, app, db_path
):
    with closing(sqlite3.connect(historical)) as db, db:
        db.execute("DROP TABLE alembic_version")
    adopt(historical)
    assert query(historical, "SELECT version_num FROM alembic_version") == [(PREVIOUS,)]
    command.upgrade(migration_config(historical), REVISION)
    adopt(db_path)
    assert query(db_path, "SELECT version_num FROM alembic_version") == [(REVISION,)]
    assert snapshot(historical)["schema"] == snapshot(db_path)["schema"]
    before = historical.read_bytes()
    create_app({"TESTING": True, "DATABASE": str(historical)}).extensions[
        "heatshield_engine"
    ].dispose()
    assert historical.read_bytes() == before


def test_damaged_predecessor_is_refused_without_writes(historical):
    with closing(sqlite3.connect(historical)) as db, db:
        db.execute("DROP TRIGGER audit_logs_no_update")
    before = historical.read_bytes()
    with pytest.raises(
        RuntimeError, match="hs_0008 database validation failed: .*schema"
    ):
        command.upgrade(migration_config(historical), REVISION)
    assert historical.read_bytes() == before


def test_downgrade_refuses_to_discard_confirmed_resident_location(historical):
    config = migration_config(historical)
    command.upgrade(config, REVISION)
    with closing(sqlite3.connect(historical)) as db, db:
        db.execute(
            "UPDATE support_requests SET postcode='GIR 0AA',latitude=0,longitude=0 WHERE id=3"
        )
    before = historical.read_bytes()
    with pytest.raises(RuntimeError, match="downgrade"):
        command.downgrade(config, PREVIOUS)
    assert historical.read_bytes() == before


@pytest.mark.parametrize(
    ("postcode", "lat", "lon"),
    [
        (None, None, None),
        ("GIR 0AA", None, None),
        ("BL3 5AB", 0, 0),
        ("M1 1AA", -90, -180),
        ("M1 1AA", 90, 180),
    ],
)
def test_allowed_storage_states_preserve_values(
    authorised_client, db_path, make_request, postcode, lat, lon
):
    row = make_request()
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute(
            "UPDATE support_requests SET postcode=?,latitude=?,longitude=? WHERE id=?",
            (postcode, lat, lon, row["id"]),
        )
        assert db.execute(
            "SELECT postcode,latitude,longitude FROM support_requests"
        ).fetchone() == (postcode, lat, lon)


@pytest.mark.parametrize(
    ("postcode", "lat", "lon"),
    [
        (None, 0, 0),
        ("GIR 0AA", 0, None),
        ("GIR 0AA", None, 0),
        ("GIR 0AA", 91, 0),
        ("GIR 0AA", 0, -181),
        ("GIR 0AA", float("inf"), 0),
        ("GIR 0AA", "invalid", 0),
        ("GIR 0AA", 0, b"1"),
        ("gir 0aa", None, None),
        ("GIR 0AA\x00hidden", None, None),
        ("BL3  5AB", None, None),
        ("BL3 5IL", None, None),
        (b"GIR 0AA", None, None),
    ],
)
def test_invalid_stored_location_is_rejected_atomically(
    authorised_client, db_path, make_request, postcode, lat, lon
):
    row = make_request()
    before = snapshot(db_path)
    with closing(sqlite3.connect(db_path)) as db, db:
        with pytest.raises(sqlite3.IntegrityError, match="ck_support_requests_"):
            db.execute(
                "UPDATE support_requests SET postcode=?,latitude=?,longitude=? WHERE id=?",
                (postcode, lat, lon, row["id"]),
            )
    assert snapshot(db_path) == before


def test_legacy_request_serialisation_excludes_all_location_values():
    row = SupportRequest(postcode="GIR 0AA", latitude=0, longitude=0)
    assert set(row.as_dict()) == {
        "id",
        "resident_name",
        "phone_number",
        "town_city",
        "area",
        "category",
        "status",
        "priority",
        "created_at",
        "updated_at",
        "description",
        "description_revision",
    }
