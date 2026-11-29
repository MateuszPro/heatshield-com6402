"""Add nullable postcode-derived support request locations after centre locations.

Historical requests retain their original records, versions and sequence. No
geocoding or parent-table rebuild takes place during this migration.
"""

from alembic import op

from db_migrations.versions import hs_0006_centre_archival as archival
from db_migrations.versions import hs_0007_centre_location as centres

revision = "hs_0008"
down_revision = "hs_0007"
branch_labels = None
depends_on = None

# Reuse the released postcode grammar and latitude bounds, frozen independently
# of runtime metadata. Request coordinates additionally require a saved postcode.
POSTCODE_COLUMN, LATITUDE_COLUMN = (
    column.replace("ck_cooling_centres_", "ck_support_requests_")
    for column in centres.LOCATION_COLUMNS
    if column.startswith(("postcode ", "latitude "))
)
LOCATION_COLUMNS = (
    POSTCODE_COLUMN,
    LATITUDE_COLUMN,
    "longitude REAL CONSTRAINT ck_support_requests_longitude_and_pair CHECK ("
    "(longitude IS NULL OR (typeof(longitude) IN ('integer', 'real') AND "
    "longitude BETWEEN -180 AND 180)) AND ((latitude IS NULL AND longitude IS NULL) "
    "OR (postcode IS NOT NULL AND latitude IS NOT NULL AND longitude IS NOT NULL)))",
)

# SQLite inserts new columns immediately before the first table constraint.
(PREVIOUS_REQUEST_DDL,) = (
    sql
    for sql in centres.CURRENT_DDL
    if sql.startswith("CREATE TABLE support_requests ")
)
_LAST_COLUMN = "description_revision INTEGER DEFAULT 1 NOT NULL,"
if PREVIOUS_REQUEST_DDL.count(_LAST_COLUMN) != 1:
    raise RuntimeError("hs_0008: unexpected frozen support_requests definition.")
REQUEST_DDL = PREVIOUS_REQUEST_DDL.replace(
    _LAST_COLUMN, _LAST_COLUMN + " " + ", ".join(LOCATION_COLUMNS) + ","
)
CURRENT_DDL = tuple(
    REQUEST_DDL if sql == PREVIOUS_REQUEST_DDL else sql for sql in centres.CURRENT_DDL
)


def _checked_metadata(connection, expected_ddl):
    try:
        archival._require_safe_transaction(connection)
        archival._validate_schema(connection, expected_ddl)
        archival._validate_integrity(connection)
        sequence = archival._sequence(connection)
    except RuntimeError as error:
        raise RuntimeError(f"{revision} database validation failed: {error}") from error
    return sequence, connection.exec_driver_sql("PRAGMA user_version").scalar_one()


def upgrade():
    """Append three columns and verify the database before the revision advances."""
    connection = op.get_bind()
    previous_metadata = _checked_metadata(connection, centres.CURRENT_DDL)
    if connection.exec_driver_sql("PRAGMA synchronous").scalar_one() == 0:
        raise RuntimeError("hs_0008 requires durable SQLite writes.")
    if connection.exec_driver_sql("SELECT version_num FROM alembic_version").all() != [
        (down_revision,)
    ]:
        raise RuntimeError("hs_0008 requires the registered hs_0007 revision.")
    for column in LOCATION_COLUMNS:
        connection.exec_driver_sql("ALTER TABLE support_requests ADD COLUMN " + column)
    if _checked_metadata(connection, CURRENT_DDL) != previous_metadata:
        raise RuntimeError("hs_0008 refused: database metadata changed.")


def downgrade():
    raise RuntimeError("Refusing automatic downgrade of resident location data.")
