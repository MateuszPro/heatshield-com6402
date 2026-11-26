"""Add the ai_suggestions table for staff review of AI suggestions (US08b).

Creates one new table and its indexes. Existing tables and records are not
changed. The DDL is frozen to keep this revision reproducible.

Revision ID: hs_0002
Revises: hs_0001
"""

from alembic import op

revision = "hs_0002"
down_revision = "hs_0001"
branch_labels = None
depends_on = None


AI_SUGGESTIONS_DDL = (
    "CREATE TABLE ai_suggestions (\n\tid INTEGER NOT NULL, \n\trequest_id INTEGER NOT NULL, \n\tstatus TEXT DEFAULT 'pending' NOT NULL, \n\tsource TEXT NOT NULL, \n\tsummary TEXT NOT NULL, \n\tcategory TEXT, \n\tpriority TEXT, \n\treason TEXT NOT NULL, \n\tsupport_option TEXT NOT NULL, \n\tmissing_information TEXT NOT NULL, \n\tstaff_category TEXT, \n\tstaff_priority TEXT, \n\tstaff_support_option TEXT, \n\tcreated_at TEXT NOT NULL, \n\tcreated_by TEXT NOT NULL, \n\trequest_updated_at TEXT NOT NULL, \n\tedited_by TEXT, \n\tedited_at TEXT, \n\treviewed_by TEXT, \n\treviewed_at TEXT, \n\trejection_reason TEXT, \n\tPRIMARY KEY (id), \n\tCHECK (status IN ('pending', 'approved', 'rejected')), \n\tCHECK (source IN ('recorded_ai_output', 'test_fixture')), \n\tCHECK (category IS NULL OR category IN ('cooling_space', 'welfare_visit', 'practical_assistance')), \n\tCHECK (priority IS NULL OR priority IN ('low', 'medium', 'high', 'urgent')), \n\tCHECK (staff_category IS NULL OR staff_category IN ('cooling_space', 'welfare_visit', 'practical_assistance')), \n\tCHECK (staff_priority IS NULL OR staff_priority IN ('low', 'medium', 'high', 'urgent')), \n\tCHECK (length(trim(summary)) > 0), \n\tCHECK (length(trim(reason)) > 0), \n\tCHECK (length(trim(support_option)) > 0), \n\tCHECK (length(trim(created_by)) > 0), \n\tCHECK (length(trim(created_at)) > 0), \n\tCHECK (length(trim(request_updated_at)) > 0), \n\tFOREIGN KEY(request_id) REFERENCES support_requests (id)\n)",
    "CREATE UNIQUE INDEX idx_ai_suggestions_one_pending_per_request ON ai_suggestions (request_id) WHERE status = 'pending'",
    'CREATE INDEX idx_ai_suggestions_request ON ai_suggestions (request_id, id)',
)


def upgrade():
    for statement in AI_SUGGESTIONS_DDL:
        op.execute(statement)


def downgrade():
    raise RuntimeError(
        "Refusing to drop ai_suggestions: it contains staff review history. "
        "Create and review an explicit data-preserving recovery plan instead."
    )
