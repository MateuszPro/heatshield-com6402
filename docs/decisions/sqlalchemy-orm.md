# SQLAlchemy persistence design

## Schema and responsibilities

The Flask business database uses SQLAlchemy 2.x ORM models with SQLite. These files provide distinct responsibilities:

| File | Responsibility |
| --- | --- |
| `backend/heatshield_api/models.py` | Typed table mappings, constraints, relationships, indexes and safe serialisation |
| `backend/heatshield_api/db.py` | Engine creation, application-context sessions, transactions, schema initialisation and verification |
| `backend/heatshield_api/sqlite_integrity.py` | Immutable audit and duplicate-review history triggers |
| `backend/heatshield_api/services/` | Business operations, integrity checks and audit events |

The business schema contains `support_requests`, `cooling_centres`, `bookings`, `audit_logs`, `duplicate_reviews` and `ai_suggestions`. The Django authentication database is separate and uses Django ORM and Django migrations.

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
- **AiSuggestion:** the original recommendation, its request version, optional staff edits and the staff decision. Approval never creates a booking; staff use the booking API separately.

No database relationship cascades delete booking or review history. Audit actors are stored as verified JWT subjects, not foreign keys to Django's separate database.

Phase 1 adds three named database constraints without changing API choices,
defaults or existing `NOT NULL` requirements:

| Constraint | Stored value required |
| --- | --- |
| `ck_cooling_centres_capacity` | `typeof(capacity) = 'integer' AND capacity >= 0` |
| `ck_support_requests_status` | `open`, `in_progress`, `resolved` or `cancelled` |
| `ck_support_requests_priority` | `low`, `medium`, `high` or `urgent` |

The request defaults remain `open` and `medium`. API validation provides useful
errors and enforces permissions and workflow rules. Database constraints also
protect writes made outside the API, including direct SQL and maintenance
scripts. Neither layer replaces the other: a valid stored status does not by
itself authorise a staff action, and an API check cannot protect a write that
bypasses that API.

SQLite's `INTEGER` declaration gives a column type affinity rather than forcing
every stored value to be an integer. The former `capacity >= 0` check allowed
fractional numbers and non-numeric text. The new check tests the value's storage
type after affinity has been applied. Values such as `10.0`, `'10'` and `'10.0'`
can legitimately become integer `10`; they remain accepted. Fractional `1.5`
and `'1.5'` become `real` storage, while `'many'` remains text, so they are
rejected. This is database storage validation, not a change to the API's input
contract.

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

`pytest.ini` sets `testpaths = tests`, making `tests/` the default discovery
directory when pytest runs from the repository root without an explicit test
path. This keeps default collection separate from Django's own test discovery
and temporary working directories. It does not configure database isolation or
temporary paths; the fixtures provide isolation, and Django still uses its
separate test runner.

