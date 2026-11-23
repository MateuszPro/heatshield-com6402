# SQLAlchemy persistence design

## Schema and responsibilities

The Flask business database uses SQLAlchemy 2.x ORM models with SQLite. These files provide distinct responsibilities:

| File | Responsibility |
| --- | --- |
| `backend/heatshield_api/models.py` | Typed table mappings, constraints, relationships, indexes and safe serialisation |
| `backend/heatshield_api/db.py` | Engine creation, application-context sessions, transactions, schema initialisation and verification |
| `backend/heatshield_api/sqlite_integrity.py` | Immutable audit and duplicate-review history triggers |
| `backend/heatshield_api/services/` | Business operations, integrity checks and audit events |

The business schema contains `support_requests`, `cooling_centres`, `bookings`, `audit_logs` and `duplicate_reviews`. The Django authentication database is separate and uses Django ORM and Django migrations.

## Schema initialisation

`create_app()` configures the Flask database path and initialises an application-owned SQLAlchemy engine. SQLite connections enable foreign keys and the Unicode case-fold function. A transaction with `BEGIN IMMEDIATE` serialises schema inspection and initialisation.

A database without SQLite schema objects is created using `Base.metadata.create_all()`, including its indexes and four immutable-history triggers. For a database that contains schema objects, startup compares SQLite DDL with the compiled SQLAlchemy model definitions and trigger SQL. Any missing, incompatible or additional schema object produces an explicit startup error, leaving the existing database unchanged.

`create_all()` creates a complete empty schema; it does not modify the columns or relationships of an existing database. Altering the schema requires a separately reviewed data-preservation and migration procedure. Never delete a populated database to resolve a schema-validation error.

## Entity and integrity rules

- **SupportRequest:** resident name, phone, town/city, area, category, status, priority, optional `description`, timestamps and internal nullable `deleted_at`. The description is limited to 2,000 characters and protected against invalid Unicode and NUL values. Deletion hides the request from normal API access while retaining its business history.
- **CoolingCentre:** name, capacity, open/closed state and optional area and opening hours. Opening hours are informational; operational eligibility is determined by `is_open` and the current number of active bookings.
- **Booking:** request and centre foreign keys, active/cancelled status, reassignment flag and timestamps. The partial unique index `idx_bookings_one_active_per_request` prevents more than one active booking for a request.
- **AuditLog:** action, entity identity, verified staff identifier, timestamp and restricted before/after JSON; the table is append-only.
- **DuplicateReview:** canonical request ID pair, the exact update versions of both requests, a staff acceptance/rejection decision and timestamp. The pair/version combination is unique; records are immutable.

No database relationship cascades delete booking or review history. Audit actors are stored as verified JWT subjects, not foreign keys to Django's separate database.

## Sessions and transactions

`get_session()` returns a SQLAlchemy session scoped to the Flask application context and closes it at teardown. Business operations own their transactions. Write operations use the shared `transaction(..., write=True)` helper, which acquires `BEGIN IMMEDIATE` **before** validation reads. This protects against concurrent capacity overbooking, conflicting reassignment and request/booking consistency races.

Read transactions use `BEGIN` for a consistent snapshot. The helper expires cached ORM state and rejects a nested/active transaction rather than silently committing unrelated changes.

Audit insertion uses the same session and transaction as the associated booking or request operation. If validation, persistence or audit insertion fails, the whole operation rolls back. Rejected or no-op operations do not generate successful audit events. SQLite triggers prohibit updates/deletes of audit and duplicate-review history, including direct SQL attempts.

## Access and privacy boundaries

The API verifies short-lived staff JWTs and checks the required permission before returning protected business information. Request details are returned only to permitted callers. Audit values do not contain resident names, telephone numbers, addresses or descriptions; request edits log approved non-sensitive before/after fields and the names of private fields that changed. Duplicate decisions record IDs and versions, not resident identity data. Reports return aggregate counts only.

## Verification

Relevant automated checks cover ORM mappings and fields, schema creation and startup validation, database constraints and triggers, request soft deletion, audit rollback, booking capacity, concurrent writes, closure/reassignment, duplicate reviews and reporting.

From the repository root:

```powershell
python -m pytest tests/test_sqlalchemy_models.py tests/test_orm_fields.py tests/test_current_schema.py tests/test_database_startup.py -v
python -m pytest tests/test_booking_integrity.py tests/test_audit_integrity.py tests/test_duplicate_integrity.py -v
python -m pytest tests -q
python frontend/manage.py test frontend -v 1
```

Use actual test and CI output from the reviewed revision as verification evidence. The automated suites do not replace a browser-level, two-server demonstration.

## Versioned schema changes

The Flask database has an Alembic revision history in `db_migrations/versions/`.
The initial revision is a frozen representation of the current five-table
schema, including constraints, indexes and immutable-history triggers.
Alembic upgrades run before Flask is started, and future schema changes have
separate reviewed revisions. `render_as_batch=True` supports SQLite migration
operations that need a table-copy procedure.

An existing SQLAlchemy database without migration metadata can be registered
only after a full schema/integrity check using `scripts.stamp_current_schema`.
A new database can be created with `alembic upgrade head`. The application
still validates the resulting schema at startup. Never use an unverified
`stamp` or delete a populated database to resolve a mismatch.
