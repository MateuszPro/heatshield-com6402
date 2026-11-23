-- Frozen legacy Flask SQLite schema, extracted verbatim from main.
-- Source commit: 25f625caf33b5d13498ef484e9788601f729ced3
-- Sources: backend/heatshield_api/db.py (SCHEMA),
-- backend/heatshield_api/migrations.py (AUDIT_MIGRATION_V1 and DUPLICATE_MIGRATION_V2).
-- This recognises the version-two schema and builds isolated test fixtures.
-- It is not a script to run against an existing database.

CREATE TABLE IF NOT EXISTS support_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    resident_name TEXT NOT NULL,
    phone_number TEXT NOT NULL,
    town_city TEXT NOT NULL,
    area TEXT NOT NULL,
    category TEXT NOT NULL
        CHECK (category IN (
            'cooling_space',
            'welfare_visit',
            'practical_assistance'
        )),
    status TEXT NOT NULL DEFAULT 'open',
    priority TEXT NOT NULL DEFAULT 'medium',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cooling_centres (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL
        CHECK (length(trim(name)) > 0),
    capacity INTEGER NOT NULL
        CHECK (capacity >= 0),
    is_open INTEGER NOT NULL DEFAULT 1
        CHECK (is_open IN (0, 1))
);

CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY,
    request_id INTEGER NOT NULL,
    centre_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'cancelled')),
    needs_reassignment INTEGER NOT NULL DEFAULT 0
        CHECK (needs_reassignment IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,

    FOREIGN KEY (request_id)
        REFERENCES support_requests(id),
    FOREIGN KEY (centre_id)
        REFERENCES cooling_centres(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS
idx_bookings_one_active_per_request
ON bookings(request_id)
WHERE status = 'active';

CREATE TABLE audit_logs (
        id INTEGER PRIMARY KEY,
        action TEXT NOT NULL
            CHECK (length(trim(action)) > 0),
        entity_type TEXT NOT NULL
            CHECK (length(trim(entity_type)) > 0),
        entity_id INTEGER NOT NULL
            CHECK (entity_id > 0),
        staff_user_id TEXT NOT NULL
            CHECK (length(trim(staff_user_id)) > 0),
        created_at TEXT NOT NULL
            CHECK (length(trim(created_at)) > 0),
        before_json TEXT,
        after_json TEXT
    );

CREATE INDEX idx_audit_logs_entity
    ON audit_logs(entity_type, entity_id, id);

CREATE INDEX idx_audit_logs_staff
    ON audit_logs(staff_user_id, id);

CREATE TRIGGER audit_logs_no_update
    BEFORE UPDATE ON audit_logs
    BEGIN
        SELECT RAISE(
            ABORT,
            'Audit records cannot be changed'
        );
    END;

CREATE TRIGGER audit_logs_no_delete
    BEFORE DELETE ON audit_logs
    BEGIN
        SELECT RAISE(
            ABORT,
            'Audit records cannot be deleted'
        );
    END;

CREATE TABLE duplicate_reviews (
        id INTEGER PRIMARY KEY,
        request_id_low INTEGER NOT NULL,
        request_id_high INTEGER NOT NULL,
        version_low TEXT NOT NULL CHECK (length(version_low) > 0),
        version_high TEXT NOT NULL CHECK (length(version_high) > 0),
        decision TEXT NOT NULL CHECK (decision IN ('accepted', 'rejected')),
        staff_user_id TEXT NOT NULL CHECK (length(trim(staff_user_id)) > 0),
        created_at TEXT NOT NULL CHECK (length(trim(created_at)) > 0),
        CHECK (request_id_low > 0 AND request_id_low < request_id_high),
        FOREIGN KEY (request_id_low) REFERENCES support_requests(id),
        FOREIGN KEY (request_id_high) REFERENCES support_requests(id),
        UNIQUE (request_id_low, request_id_high, version_low, version_high)
    );

CREATE INDEX idx_duplicate_reviews_high
    ON duplicate_reviews(request_id_high, id);

CREATE TRIGGER duplicate_reviews_no_update
    BEFORE UPDATE ON duplicate_reviews
    BEGIN
        SELECT RAISE(ABORT, 'Duplicate reviews cannot be changed');
    END;

CREATE TRIGGER duplicate_reviews_no_delete
    BEFORE DELETE ON duplicate_reviews
    BEGIN
        SELECT RAISE(ABORT, 'Duplicate reviews cannot be deleted');
    END;

PRAGMA user_version = 2;
