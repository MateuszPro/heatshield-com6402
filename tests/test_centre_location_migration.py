"""Exercise the location upgrade, its storage constraints and complete rollback."""

from contextlib import closing
import sqlite3
import string

from alembic import command
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine

from backend.centre_location import canonical_postcode
from backend.heatshield_api import create_app
from opening_hours_migration_helpers import (
    TABLES,
    create_historical_database,
    migration_config,
    query,
    snapshot,
)
from scripts.stamp_current_schema import adopt

PREVIOUS, REVISION = "hs_0006", "hs_0007"
FIELDS = ("address", "postcode", "latitude", "longitude", "location_source")
STAMP = "2026-11-28T12:00:00.000Z"


@pytest.fixture
def archival_database(tmp_path):
    path = create_historical_database(tmp_path / "fictional-location.sqlite3")
    command.upgrade(migration_config(path), PREVIOUS)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA recursive_triggers=ON")
        db.execute(
            "UPDATE cooling_centres SET is_open=0,deleted_at=? WHERE id=73", (STAMP,)
        )
        db.execute("UPDATE support_requests SET description_revision=3 WHERE id=3")
        db.execute(
            "INSERT INTO emergency_flags(request_id,groups,raised_for_revision,raised_at,status,closed_by,closed_at,closed_for_revision,note) VALUES (3,?,2,?,'escalated','fictional-staff',?,3,'Fictional closure note')",
            ('["confusion"]', STAMP, STAMP),
        )
    return path


def test_centre_location_follows_archival_and_precedes_request_location(tmp_path):
    scripts = ScriptDirectory.from_config(migration_config(tmp_path / "unused.sqlite3"))
    assert scripts.get_revision("hs_0008").down_revision == REVISION
    assert scripts.get_revision(REVISION).down_revision == PREVIOUS


def test_populated_upgrade_preserves_archival_emergency_and_all_other_history(
    archival_database,
):
    path = archival_database
    before = snapshot(path)
    assert all(before["data"][table] for table in (*TABLES, "emergency_flags"))
    assert query(path, "SELECT name,seq FROM sqlite_sequence") == [
        ("support_requests", 999)
    ]
    roots = query(path, "SELECT type,name,rootpage FROM sqlite_schema ORDER BY 1,2")
    command.upgrade(migration_config(path), REVISION)
    after = snapshot(path)
    assert after["data"].keys() == before["data"].keys()
    assert after["foreign_keys"] == before["foreign_keys"]
    assert after["user_version"] == before["user_version"]
    assert roots == query(
        path, "SELECT type,name,rootpage FROM sqlite_schema ORDER BY 1,2"
    )
    for table, rows in before["data"].items():
        if table == "cooling_centres":
            assert after["columns"][table] == before["columns"][table] + list(FIELDS)
            assert (
                after["column_metadata"][table][:-5] == before["column_metadata"][table]
            )
            assert after["data"][table] == [(*row, *([None] * 5)) for row in rows]
            assert after["types"][table] == [
                (*row, *(["null"] * 5)) for row in before["types"][table]
            ]
        else:
            assert after["column_metadata"][table] == before["column_metadata"][table]
            assert after["types"][table] == before["types"][table]
            assert after["data"][table] == (
                [(REVISION,)] if table == "alembic_version" else rows
            )
    excluded = ("table", "cooling_centres")
    assert {k: v for k, v in after["raw_schema"].items() if k != excluded} == {
        k: v for k, v in before["raw_schema"].items() if k != excluded
    }
    assert query(path, "PRAGMA integrity_check") == [("ok",)]
    assert not query(path, "PRAGMA foreign_key_check")


@pytest.mark.parametrize("stage", ["longitude REAL", "UPDATE alembic_version"])
def test_failed_location_upgrade_restores_original_file(archival_database, stage):
    path = archival_database
    before = path.read_bytes()

    def inject(connection, cursor, sql, params, context, many):
        if stage in sql:
            assert connection.connection.driver_connection.in_transaction
            raise RuntimeError("Fictional injected migration failure")

    event.listen(Engine, "after_cursor_execute", inject)
    try:
        with pytest.raises(RuntimeError, match="Fictional injected"):
            command.upgrade(migration_config(path), REVISION)
    finally:
        event.remove(Engine, "after_cursor_execute", inject)
    assert path.read_bytes() == before


def test_location_registration_and_schema_equivalence(archival_database, app, db_path):
    path = archival_database
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE alembic_version")
    adopt(path)
    assert query(path, "SELECT version_num FROM alembic_version") == [(PREVIOUS,)]
    command.upgrade(migration_config(path), REVISION)
    assert query(path, "SELECT version_num FROM alembic_version") == [(REVISION,)]
    command.upgrade(migration_config(path), "head")
    adopt(db_path)
    head = ScriptDirectory.from_config(migration_config(path)).get_current_head()
    assert query(db_path, "SELECT version_num FROM alembic_version") == [(head,)]
    assert snapshot(path)["schema"] == snapshot(db_path)["schema"]
    before = path.read_bytes()
    create_app({"TESTING": True, "DATABASE": str(path)}).extensions[
        "heatshield_engine"
    ].dispose()
    assert path.read_bytes() == before


