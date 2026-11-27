# HeatShield

HeatShield is a Python-based coordination prototype for the University of Greater Manchester's COM6402 Agile Programming module. Staff record fictional requests for cooling spaces, welfare visits and practical assistance during a heatwave. Cooling-space bookings are managed through protected Flask APIs and a Django staff interface.

## Application components

| Component | Responsibility |
| --- | --- |
| Django (`frontend/`) | Staff login, support-request dashboard, request creation, list and search, request details and status updates, centre availability and booking form |
| Flask (`backend/heatshield_api/`) | REST API, request and booking validation, access control, centre closure and reassignment, audit records, duplicate reviews and reporting |
| SQLAlchemy + SQLite | Business records and transactional integrity in the Flask database |
| Django ORM + SQLite | Staff identities, groups, sessions and permissions in a separate database |
| OpenAPI (`docs/openapi.json`) | Machine-readable contract for 26 implemented API operations |
| GitHub Actions | Python 3.12 dependency, backend and Django test checks |

Django supports staff-facing request management and booking creation. Cancellation, request deletion, centre closure/reassignment, duplicate-review and report-export operations are available through the Flask backend; the corresponding Django controls are outside the present interface. `POST /api/ai/suggestions` (US08a, US08b) saves an AI suggestion as pending for staff review, from saved test fixtures with no live AI service; it never changes a request or booking. `GET /api/ai/suggestions` and `GET /api/ai/suggestions/{id}` list and show saved suggestions. Staff can edit, approve or reject a pending suggestion through the Flask API (US08b part 2); approval updates the request's category and priority but never creates a booking. The Django review screens (US08c) and the AI evaluation workflow are not implemented yet.

The application is an educational prototype using **fictional information only**. It is not an emergency-response or clinical decision-making system.

## Prerequisites

- Git and Python compatible with the versions pinned in `requirements.txt`.
- Two local terminals for Flask and Django.
- One Python virtual environment shared by both applications.

Commands below run from the repository root. On Windows PowerShell:

```powershell
git clone https://github.com/MateuszPro/heatshield-com6402.git
cd heatshield-com6402
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

In Git Bash, activate the same environment with `source .venv/Scripts/activate`.

## Local settings

Copy `.env.example` to `.env` and replace both secret placeholders with **different, randomly generated values**. Both applications read the root `.env` file. Do not commit `.env` or use real personal data in tests or documentation.

| Variable | Purpose |
| --- | --- |
| `DJANGO_SECRET_KEY` | Django cryptographic signing key |
| `HEATSHIELD_API_JWT_SECRET` | Shared secret for Django-issued, Flask-verified staff JWTs |
| `DJANGO_DEBUG` | Django local development mode |
| `DJANGO_ALLOWED_HOSTS` | Allowed Django hostnames |
| `DJANGO_DATABASE_PATH` | Optional path for Django's users/groups/sessions SQLite database |
| `HEATSHIELD_FLASK_API_URL` | Flask server URL used by Django; default `http://127.0.0.1:5000` |
| `HEATSHIELD_API_DOCS` | Set to `1` to make read-only API documentation eligible for display in Flask debug/testing mode |

The Django API clients require HTTPS for remote destinations, reject redirected requests and apply request timeouts. Loopback HTTP is permitted for local development. The JWT secret is only exchanged between the two servers; do not expose it in browser pages.

## Databases and staff access

Django uses its configured SQLite database for users, groups and sessions. Create the necessary tables and a development administrator:

```powershell
python frontend/manage.py migrate
python frontend/manage.py createsuperuser
```

In `http://127.0.0.1:8000/admin/`, create these **exact** Django group names and assign the appropriate group(s) to active staff users:

| Django group | Flask API permissions |
| --- | --- |
| `HeatShield Request Viewers` | `requests:read` |
| `HeatShield Request Editors` | `requests:read`, `requests:write` |
| `HeatShield Booking Viewers` | `bookings:read` |
| `HeatShield Booking Editors` | `bookings:read`, `bookings:write` |

Staff users must be active, marked as staff and assigned to the relevant groups. A Django superuser does not automatically receive Flask API permissions. There is **no public registration endpoint**; staff accounts are provisioned through Django administration. Django issues five-minute HS256 JWTs for authorised server-to-server API requests.

