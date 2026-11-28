"""Add optional cooling centre location metadata to the frozen archival schema.

Revision ID: hs_0007
Revises: hs_0006

Five nullable columns preserve historical rows and their SQLite B-trees. The
source column is added last so its CHECK can reference both coordinates.
"""

from contextlib import closing
import sqlite3

from alembic import op

from db_migrations.versions import hs_0006_centre_archival as archival

revision = "hs_0007"
down_revision = "hs_0006"
branch_labels = None
depends_on = None

# Freeze the canonical letter positions and Python str.strip() whitespace set.
# SQLite GLOB provides case-sensitive ASCII ranges without a connection UDF.
LOCATION_COLUMNS = (
    (
        "address TEXT CONSTRAINT ck_cooling_centres_address CHECK ("
        "address IS NULL OR (typeof(address) = 'text' AND length(address) BETWEEN 1 AND 250 "
        "AND instr(address, char(0)) = 0 AND address = trim(address, "
        "char(9,10,11,12,13,28,29,30,31,32,133,160,5760,8192,8193,8194,8195,8196,"
        "8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288))))"
    ),
    (
        "postcode TEXT CONSTRAINT ck_cooling_centres_postcode CHECK ("
        "postcode IS NULL OR (typeof(postcode) = 'text' AND instr(postcode, char(0)) = 0 "
        "AND length(postcode) BETWEEN 6 AND 8 AND (postcode = 'GIR 0AA' OR ("
        "substr(postcode, -4) GLOB ' [0-9][ABD-HJLNP-UW-Z][ABD-HJLNP-UW-Z]' AND ("
        "substr(postcode, 1, length(postcode) - 4) GLOB '[A-PR-UWYZ][0-9]' OR "
        "substr(postcode, 1, length(postcode) - 4) GLOB '[A-PR-UWYZ][0-9][0-9A-HJKPSTUW]' OR "
        "substr(postcode, 1, length(postcode) - 4) GLOB '[A-PR-UWYZ][A-HK-Y][0-9]' OR "
        "substr(postcode, 1, length(postcode) - 4) GLOB '[A-PR-UWYZ][A-HK-Y][0-9][0-9ABEHMNPRV-Y]')))))"
    ),
    (
        "latitude REAL CONSTRAINT ck_cooling_centres_latitude CHECK (latitude IS "
        "NULL OR (typeof(latitude) IN ('integer', 'real') AND latitude BETWEEN -90 "
        "AND 90))"
    ),
    (
        "longitude REAL CONSTRAINT ck_cooling_centres_longitude CHECK (longitude IS "
        "NULL OR (typeof(longitude) IN ('integer', 'real') AND longitude BETWEEN "
        "-180 AND 180))"
    ),
    (
        "location_source TEXT CONSTRAINT ck_cooling_centres_location_source CHECK "
        "((latitude IS NULL AND longitude IS NULL AND location_source IS NULL) OR "
        "(latitude IS NOT NULL AND longitude IS NOT NULL AND location_source IS NOT "
        "NULL AND (location_source = 'manual' OR (location_source = 'postcode' AND "
        "postcode IS NOT NULL))))"
    ),
)
# The only changed object in the complete frozen hs_0006 schema is the centre
# table. Insert the columns after the archival column, before table constraints.
_ARCHIVAL_COLUMN = archival.ARCHIVAL_COLUMN + ","
if (
    archival.COOLING_CENTRES_DDL.count(_ARCHIVAL_COLUMN) != 1
    or archival.CURRENT_DDL.count(archival.COOLING_CENTRES_DDL) != 1
):
    raise RuntimeError("hs_0007: unexpected frozen cooling centre schema.")
COOLING_CENTRES_DDL = archival.COOLING_CENTRES_DDL.replace(
    _ARCHIVAL_COLUMN, _ARCHIVAL_COLUMN + " " + ", ".join(LOCATION_COLUMNS) + ",", 1
)
CURRENT_DDL = tuple(
    COOLING_CENTRES_DDL if ddl == archival.COOLING_CENTRES_DDL else ddl
    for ddl in archival.CURRENT_DDL
)


def _validate(connection, schema):
    """Compare every business and Alembic object against frozen SQL."""
    with closing(sqlite3.connect(":memory:")) as reference:
        for ddl in (*schema, archival.VERSION_DDL):
            reference.execute(ddl)
        expected = archival._schema(reference.execute(archival.SCHEMA_QUERY))
    if archival._schema(connection.exec_driver_sql(archival.SCHEMA_QUERY)) != expected:
        raise RuntimeError(
            "hs_0007 refused: incompatible or incomplete database schema."
        )
    if connection.exec_driver_sql("PRAGMA integrity_check").all() != [("ok",)]:
        raise RuntimeError("hs_0007 refused: SQLite integrity_check failed.")
    if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
        raise RuntimeError("hs_0007 refused: foreign key violations found.")


def upgrade():
    """Append nullable location fields inside Alembic's durable write transaction."""
    connection = op.get_bind()
    if (
        connection.dialect.name != "sqlite"
        or not connection.connection.driver_connection.in_transaction
        or connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() != 1
        or connection.exec_driver_sql("PRAGMA recursive_triggers").scalar_one() != 1
        or connection.exec_driver_sql("PRAGMA journal_mode").scalar_one()
        in {"off", "memory"}
        or connection.exec_driver_sql("PRAGMA synchronous").scalar_one() == 0
    ):
        raise RuntimeError(
            "hs_0007 requires a durable SQLite transaction with foreign keys and recursive triggers."
        )
    _validate(connection, archival.CURRENT_DDL)
    if connection.exec_driver_sql("SELECT version_num FROM alembic_version").all() != [
        (down_revision,)
    ]:
        raise RuntimeError("hs_0007 requires the registered hs_0006 revision.")
    # All historical sequence rules, including the maximum request ID, remain
    # those of the frozen archival predecessor.
    sequence = archival._sequence(connection)
    user_version = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
    for column in LOCATION_COLUMNS:
        connection.exec_driver_sql("ALTER TABLE cooling_centres ADD COLUMN " + column)
    if (
        archival._sequence(connection) != sequence
        or connection.exec_driver_sql("PRAGMA user_version").scalar_one()
        != user_version
    ):
        raise RuntimeError("hs_0007 refused: database metadata changed.")
    _validate(connection, CURRENT_DDL)


def downgrade():
    """Recover from a verified backup instead of discarding stored locations."""
    raise RuntimeError("Refusing automatic downgrade of cooling centre location data.")