def test_damaged_predecessor_is_refused(archival_database):
    path = archival_database
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER emergency_flags_closed_are_final")
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="schema"):
        command.upgrade(migration_config(path), REVISION)
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("damage", "error"),
    [
        ("UPDATE cooling_centres SET capacity=-1 WHERE id=5", "integrity_check"),
        ("UPDATE bookings SET centre_id=99999", "foreign key violations"),
        (
            "DELETE FROM sqlite_sequence WHERE name='support_requests'",
            "missing support request autoincrement",
        ),
        (
            "UPDATE sqlite_sequence SET seq=0 WHERE name='support_requests'",
            "invalid support request autoincrement",
        ),
    ],
)
def test_damage_in_populated_predecessor_is_rejected_without_repair(
    archival_database, damage, error
):
    with closing(sqlite3.connect(archival_database)) as db, db:
        # Model a historical database written by an unsupported external connection.
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("PRAGMA ignore_check_constraints=ON")
        assert db.execute(damage).rowcount > 0
    before = archival_database.read_bytes()
    with pytest.raises(RuntimeError, match=error):
        command.upgrade(migration_config(archival_database), REVISION)
    assert archival_database.read_bytes() == before


@pytest.mark.parametrize(
    ("revision", "foreign_keys", "recursive", "begin", "error"),
    [
        ("hs_0005", True, True, True, "registered hs_0006"),
        (PREVIOUS, False, True, True, "foreign keys"),
        (PREVIOUS, True, False, True, "recursive triggers"),
        (PREVIOUS, True, True, False, "transaction"),
    ],
)
def test_location_revision_refuses_an_unsafe_migration_context(
    archival_database, revision, foreign_keys, recursive, begin, error
):
    """Exercise the revision's own guards even when called outside env.py."""
    from db_migrations.versions import hs_0007_centre_location as migration

    with closing(sqlite3.connect(archival_database)) as db, db:
        db.execute("UPDATE alembic_version SET version_num=?", (revision,))
    before = archival_database.read_bytes()
    engine = create_engine(
        "sqlite://", creator=lambda: sqlite3.connect(archival_database)
    )
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql(
                "PRAGMA foreign_keys=" + ("ON" if foreign_keys else "OFF")
            )
            connection.exec_driver_sql(
                "PRAGMA recursive_triggers=" + ("ON" if recursive else "OFF")
            )
            if begin:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            with Operations.context(MigrationContext.configure(connection)):
                with pytest.raises(RuntimeError, match=error):
                    migration.upgrade()
    finally:
        engine.dispose()
    assert archival_database.read_bytes() == before


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE sqlite_sequence SET seq=seq+1 WHERE name='support_requests'",
        "PRAGMA user_version=76543",
    ],
)
def test_location_metadata_drift_rolls_back_added_columns_and_metadata(
    archival_database, statement
):
    before = archival_database.read_bytes()

    def change_metadata(connection, cursor, sql, parameters, context, many):
        if sql.startswith("ALTER TABLE cooling_centres ADD COLUMN location_source"):
            assert connection.connection.driver_connection.in_transaction
            connection.exec_driver_sql(statement)

    event.listen(Engine, "after_cursor_execute", change_metadata)
    try:
        with pytest.raises(RuntimeError, match="metadata changed"):
            command.upgrade(migration_config(archival_database), REVISION)
    finally:
        event.remove(Engine, "after_cursor_execute", change_metadata)
    assert archival_database.read_bytes() == before


def test_refused_downgrade_preserves_confirmed_location(archival_database):
    cfg = migration_config(archival_database)
    command.upgrade(cfg, REVISION)
    with closing(sqlite3.connect(archival_database)) as db, db:
        assert (
            db.execute(
                "UPDATE cooling_centres SET latitude=0,longitude=0,location_source='manual' WHERE id=5"
            ).rowcount
            == 1
        )
    before = archival_database.read_bytes()
    with pytest.raises(RuntimeError, match="Refusing automatic downgrade"):
        command.downgrade(cfg, PREVIOUS)
    assert archival_database.read_bytes() == before