Phase 1's targeted files are
[`test_database_integrity_constraints.py`](../../tests/test_database_integrity_constraints.py),
[`test_database_integrity_migration.py`](../../tests/test_database_integrity_migration.py)
and [`test_alembic_migrations.py`](../../tests/test_alembic_migrations.py).
They use fictional data and isolated SQLite databases. The migration tests
compare complete records, SQLite storage types, relationships, schema objects
and sequence metadata, and inject failures after table removal, record
restoration and revision updating to verify rollback. See the
[README verification record](../../README.md#tests-and-verification) for the
verified RED, GREEN and independent targeted results and reproduction commands.
These results do not establish that the demonstration database has been upgraded.

Use actual test and CI output from the reviewed revision as verification evidence. The automated suites do not replace a browser-level, two-server demonstration.

## Versioned schema changes

The Flask database has an Alembic revision history in `db_migrations/versions/`.
`hs_0001` is the frozen original five-table schema, including constraints,
indexes and immutable-history triggers. `hs_0002` adds saved AI suggestions.
Both released revisions remain unchanged; `hs_0003` follows `hs_0002` and adds
the Phase 1 integrity constraints.
Alembic upgrades run before Flask is started, and future schema changes have
separate reviewed revisions. `render_as_batch=True` supports SQLite migration
operations that need a table-copy procedure.

An existing SQLAlchemy database without migration metadata can be registered
only after a full schema/integrity check using `scripts.stamp_current_schema`.
It recognises the exact frozen `hs_0001` and `hs_0002` schemas and registers each
at its own revision. A schema matching current ORM metadata is registered at
the current head, `hs_0003`. Registration adds only migration metadata; it does
not apply the new constraints. It first checks a consistent read-only snapshot,
then rechecks the schema, integrity and foreign keys under the same
`BEGIN IMMEDIATE` transaction that writes the revision marker. A schema changed
between inspection and registration is refused.

A new database can be created with `alembic upgrade head`. The application
still validates the resulting schema at startup. Never use an unverified
`stamp` or delete a populated database to resolve a mismatch.

### Phase 1 integrity migration

[`hs_0003_database_integrity.py`](../../db_migrations/versions/hs_0003_database_integrity.py)
uses frozen predecessor DDL rather than importing current model definitions.
The Alembic environment owns one `BEGIN IMMEDIATE` transaction through the
revision update. Foreign-key enforcement remains enabled throughout.

1. Check the complete recognised `hs_0002` schema, revision, stored capacity and
   request choices, database integrity, foreign keys and request ID sequence.
   Incompatible values produce a diagnostic naming the affected field and
   record count before any schema change. No capacities are rounded and no
   unsupported choices are replaced.
2. Copy all six entities to untyped temporary tables, preserving their values
   and SQLite storage types. Leave the original audit-log table in place.
3. Remove the dependent AI-suggestion, duplicate-review and booking tables before
   removing their request and centre parents. Recreate the five affected tables
   from the frozen definitions with the three new checks, and restore parent
   records before their dependants.
4. Restore the existing indexes, constraints and triggers and the exact request
   autoincrement sequence, including an absent sequence row or IDs higher than
   those still present. Compare every record and storage type with the temporary
   copies, including the untouched audit logs. Check the final schema,
   `PRAGMA integrity_check` and `PRAGMA foreign_key_check`.
5. Remove temporary copies and let Alembic update the revision in the same
   transaction. A failure at any stage rolls back schema, data and revision
   changes together.

The migration preserves primary keys, foreign keys, timestamps, nullable values,
audit JSON, duplicate-review decisions and AI suggestion history. Only the
capacity and request-choice constraints change; informational opening hours,
operational closure and existing booking protections retain their meanings.

This is an explicit operator upgrade, not a startup repair. Existing databases
must be backed up and upgraded before the updated application can use them.
Unknown or customised schemas require a separately reviewed plan; additional
schema objects are not silently discarded. Migration requires a durable SQLite
journal and refuses `OFF` or `MEMORY` journal modes. Allow space for temporary
copies and the rebuilt tables. Downgrading these constraints is refused rather
than weakening integrity automatically. No demonstration database migration is
claimed by this implementation or its isolated test results.

Follow the [README migration instructions](../../README.md#versioned-flask-database-migrations):
stop writers, make and verify a SQLite backup, rehearse on a separate copy,
register a recognised unversioned schema if necessary, upgrade and verify the
selected database before restarting the application.

## Upgrade from the legacy SQLite schema

`scripts/migrate_legacy_database.py` provides the one-time upgrade from the
complete pre-ORM schema on `main` at commit
`25f625caf33b5d13498ef484e9788601f729ced3`. Its frozen source definition is in
`db_migrations/legacy_schema.sql`: the original three tables plus audit
migration 1 and duplicate-review migration 2. The source must have
`user_version = 2` and no Alembic metadata. Missing or changed schema objects,
invalid data, unknown revisions and separate Django databases are rejected.

The command acquires `BEGIN IMMEDIATE` before validation and retains that
transaction through copying, rebuilding, verification and revision registration.
Foreign keys remain enabled. Temporary copies retain the original rows while
child tables are removed before their parents. Tables, indexes and immutable
history triggers are recreated from the frozen `hs_0001` revision, then explicit
column lists restore parent records before dependent bookings and reviews.
Rebuilding is necessary because the new schema also changes primary-key
declarations and constraint placement; adding columns alone would fail the
application's exact schema validation.

Existing values and SQLite types are verified against the temporary copies.
IDs, timestamps, audit JSON, duplicate-review versions and decisions are not
normalised or regenerated. The request auto-increment high-water mark is
preserved even when it exceeds the largest remaining ID. New nullable request
`description`/`deleted_at` and centre `area`/`opening_hours` fields remain `NULL`;
the original request `area` is preserved. Only after schema, data, sequence,
integrity and foreign-key checks succeed is `hs_0001` registered in the same
transaction. Failure rolls back schema, data and revision changes together.

A repeated run validates an existing `hs_0001` database without changing it.
The retained legacy `user_version` is historical information; subsequent
changes use Alembic revisions. Earlier legacy versions, custom schemas and
automatic downgrades are outside this migration's scope. The operator stops
writers, makes a verified SQLite backup and tests a separate copy first.
See the [README migration instructions](../../README.md#versioned-flask-database-migrations)
for backup, upgrade, registration and verification commands. Flask and Django
migration systems remain separate.