Flask stores requests, cooling centres, bookings, audit entries, duplicate-review decisions and AI suggestions in its own SQLite database, configured as `app.instance_path/heatshield.sqlite3` by default. `backend/heatshield_api/models.py` defines the business schema; `db.py` creates a genuinely empty database from SQLAlchemy metadata and validates a populated schema at application startup. Schema incompatibilities cause a startup error without modifying existing records. An existing database must not be deleted or replaced without a separate data-preservation decision. Django migrations apply only to the Django database.

Phase 1 adds these named database checks, retaining the existing `NOT NULL`
requirements and defaults:

| Field | Constraint | Accepted stored values |
| --- | --- | --- |
| Centre `capacity` | `ck_cooling_centres_capacity` | SQLite `integer`, greater than or equal to zero |
| Request `status` | `ck_support_requests_status` | `open`, `in_progress`, `resolved`, `cancelled`; default `open` |
| Request `priority` | `ck_support_requests_priority` | `low`, `medium`, `high`, `urgent`; default `medium` |

API validation provides useful errors and enforces workflow rules; database
checks also protect records written through direct SQL or other application
paths. SQLite's `INTEGER` declaration alone does not require integer storage.
The capacity check uses `typeof(capacity) = 'integer' AND capacity >= 0` after
SQLite applies type affinity: `10.0`, `'10'` and `'10.0'` can become integer
`10`, whereas `1.5`, `'1.5'` and non-numeric text cannot satisfy the check.
These storage rules do not change API input contracts or booking validation.