@pytest.mark.parametrize(
    "setting", ["journal_mode=OFF", "journal_mode=MEMORY", "synchronous=OFF"]
)
def test_location_upgrade_rejects_nondurable_writers(archival_database, setting):
    path = archival_database
    before = path.read_bytes()

    def configure(raw, record):
        raw.execute("PRAGMA " + setting)

    event.listen(Engine, "connect", configure)
    try:
        with pytest.raises(RuntimeError, match="durable"):
            command.upgrade(migration_config(path), REVISION)
    finally:
        event.remove(Engine, "connect", configure)
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("address", "postcode", "lat", "lon", "source"),
    [
        (None, None, 0, None, "manual"),
        (None, None, None, 0, "manual"),
        (None, None, None, None, "manual"),
        (None, None, 0, 0, None),
        (None, None, 0, 0, "postcode"),
        (None, "BL3 5AB", 0, 0, "provider"),
        (None, None, 91, 0, "manual"),
        (None, None, -91, 0, "manual"),
        (None, None, 0, 181, "manual"),
        (None, None, 0, -181, "manual"),
        (None, None, 0, float("inf"), "manual"),
        (None, None, "nil", 0, "manual"),
        (None, None, 0, b"0", "manual"),
        ("A" * 251, None, None, None, None),
        ("", None, None, None, None),
        ("A\x00B", None, None, None, None),
        (b"a", None, None, None, None),
        (None, b"BL3 5AB", None, None, None),
        (None, "bl3 5ab", None, None, None),
        (None, "BL3 5AB\x00hidden", None, None, None),
        (None, "BL3", None, None, None),
        (None, "BL3  5AB", None, None, None),
    ],
)
def test_invalid_stored_location_is_rejected(
    app, db_path, address, postcode, lat, lon, source
):
    with closing(sqlite3.connect(db_path)) as db, db:
        with pytest.raises(sqlite3.IntegrityError, match="ck_cooling_centres_"):
            db.execute(
                "INSERT INTO cooling_centres(name,capacity,address,postcode,latitude,longitude,location_source) VALUES ('Fictional place',1,?,?,?,?,?)",
                (address, postcode, lat, lon, source),
            )


@pytest.mark.parametrize(
    ("postcode", "lat", "lon", "source"),
    [
        (None, None, None, None),
        ("BL3 5AB", None, None, None),
        ("GIR 0AA", 0, 0, "postcode"),
        (None, -90, -180, "manual"),
        (None, 90, 180, "manual"),
        ("EC1A 1BB", 53.578912, -2.421189, "postcode"),
    ],
)
def test_valid_stored_location_preserves_values(
    app, db_path, postcode, lat, lon, source
):
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute(
            "INSERT INTO cooling_centres(name,capacity,postcode,latitude,longitude,location_source) VALUES ('Fictional place',1,?,?,?,?)",
            (postcode, lat, lon, source),
        )
        assert db.execute(
            "SELECT postcode,latitude,longitude,location_source FROM cooling_centres"
        ).fetchone() == (postcode, lat, lon, source)


@pytest.fixture(scope="module", params=["fresh", "migrated"])
def location_schema(request, tmp_path_factory):
    """Compare direct writes through both ways of creating the location schema."""
    path = tmp_path_factory.mktemp("location_schema") / "fictional.sqlite3"
    if request.param == "migrated":
        command.upgrade(migration_config(path), REVISION)
    else:
        create_app({"TESTING": True, "DATABASE": str(path)}).extensions[
            "heatshield_engine"
        ].dispose()
    return path


@pytest.mark.parametrize("postcode", ["QQ1 1ZZ", "BL3 5CI", "ZZ1 1AA"])
def test_database_rejects_postcodes_with_forbidden_letters(location_schema, postcode):
    with pytest.raises(ValueError):
        canonical_postcode(postcode)
    with closing(sqlite3.connect(location_schema)) as db:
        with pytest.raises(sqlite3.IntegrityError, match="ck_cooling_centres_postcode"):
            db.execute(
                "INSERT INTO cooling_centres(name,capacity,postcode) VALUES ('Fictional',1,?)",
                (postcode,),
            )


def test_database_postcode_positions_match_canonical_grammar(location_schema):
    # Exercise every letter and digit in every position of each outward shape,
    # including the exceptional GIR postcode. Direct writes must be canonical.
    samples = (
        "M1 1AA",
        "M60 1NW",
        "N1P 3XH",
        "BL3 5AB",
        "DN55 1PT",
        "EC1A 1BB",
        "GIR 0AA",
    )
    admission = (
        "INSERT INTO cooling_centres(name,capacity,postcode) VALUES ('Fictional',1,?)"
    )
    with closing(sqlite3.connect(location_schema)) as db:
        for sample in samples:
            assert canonical_postcode(sample) == sample
            db.execute(admission, (sample,))
        candidates = {
            sample[:i] + c + sample[i + 1 :]
            for sample in samples
            for i in range(len(sample))
            for c in string.ascii_uppercase + string.digits + " "
        }
        for candidate in sorted(candidates):
            try:
                canonical = canonical_postcode(candidate) == candidate
            except ValueError:
                canonical = False
            if canonical:
                db.execute(admission, (candidate,))
            else:
                with pytest.raises(
                    sqlite3.IntegrityError, match="ck_cooling_centres_postcode"
                ):
                    db.execute(admission, (candidate,))


def test_database_address_rejects_untrimmed_edges_but_preserves_internal_spacing(
    location_schema,
):
    admission = (
        "INSERT INTO cooling_centres(name,capacity,address) VALUES ('Fictional',1,?)"
    )
    spaces = [chr(code) for code in range(0x110000) if chr(code).isspace()]
    with closing(sqlite3.connect(location_schema)) as db:
        for space in spaces:
            for address in (space, space + "Hall", "Hall" + space):
                with pytest.raises(
                    sqlite3.IntegrityError, match="ck_cooling_centres_address"
                ):
                    db.execute(admission, (address,))
            address = "Rue" + space + "Fictive"
            row = db.execute(admission + " RETURNING address", (address,)).fetchone()
            assert row == (address,)
