"""Initial Alembic migration for the HeatShield business database.

Creates five tables with relationships, constraints, indexes and triggers.
The schema is frozen to keep this revision reproducible.
Future column or table changes must use new migration revisions.

Revision ID: hs_0001
Revises:
"""

from alembic import op

revision = "hs_0001"
down_revision = None
branch_labels = None
depends_on = None


BASELINE_DDL = (
    'CREATE TABLE audit_logs (\n\tid INTEGER NOT NULL, \n\taction TEXT NOT NULL, \n\tentity_type TEXT NOT NULL, \n\tentity_id INTEGER NOT NULL, \n\tstaff_user_id TEXT NOT NULL, \n\tcreated_at TEXT NOT NULL, \n\tbefore_json TEXT, \n\tafter_json TEXT, \n\tPRIMARY KEY (id), \n\tCHECK (length(trim(action)) > 0), \n\tCHECK (length(trim(entity_type)) > 0), \n\tCHECK (entity_id > 0), \n\tCHECK (length(trim(staff_user_id)) > 0), \n\tCHECK (length(trim(created_at)) > 0)\n)',
    'CREATE INDEX idx_audit_logs_entity ON audit_logs (entity_type, entity_id, id)',
    'CREATE INDEX idx_audit_logs_staff ON audit_logs (staff_user_id, id)',
    "CREATE TABLE cooling_centres (\n\tid INTEGER NOT NULL, \n\tname TEXT NOT NULL, \n\tcapacity INTEGER NOT NULL, \n\tis_open INTEGER DEFAULT 1 NOT NULL, \n\tarea TEXT, \n\topening_hours TEXT, \n\tPRIMARY KEY (id), \n\tCHECK (length(trim(name)) > 0), \n\tCHECK (capacity >= 0), \n\tCHECK (is_open IN (0, 1)), \n\tCHECK (area IS NULL OR (typeof(area) = 'text' AND length(area) <= 100 AND instr(area, char(0)) = 0)), \n\tCHECK (opening_hours IS NULL OR (typeof(opening_hours) = 'text' AND length(opening_hours) = 11 AND opening_hours GLOB '[0-2][0-9]:[0-5][0-9]-[0-2][0-9]:[0-5][0-9]' AND substr(opening_hours, 1, 2) <= '23' AND substr(opening_hours, 7, 2) <= '23'))\n)",
    "CREATE TABLE support_requests (\n\tid INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, \n\tresident_name TEXT NOT NULL, \n\tphone_number TEXT NOT NULL, \n\ttown_city TEXT NOT NULL, \n\tarea TEXT NOT NULL, \n\tcategory TEXT NOT NULL, \n\tstatus TEXT DEFAULT 'open' NOT NULL, \n\tpriority TEXT DEFAULT 'medium' NOT NULL, \n\tcreated_at TEXT NOT NULL, \n\tupdated_at TEXT NOT NULL, \n\tdescription TEXT, \n\tdeleted_at TEXT, \n\tCHECK (category IN ('cooling_space', 'welfare_visit', 'practical_assistance')), \n\tCHECK (description IS NULL OR (typeof(description) = 'text' AND length(description) <= 2000 AND instr(description, char(0)) = 0))\n)",
    "CREATE TABLE bookings (\n\tid INTEGER NOT NULL, \n\trequest_id INTEGER NOT NULL, \n\tcentre_id INTEGER NOT NULL, \n\tstatus TEXT DEFAULT 'active' NOT NULL, \n\tneeds_reassignment INTEGER DEFAULT 0 NOT NULL, \n\tcreated_at TEXT NOT NULL, \n\tupdated_at TEXT NOT NULL, \n\tPRIMARY KEY (id), \n\tCHECK (status IN ('active', 'cancelled')), \n\tCHECK (needs_reassignment IN (0, 1)), \n\tFOREIGN KEY(request_id) REFERENCES support_requests (id), \n\tFOREIGN KEY(centre_id) REFERENCES cooling_centres (id)\n)",
    "CREATE UNIQUE INDEX idx_bookings_one_active_per_request ON bookings (request_id) WHERE status = 'active'",
    "CREATE TABLE duplicate_reviews (\n\tid INTEGER NOT NULL, \n\trequest_id_low INTEGER NOT NULL, \n\trequest_id_high INTEGER NOT NULL, \n\tversion_low TEXT NOT NULL, \n\tversion_high TEXT NOT NULL, \n\tdecision TEXT NOT NULL, \n\tstaff_user_id TEXT NOT NULL, \n\tcreated_at TEXT NOT NULL, \n\tPRIMARY KEY (id), \n\tCHECK (length(version_low) > 0), \n\tCHECK (length(version_high) > 0), \n\tCHECK (decision IN ('accepted', 'rejected')), \n\tCHECK (length(trim(staff_user_id)) > 0), \n\tCHECK (length(trim(created_at)) > 0), \n\tCHECK (request_id_low > 0 AND request_id_low < request_id_high), \n\tUNIQUE (request_id_low, request_id_high, version_low, version_high), \n\tFOREIGN KEY(request_id_low) REFERENCES support_requests (id), \n\tFOREIGN KEY(request_id_high) REFERENCES support_requests (id)\n)",
    'CREATE INDEX idx_duplicate_reviews_high ON duplicate_reviews (request_id_high, id)',
    "CREATE TRIGGER audit_logs_no_update\n    BEFORE UPDATE ON audit_logs\n    BEGIN\n        SELECT RAISE(\n            ABORT,\n            'Audit records cannot be changed'\n        );\n    END",
    "CREATE TRIGGER audit_logs_no_delete\n    BEFORE DELETE ON audit_logs\n    BEGIN\n        SELECT RAISE(\n            ABORT,\n            'Audit records cannot be deleted'\n        );\n    END",
    "CREATE TRIGGER duplicate_reviews_no_update\n    BEFORE UPDATE ON duplicate_reviews\n    BEGIN\n        SELECT RAISE(ABORT, 'Duplicate reviews cannot be changed');\n    END",
    "CREATE TRIGGER duplicate_reviews_no_delete\n    BEFORE DELETE ON duplicate_reviews\n    BEGIN\n        SELECT RAISE(ABORT, 'Duplicate reviews cannot be deleted');\n    END",
 )


def upgrade():
    for statement in BASELINE_DDL:
        op.execute(statement)


def downgrade():
    raise RuntimeError(
        "Refusing to remove the baseline: it contains business and audit history. "
        "Create and review an explicit data-preserving recovery plan instead."
    )