Opening hours now use nullable `opens_at_minutes` and `closes_at_minutes`
integers instead of stored display text. Named checks require either two NULLs
or two integers between 0 and 1439 after SQLite affinity. The existing
`opening_hours` API field remains a derived `HH:MM-HH:MM` string or NULL;
ordinary, overnight and equal times retain their meaning. Opening hours remain
informational and do not affect centre closure or booking eligibility. The
[persistence design](docs/decisions/sqlalchemy-orm.md#structured-opening-hours)
describes the constraints and ORM compatibility.

Three booking indexes support active-centre counts, request history and the
reassignment queue. The existing active-booking unique index is unchanged.
See the [benchmark evidence and live report command](docs/booking-index-green.md).

Before seeding or starting Flask with an older populated database, follow the
[versioned migration instructions](#versioned-flask-database-migrations).
Startup does not apply the new constraints to an existing schema automatically.

Seed three fictional cooling centres after setting up the environment:

```powershell
python -m flask --app backend.heatshield_api:create_app seed-centres
```

The seed command is repeatable and does not create duplicate centre names.

## Run the application

**Terminal 1 — Flask:**

```powershell
python -m flask --app backend.heatshield_api:create_app run --no-reload --host 127.0.0.1 --port 5000
```

**Terminal 2 — Django:**

```powershell
python frontend/manage.py runserver 127.0.0.1:8000
```

| URL | Available functionality |
| --- | --- |
| `http://127.0.0.1:5000/api/health` | Flask health check |
| `http://127.0.0.1:8000/login/` | Staff login |
| `http://127.0.0.1:8000/admin/` | Staff administration |
| `http://127.0.0.1:8000/` | Support-request dashboard with outstanding and completed totals |
| `http://127.0.0.1:8000/requests/` | Request list, search and filters |
| `http://127.0.0.1:8000/requests/new/` | Create a request (request editors only) |
| `http://127.0.0.1:8000/requests/<id>/` | Request detail and permitted status update |
| `http://127.0.0.1:8000/centres/` | Centre availability, cooling-space bookings, centre closure and booking reassignment |

The REST API is protected by JWT permissions; opening a protected endpoint directly in a browser without a token returns HTTP 401.

## Read-only API documentation

Set the documentation opt-in and use local Flask debug mode:

```powershell
$env:HEATSHIELD_API_DOCS = '1'
python -m flask --app backend.heatshield_api:create_app run --debug --no-reload --host 127.0.0.1 --port 5000
```

View `http://127.0.0.1:5000/api/docs/` or the machine-readable document at `/api/openapi.json`. Swagger UI is **read-only**: request execution, token entry and external schema validation are disabled. The HTML interface uses pinned CDN assets. Both documentation URLs return 404 unless the opt-in and debug/testing mode are active. Do not enable debug mode on a deployed server.

## Tests and verification

The codebase has separate pytest and Django test suites. They run against isolated fictional-data databases and do not require the development servers to be running.

The root `pytest.ini` sets `testpaths = tests`. Running pytest without an
explicit path from the repository root discovers the backend suite in `tests/`
instead of searching the frontend and temporary database directories. Explicit
test paths still work. This setting does not alter assertions, configure
database isolation or run Django's separate test suite.

```powershell
python -m pytest -q
python frontend/manage.py test frontend -v 1
python frontend/manage.py check
python -m pip check
python -m openapi_spec_validator docs/openapi.json
git diff --check
```

Focused checks:

```powershell
python -m pytest tests/test_bookings.py -v
python -m pytest tests/test_booking_integrity.py -v
python -m pytest tests/test_centre_operations.py -v
python -m pytest tests/test_duplicate_reviews.py -v
python -m pytest tests/test_current_schema.py -v
python -m pytest tests/test_database_integrity_constraints.py tests/test_database_integrity_migration.py tests/test_alembic_migrations.py -v
python -m pytest tests/test_opening_hours_integrity.py tests/test_opening_hours_orm.py tests/test_opening_hours_migration.py tests/test_opening_hours_registration.py tests/test_booking_index_migration.py -v
```

The suite covers invalid input, permissions, booking capacity, active-booking uniqueness, concurrent operations, centre closure, reassignment, audit rollback, immutable review history, database schema validation, reports and API contract behaviour. Django tests cover its staff-facing workflows and token clients. Automated in-process integration tests are not browser-level or production deployment tests.

**Recorded Phase 1 TDD results:**

| Verification | Verified result |
| --- | --- |
| RED, before the constraint fixes | 10 expected failures and 33 passing tests |
| GREEN, original integrity tests without weakened assertions | All 43 passed |
| Independent targeted verification | 73 passed across the three Phase 1 files linked below |

The targeted check covers [database integrity tests](tests/test_database_integrity_constraints.py),
[migration tests](tests/test_database_integrity_migration.py) and
[Alembic/registration tests](tests/test_alembic_migrations.py). The RED failures
showed that direct SQLite inserts and updates accepted invalid stored values.
The passing cases cover legitimate boundaries, SQLite affinity, supported
choices and defaults. Migration tests cover all six entities, preservation and
injected failures. These results concern isolated fictional databases; they
do not record a migration of the demonstration database or a new CI run.

**Combined `hs_0004` verification, 27 November 2026:**

| Verification | Actual result |
| --- | --- |
| Complete backend regression suite | 1,556 passed in 98.94 seconds; no failures or skips |
| Complete Django regression suite | 145 passed in 39.300 seconds |
| Django system checks | No issues |
| Git whitespace checks | Passed |

The backend run includes the original 60 structured-hours RED cases, booking
index schema/behaviour/query checks, historical migration tests and the combined
migration/registration tests. Within that total, the opening-hours ORM,
migration and registration files contain 43, 43 and 5 passing cases respectively;
the five booking-index test files contain 42 passing cases. These are included
counts, not additional runs. Coverage includes exact hours reconstruction, preservation
of all six entities and schema metadata, malformed UTF-8 and embedded NUL
rejection, durable-journal requirements, WAL databases, injected rollback and
fresh ORM equivalence. Historical revision assertions remain pinned before
the current-schema checks. These local Windows results are separate from the
historical Phase 1 and benchmark evidence; they do not establish Linux/CI
results or a demonstration database upgrade.

If Windows denies access to pytest's existing temporary directory, choose a
new directory for that run. Never reuse a database or backup directory as
`--basetemp`: pytest clears an existing base directory.

```powershell
$pytestTemp = Join-Path (Get-Location).Path ('instance\pytest-phase1-' + [guid]::NewGuid().ToString('N'))
if (Test-Path -LiteralPath $pytestTemp) { throw 'Choose a new test directory.' }
python -m pytest -q -p no:cacheprovider --basetemp "$pytestTemp"
```

`.github/workflows/tests.yml` runs checks on pull requests to `main`, pushes to `main` and manually triggered runs. Use the actual workflow result for the revision being reviewed as CI evidence; test counts and outcomes should be taken from that run, not assumed from a previous run.

## Documentation

- [API contract and integration](docs/api.md)
- [OpenAPI 3.0 specification](docs/openapi.json)
- [Application architecture](docs/architecture.md)
- [SQLAlchemy persistence design](docs/decisions/sqlalchemy-orm.md)
- [Booking index evidence and reproducible benchmark](docs/booking-index-green.md)
- [Team collaboration rules](docs/collaboration.md)
- [Django interface notes](docs/frontend.md)
- [AI evaluation scenarios](docs/ai-evaluation.md)

Engineering evidence, review decisions and AI-use disclosures belong in the team's agreed assessment records, with links to the relevant commits, tests and review outcomes.

## Versioned Flask database migrations

The Flask business database uses **Alembic**, separately from Django's
migration system. Each new schema change has a reviewed revision in
`db_migrations/versions/`. This includes table and column changes; adding
columns to a populated database does not require deleting its records.

| Revision | Change |
| --- | --- |
| `hs_0001` | Frozen five-table SQLAlchemy baseline |
| `hs_0002` | AI suggestions table and indexes |
| `hs_0003` | Named capacity, request status and request priority checks |
| `hs_0004` | Structured opening hours and the three approved booking indexes |
| `hs_0005` | US10c emergency flags and support-request `description_revision` |

`hs_0001`, `hs_0002` and `hs_0003` remain unchanged. `hs_0004` directly follows
`hs_0003`, and the current head is `hs_0005` (US10c), directly following `hs_0004`;
upgrading an existing database remains an explicit operator action. `hs_0005`
also raises open emergency flags for current requests whose description matches
its frozen word patterns.

**Back up an existing Flask database first.** Stop both development servers
and any other writers. Select the actual Flask business database, not Django's
staff database. The following PowerShell example uses SQLite's backup API,
which includes committed data held in a WAL file. The destination must not
already exist; use a separate backup filename and keep it unchanged.

```powershell
$flaskDb = 'C:\path\to\heatshield.sqlite3'
$backupDb = 'C:\path\to\heatshield-before-hs0004.sqlite3'
@'
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

source, backup = (Path(value).resolve() for value in sys.argv[1:])
with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original:
    with backup.open('xb'):
        pass
    with closing(sqlite3.connect(backup)) as saved:
        original.backup(saved)
        if saved.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise RuntimeError('Backup integrity check failed; do not migrate.')
        if saved.execute('PRAGMA foreign_key_check').fetchall():
            raise RuntimeError('Backup has foreign key violations; do not migrate.')
print(f'Verified backup: {backup}')
'@ | python - "$flaskDb" "$backupDb"
if ($LASTEXITCODE -ne 0) { throw 'Backup failed; do not migrate.' }
```

Proceed only after the backup succeeds. Rehearse the migration on a separate
working copy of this backup before upgrading the original file. Point
`$flaskDb` at that working copy for the commands below, then repeat the verified
procedure against the intended original file. Keep `$backupDb` unchanged.

**Existing pre-ORM database from `main`:** the supported source is the complete
legacy schema at commit `25f625caf33b5d13498ef484e9788601f729ced3`, with
`PRAGMA user_version = 2`, five business tables and no Alembic revision table.
After backing it up, run:

```powershell
python -m scripts.migrate_legacy_database --database "$flaskDb"
if ($LASTEXITCODE -ne 0) { throw 'Legacy migration failed; stop and inspect the diagnostic.' }
```

The command validates the schema, constraints, indexes, triggers, SQLite
integrity, foreign keys and request ID sequence before changing anything.
It rebuilds the five tables using the frozen `hs_0001` schema in one
`BEGIN IMMEDIATE` transaction, with foreign keys enabled. All existing values,
IDs, timestamps, relationships, audit JSON and duplicate-review decisions are
preserved. The request auto-increment sequence retains previously allocated
IDs, including IDs of deleted records.

New request `description` and `deleted_at` values and centre `area` and
`opening_hours` values start as `NULL`; existing request `area` values remain
unchanged. No description, opening hours or historical deletion is inferred.
The command verifies copied values and their SQLite types, the resulting
schema and database integrity before registering Alembic revision `hs_0001`.
Any failure rolls the transaction back, including its schema and revision
changes. Repeating the command on a verified `hs_0001` database makes no changes.

The legacy `user_version` remains `2` for provenance; Alembic manages revisions
afterwards. This command rejects missing files, incomplete or modified schemas,
older legacy versions, unknown Alembic revisions and damaged databases. These
need a separately reviewed upgrade or recovery plan. The strict schema check
also rejects extra objects, including statistics tables created by `ANALYZE`.
Allow disk space for
temporary table copies and the rebuilt database. Backups are an explicit
operator step; the command does not create one. There is no automatic downgrade.
Never delete or reset a populated database, or stamp an old schema as current.

**An unversioned Flask database with a recognised SQLAlchemy schema:** back it
up and stop writers as above, then register it without rebuilding:

```powershell
python -m scripts.stamp_current_schema --database "$flaskDb"
if ($LASTEXITCODE -ne 0) { throw 'Registration failed; do not bypass validation.' }
```

This command verifies the exact schema, indexes, triggers, database integrity
and foreign keys before writing only a revision marker:

| Recognised unversioned schema | Registered revision |
| --- | --- |
| Five-table frozen baseline, before US08b | `hs_0001` |
| Six-table schema with AI suggestions, before the integrity checks | `hs_0002` |
| Six-table schema with capacity/request checks and stored opening-hours text | `hs_0003` |
| Structured opening hours and all three booking indexes | `hs_0004` |
| Emergency flags and `description_revision` (US10c) | `hs_0005` |

Each definition is frozen independently of current ORM metadata. Table count
alone is not sufficient. Registration rechecks the schema and
integrity under `BEGIN IMMEDIATE` in the same transaction as stamping, so a
schema changed after the initial inspection is refused. Unknown, incomplete
or already registered databases are rejected. Do not use Alembic `stamp`
directly to bypass verification. Registration of a historical schema does not
make its records compatible with the stricter checks; the upgrade validates
them separately.

**Apply outstanding revisions.** This also applies to databases already
registered at `hs_0001`, `hs_0002`, `hs_0003` or `hs_0004`; do not register them again. With a verified
backup and writers still stopped, run:

```powershell
python -m alembic -c alembic.ini -x "db=$flaskDb" upgrade hs_0005
if ($LASTEXITCODE -ne 0) { throw 'Upgrade failed; stop and inspect the diagnostic.' }
```

Alembic applies only outstanding revisions. `hs_0002` adds AI suggestions;
`hs_0003` validates the exact predecessor schema, stored capacity types,
request choices, foreign keys, integrity and request ID sequence before changing
the schema. Incompatible records produce a diagnostic naming the affected
field and count; no values are silently rounded, replaced or discarded.

The Phase 1 integrity migration keeps foreign keys enabled throughout. It takes
untyped temporary copies, removes referencing children before rebuilding their
parents, and restores parents before children. Existing indexes, triggers and
constraints are retained apart from the intended stronger checks. Audit logs
remain in place; duplicate reviews and AI suggestions are restored unchanged.
All record values and SQLite storage types, primary keys, relationships,
timestamps and the request autoincrement sequence are verified before commit.
The sequence retains deleted high IDs and even an absent sequence row.

`hs_0004` first validates the complete frozen `hs_0003` schema and all historical
opening-hours bytes. Only NULL or exact `HH:MM-HH:MM` text is accepted, using ASCII
digits and valid clock times. Embedded NULs, trailing content, whitespace and
malformed UTF-8 are rejected with a field/count diagnostic before any schema
changes; values are never trimmed, truncated or repaired. Ordinary, overnight
and equal times convert exactly to minutes and reconstruct the original text.

The combined migration takes untyped snapshots of all six entities, drops the
referencing bookings table before cooling centres, then recreates and restores
centres before bookings with foreign keys enabled. Other business tables remain
in place. It verifies every unrelated value and SQLite storage type, relationships,
active and cancelled bookings, reassignment flags, existing indexes and triggers,
and the unchanged request sequence. The stored opening-hours column is replaced
and the three approved indexes are added; no other schema change is intended.

`hs_0005` (US10c) validates the complete frozen `hs_0004` schema, then rebuilds
support requests to add `description_revision` (1 for every existing request).
Bookings, duplicate reviews and AI suggestions are rebuilt with it because they
reference support requests; audit logs and cooling centres stay in place. It adds
the `emergency_flags` table, its indexes and triggers, and raises an open flag for
each open or in-progress, undeleted request whose description matches the word
patterns frozen in the migration (group names only; no audit entries; request
values and `updated_at` unchanged). The same record, storage-type, sequence and
`user_version` checks apply.

Alembic owns one `BEGIN IMMEDIATE` transaction through validation, rebuilding,
verification and the revision update. A failure rolls back schema, records and
revision changes together. The migration
requires a durable SQLite journal and space for temporary copies; journal modes
`OFF` and `MEMORY`, unknown schemas and automatic downgrades are refused.
Resolve incompatible historical data only through a separately reviewed plan.
Flask's startup check requires the current schema, so complete the upgrade
before the verification below.

**Verify the selected database after upgrading:**

```powershell
python -m alembic -c alembic.ini -x "db=$flaskDb" current
if ($LASTEXITCODE -ne 0) { throw 'Could not read the database revision.' }
@'
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from backend.heatshield_api import create_app

path = Path(sys.argv[1]).resolve()
with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as database:
    if database.execute('SELECT version_num FROM alembic_version').fetchall() != [('hs_0005',)]:
        raise RuntimeError('Expected Alembic revision hs_0005.')
    if database.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise RuntimeError('Database integrity check failed.')
    if database.execute('PRAGMA foreign_key_check').fetchall():
        raise RuntimeError('Foreign key violations found.')
app = create_app({'DATABASE': str(path)})
app.extensions['heatshield_engine'].dispose()
print('Database integrity and Flask startup verified.')
'@ | python - "$flaskDb"
if ($LASTEXITCODE -ne 0) { throw 'Verification failed; do not restart the application.' }
```

After a successful upgrade and verification, the selected database should be
at `hs_0005`. Compare the retained records with the rehearsal/backup and check
the request, booking, review and audit workflows before retiring the backup.
Restart Flask with its database configuration pointing to this same file.
These instructions and the isolated test results do not mean that the existing
demonstration database has been migrated.

**New empty Flask database:** select a new path explicitly before starting the
API, rather than relying on the default demonstration database path:

```powershell
$newFlaskDb = 'C:\path\to\new-heatshield.sqlite3'
if (Test-Path -LiteralPath $newFlaskDb) { throw 'Choose a new path or follow the existing-database procedure.' }
python -m alembic -c alembic.ini -x "db=$newFlaskDb" upgrade hs_0005
if ($LASTEXITCODE -ne 0) { throw 'Database creation failed; inspect the diagnostic.' }
python -m alembic -c alembic.ini -x "db=$newFlaskDb" current
```

This creates the current schema and records its revision in `alembic_version`.
Without `-x db=...`, Alembic uses the default Flask instance database (or
`HEATSHIELD_MIGRATION_DB` if set). Use `-x db=/path/to/new.sqlite3` to select
another new file explicitly. Application startup can also create a genuinely
empty database; use the validated registration command above to adopt that
schema into Alembic.

**A Flask database already registered at `hs_0001`, `hs_0002`, `hs_0003` or `hs_0004`:** use the
backup, `upgrade hs_0005` and verification procedure above. Do not run a registration
command or reset the database to resolve a startup mismatch.

**Future schema change:** update `models.py`, then create and inspect a versioned
migration (including any required data backfill and preservation of constraints):

```bash
python -m alembic -c alembic.ini revision --autogenerate -m "describe schema change"
python -m alembic -c alembic.ini upgrade head
python -m alembic -c alembic.ini current
```

For review on a copy of the database, point Alembic at that exact copy using
`-x db=/path/to/copy.sqlite3` before `upgrade head`. Always back up a populated
database first. SQLite's `batch_alter_table` supports changes that SQLite cannot
perform with a simple `ALTER TABLE`; complex changes, foreign keys, audit
triggers and check constraints must be reviewed manually. Automatically
generated scripts are not automatically safe. Run tests and check data integrity
before and after migration.

Django still uses its own migration command:

```bash
python frontend/manage.py migrate
```
