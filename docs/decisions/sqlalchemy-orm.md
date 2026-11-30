# SQLAlchemy persistence design

## Schema and responsibilities

The Flask business database uses SQLAlchemy 2.x ORM models with SQLite. These files provide distinct responsibilities:

| File | Responsibility |
| --- | --- |
| `backend/heatshield_api/models.py` | Typed table mappings, constraints, relationships, indexes and safe serialisation |
| `backend/heatshield_api/db.py` | Engine creation, application-context sessions, transactions, schema initialisation and verification |
| `backend/heatshield_api/sqlite_integrity.py` | Audit, duplicate-review and emergency flag history triggers |
| `backend/heatshield_api/services/` | Business operations, integrity checks and audit events |

The business schema contains `support_requests`, `cooling_centres`, `bookings`, `audit_logs`, `duplicate_reviews`, `ai_suggestions` and `emergency_flags`. The Django authentication database is separate and uses Django ORM and Django migrations.

## Schema initialisation

`create_app()` configures the Flask database path and initialises an application-owned SQLAlchemy engine. SQLite connections enable foreign keys, verify that recursive triggers are enabled, and register the Unicode case-fold function. A transaction with `BEGIN IMMEDIATE` serialises schema inspection and initialisation.

A database without SQLite schema objects is created using `Base.metadata.create_all()`, including its indexes and history triggers. For a database that contains schema objects, startup compares SQLite DDL with the compiled SQLAlchemy model definitions and trigger SQL. Any missing, incompatible or additional schema object produces an explicit startup error, leaving the existing database unchanged.

`create_all()` creates a complete empty schema; it does not modify the columns or relationships of an existing database. Altering the schema requires a separately reviewed data-preservation and migration procedure. Never delete a populated database to resolve a schema-validation error.

## Entity and integrity rules

- **SupportRequest:** resident name, phone, town/city, area, category, status, priority, optional `description`, its `description_revision`, timestamps and internal nullable `deleted_at`. The description is limited to 2,000 characters and protected against invalid Unicode and NUL values. Deletion hides the request from normal API access while retaining its business history.
- **CoolingCentre:** name, capacity, open/closed state and optional area and opening hours. Opening hours are informational; operational eligibility is determined by `is_open` and the current number of active bookings. Archival stores `deleted_at` on a closed centre while preserving historical bookings.
- **Booking:** request and centre foreign keys, active/cancelled status, reassignment flag and timestamps. The partial unique index `idx_bookings_one_active_per_request` prevents more than one active booking for a request.
- **AuditLog:** action, entity identity, verified staff identifier, timestamp and restricted before/after JSON; the table is append-only.
- **DuplicateReview:** canonical request ID pair, the exact update versions of both requests, a staff acceptance/rejection decision and timestamp. The pair/version combination is unique; records are immutable.
- **EmergencyFlag:** each row records detected indicator groups, the request and its description revision. Staff close an open flag with an escalation or dismissal. Closed flag history and notes are retained.
- **AiSuggestion:** the original recommendation, its request version, optional staff edits and the staff decision. Approval never creates a booking; staff use the booking API separately.

No database relationship cascades delete booking or review history. Audit actors are stored as verified JWT subjects, not foreign keys to Django's separate database.

Three named database constraints protect stored values without changing API choices,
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

### Structured opening hours

`CoolingCentre` stores `opens_at_minutes` and `closes_at_minutes` as nullable
integers. Each represents minutes since midnight; the stored text column has
been removed. The constraints are:

| Constraint | Stored value required |
| --- | --- |
| `ck_cooling_centres_opening_hours_pair` | Both values are NULL or both are present |
| `ck_cooling_centres_opens_at_minutes` | NULL, or SQLite integer storage between 0 and 1439 inclusive |
| `ck_cooling_centres_closes_at_minutes` | NULL, or SQLite integer storage between 0 and 1439 inclusive |

The type checks apply after SQLite affinity: whole numeric values may become
integers, while fractional values, non-numeric text and blobs are rejected.
The ORM's shared parser and formatter preserve `opening_hours` constructor and
setter compatibility. Optional blank input becomes NULL; valid input formats
as `HH:MM-HH:MM`. Ordinary, overnight and equal times round-trip without
interpreting duration or treating equal times as closed or open all day.

The API retains its `opening_hours` string/NULL field, derived from the minute
pair. Internal minute fields are not exposed, so existing Django consumers and
API contract assertions retain the same representation. The values remain
informational: `is_open` and current active bookings determine operational
availability independently of the clock.

The [normalisation assessment](../architecture.md#normalisation-assessment)
reviews all six entities. Storing the two time values independently addresses
the established validation requirement and removes a stored display
representation. A separate hours table or weekly schedule is not justified by
the single optional pair currently required. Immutable audit payloads,
duplicate-review versions and original AI output preserve historical facts;
they are not redundant copies that should be replaced with current values.

### Booking indexes

`Booking` declares three non-unique indexes:

| Index | Columns | Predicate |
| --- | --- | --- |
| `idx_bookings_active_centre` | `centre_id` | `status = 'active'` |
| `idx_bookings_request` | `request_id` | Full history, including cancelled bookings |
| `idx_bookings_reassignment` | `id` | `needs_reassignment = 1` |

The existing unique partial `idx_bookings_one_active_per_request` remains in
place. The full request index serves history that this active-only index cannot
cover. The [benchmark record](../booking-index-performance.md) retains measured query
plans, storage and write costs and a command for a fresh dynamic report. These
indexes do not change query results or booking rules; planner benefits depend
on workload, SQLite version and statistics.

## Sessions and transactions

`get_session()` returns a SQLAlchemy session scoped to the Flask application context and closes it at teardown. Business operations own their transactions. Write operations use the shared `transaction(..., write=True)` helper, which acquires `BEGIN IMMEDIATE` **before** validation reads. This protects against concurrent capacity overbooking, conflicting reassignment and request/booking consistency races.

Read transactions use `BEGIN` for a consistent snapshot. The helper expires cached ORM state and rejects a nested/active transaction rather than silently committing unrelated changes.

Audit insertion uses the same session and transaction as the associated booking or request operation. If validation, persistence or audit insertion fails, the whole operation rolls back. Rejected or no-op operations do not generate successful audit events. SQLite triggers prohibit updates/deletes of audit and duplicate-review history, including direct SQL attempts.

SQLite replacement writes can implicitly delete conflicting rows. With recursive
triggers disabled, those deletions bypass DELETE triggers. Supported Flask,
Alembic and legacy-maintenance writer connections therefore execute
`PRAGMA recursive_triggers = ON` and read back the setting before beginning any
transaction. A result other than `1` raises an error and refuses database access.
This also covers the Flask seeding command and Alembic registration writer.
Read-only preflight handles and in-memory frozen-schema references are not
business-writing connections.

The four existing history triggers remain unchanged; no BEFORE INSERT guards,
new constraints or migration are introduced. This preserves generated IDs,
negative/zero IDs and harmless `OR IGNORE`/`DO NOTHING` operations. Duplicate
review retries still return the existing decision before any insert. Trigger
`ABORT` is statement-local, so the caller-owned transaction remains responsible
for rolling back associated business changes and earlier audit events.

Regression tests attempt replacement through conflicting audit primary keys and
duplicate-review primary/pair-version keys, including simultaneous conflicts
with two rows, identical payloads and multirow statements. They catch the
rejection inside the transaction, allow that transaction to end, then inspect
persisted records independently. This ensures an automatic test rollback cannot
conceal a partial statement change. Existing UPDATE/DELETE and UPSERT-update
protection, legitimate generated IDs, idempotent review retries and harmless
conflict no-ops remain separate compatibility checks.

The setting is per connection, not a permanent database-file policy. Arbitrary
external writers can disable it, and application code must not change it after
setup. The protection does not resist administrators who can drop triggers or
replace the database file. Arbitrary direct-SQL audit inserts are not
authenticated by these triggers, and ordinary SQLite integrity/foreign-key
checks cannot distinguish a valid replacement that has already changed history.
The retained external-connection tests deliberately disable recursion and verify
this unsupported boundary rather than claiming protection for arbitrary writers.

## Access and privacy boundaries

The API verifies short-lived staff JWTs and checks the required permission before returning protected business information. Request details are returned only to permitted callers. Audit values do not contain resident names, telephone numbers, addresses or descriptions; request edits log approved non-sensitive before/after fields and the names of private fields that changed. Duplicate decisions record IDs and versions, not resident identity data. The summary export returns aggregate counts. Dashboard reports add locality and category groups, age statistics and per-centre occupancy. Each report omits individual resident and booking records.

## Verification

Relevant automated checks cover ORM mappings and fields, schema creation and startup validation, database constraints and triggers, request soft deletion, audit rollback, booking capacity, concurrent writes, closure/reassignment, duplicate reviews and reporting.

From the repository root:

```powershell
python -m pytest tests/test_sqlalchemy_models.py tests/test_orm_fields.py tests/test_current_schema.py tests/test_database_startup.py -v
python -m pytest tests/test_booking_integrity.py tests/test_audit_integrity.py tests/test_duplicate_integrity.py -v
python -m pytest tests -q -W error
python frontend/manage.py test frontend -v 1
```

`pytest.ini` sets `testpaths = tests`, making `tests/` the default discovery
directory when pytest runs from the repository root without an explicit test
path. This keeps default collection separate from Django's own test discovery
and temporary working directories. It does not configure database isolation or
temporary paths; the fixtures provide isolation, and Django still uses its
separate test runner.

The database-integrity regression files are
[`test_database_integrity_constraints.py`](../../tests/test_database_integrity_constraints.py),
[`test_database_integrity_migration.py`](../../tests/test_database_integrity_migration.py)
and [`test_alembic_migrations.py`](../../tests/test_alembic_migrations.py).
They use fictional data and isolated SQLite databases. The migration tests
compare complete records, SQLite storage types, relationships, schema objects
and sequence metadata, and inject failures after table removal, record
restoration and revision updating to verify rollback. See the
[README verification record](../../README.md#tests-and-verification) for the
verified before/after TDD evidence, independent targeted results and reproduction commands.
These results do not establish that the demonstration database has been upgraded.

Structured-hours checks additionally cover direct storage constraints, ORM
parsing and formatting, API compatibility and operational independence.
[`test_opening_hours_migration.py`](../../tests/test_opening_hours_migration.py),
[`test_opening_hours_registration.py`](../../tests/test_opening_hours_registration.py)
and [`test_booking_index_migration.py`](../../tests/test_booking_index_migration.py)
exercise the combined revision, exact historical reconstruction, all-six-entity
preservation, rejected historical values and unknown objects, injected failures,
registration and fresh ORM equivalence. Historical migration tests remain
pinned to their own revisions before checking the current schema.

Use actual test and CI output from the reviewed revision as verification evidence. The automated suites do not replace a browser-level, two-server demonstration.

## Versioned schema changes

The Flask database has an Alembic revision history in `db_migrations/versions/`.
`hs_0001` is the frozen original five-table schema, including constraints,
indexes and immutable-history triggers. `hs_0002` adds saved AI suggestions.
`hs_0003` follows `hs_0002` and adds the capacity/status/priority constraints.
All released definitions remain unchanged. `hs_0004` follows `hs_0003` and
combines structured opening hours with the three booking indexes.
`hs_0005` follows `hs_0004` and adds US10c emergency flags and `description_revision`.
`hs_0006` validates the complete frozen `hs_0005` schema and adds the checked,
nullable centre archival timestamp with a single `ALTER TABLE`. Historical centres
have a NULL timestamp. Emergency history, request revisions, bookings, indexes,
triggers and sequence values remain in place. Schema validation, integrity checks
and the revision update share the same write transaction.
`hs_0007` extends the complete frozen archival schema with nullable geographical
fields. SQLite checks the canonical UK unit postcode, including the allowed
letters in each position and the `GIR 0AA` exception. Stored addresses must
already be trimmed at both ends using the application's whitespace rules,
including tabs and Unicode spaces. Interior spacing is preserved.
SQLite also checks coordinate storage and inclusive ranges, pair completeness
and source consistency, including a postcode for a postcode-derived pair. The
location source describes the staff-confirmed provenance. A missing pair remains
NULL rather than a guessed location. Historical values, storage classes,
relationships, indexes, triggers, sequence and user version must survive the
transaction. Recovery uses a verified backup because dropping these columns
would discard locations entered after the upgrade.

`hs_0008` verifies the frozen `hs_0007` schema and adds nullable `postcode`,
`latitude` and `longitude` to `support_requests` in place. Existing rows
retain their original versions and NULL location fields. The postcode uses
the established canonical grammar. SQLite requires a complete numeric pair
within inclusive WGS84 bounds and a postcode whenever coordinates exist.
The upgrade checks the schema, integrity, foreign keys, autoincrement sequence
and user version inside the revision transaction. Automatic downgrade is
refused because it would discard saved support locations.

Alembic upgrades run before Flask is started, and future schema changes have
separate reviewed revisions. `render_as_batch=True` supports SQLite migration
operations that need a table-copy procedure.

An existing SQLAlchemy database without migration metadata can be registered
only after a full schema/integrity check using `scripts.stamp_current_schema`.
It recognises the exact frozen `hs_0001` through `hs_0008`
schemas and registers each at its own revision. These definitions are independent
of current ORM metadata; a recognised current schema is registered at `hs_0008`.
Registration adds only migration metadata; it does not convert hours or add
indexes or constraints. It first checks a consistent read-only snapshot,
then rechecks the schema, integrity and foreign keys under the same
`BEGIN IMMEDIATE` transaction that writes the revision marker. A schema changed
between inspection and registration is refused.

A new database can be created with `alembic -x db=/path/to/new.sqlite3 upgrade head`.
Use an explicit path to avoid targeting the demonstration database. The application
still validates the resulting schema at startup. Never use an unverified
`stamp` or delete a populated database to resolve a mismatch.

### Capacity and request-choice integrity migration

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

### Combined opening-hours and booking-index migration

[`hs_0004_opening_hours_and_booking_indexes.py`](../../db_migrations/versions/hs_0004_opening_hours_and_booking_indexes.py)
uses frozen predecessor and destination definitions, independently of current
ORM metadata. It has `down_revision = 'hs_0003'` and performs the complete
change within the Alembic environment's `BEGIN IMMEDIATE` transaction.

1. Require enabled foreign keys and a durable journal. Compare every schema
   object with frozen `hs_0003`, verify the revision, and reject extra, missing
   or changed objects. Validate integrity, foreign keys and sequence metadata.
2. Read historical hours using `CAST(opening_hours AS BLOB)` and `typeof`.
   Accept only NULL or complete canonical ASCII `HH:MM-HH:MM` bytes with valid
   hours/minutes. This avoids SQLite's NUL-sensitive text functions and DBAPI
   decoding failures: embedded NULs, trailing content and malformed UTF-8 are
   rejected with a field/count diagnostic before any schema changes. Historical
   values are not trimmed, truncated, normalised or repaired.
3. Snapshot all six business tables in untyped temporary tables so values and
   storage classes can be compared. Remove bookings before their cooling-centre
   parent; recreate the two tables, restoring centres before bookings. The
   request, audit, duplicate-review and AI-suggestion tables remain in place.
4. Convert each accepted pair to minutes, then reconstruct and compare its
   exact historical text, including overnight/equal values and NULL. Compare
   every unrelated column and SQLite type, preserving primary keys, timestamps,
   foreign keys, active/cancelled bookings and reassignment flags.
5. Recreate the existing active-booking unique index and add the three approved
   indexes. Verify all final schema objects against frozen `hs_0004`, including
   unchanged triggers, and preserve the request autoincrement sequence and
   legacy `user_version`. Run integrity and foreign-key checks and remove the
   temporary snapshots before Alembic updates its revision marker.

No step commits independently or disables foreign keys. A failure during hours
conversion, rebuilding, index creation, verification or revision updating rolls
back schema, records and marker together. This is one combined upgrade, so a
database cannot commit only the hours conversion or only the new indexes.
The destination is also compared with a fresh ORM schema by the tests.

Existing databases require an explicit backed-up upgrade before current Flask
startup. Unknown/custom schemas, extra statistics objects, incompatible data
and automatic downgrades require a separate reviewed plan. Space for snapshots
and rebuilding and a durable journal are required. Follow the README's SQLite
backup API procedure, which includes committed WAL content, with writers
stopped; rehearse on a copy and verify schema, revision, integrity, relationships
and application startup before restarting. No demonstration database upgrade
is implied by these instructions or the isolated tests.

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
