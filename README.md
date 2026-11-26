# HeatShield

HeatShield is a Python-based coordination prototype for the University of Greater Manchester's COM6402 Agile Programming module. Staff record fictional requests for cooling spaces, welfare visits and practical assistance during a heatwave. Cooling-space bookings are managed through protected Flask APIs and a Django staff interface.

## Application components

| Component | Responsibility |
| --- | --- |
| Django (`frontend/`) | Staff login, support-request dashboard, request creation, list and search, request details and status updates, centre availability and booking form |
| Flask (`backend/heatshield_api/`) | REST API, request and booking validation, access control, centre closure and reassignment, audit records, duplicate reviews and reporting |
| SQLAlchemy + SQLite | Business records and transactional integrity in the Flask database |
| Django ORM + SQLite | Staff identities, groups, sessions and permissions in a separate database |
| OpenAPI (`docs/openapi.json`) | Machine-readable contract for 21 implemented API operations |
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

Flask stores requests, cooling centres, bookings, audit entries and duplicate-review decisions in its own SQLite database, configured as `app.instance_path/heatshield.sqlite3` by default. `backend/heatshield_api/models.py` defines the business schema; `db.py` creates a genuinely empty database from SQLAlchemy metadata and validates a populated schema at application startup. Schema incompatibilities cause a startup error without modifying existing records. An existing database must not be deleted or replaced without a separate data-preservation decision. Django migrations apply only to the Django database.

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

```powershell
python -m pytest tests -q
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
```

The suite covers invalid input, permissions, booking capacity, active-booking uniqueness, concurrent operations, centre closure, reassignment, audit rollback, immutable review history, database schema validation, reports and API contract behaviour. Django tests cover its staff-facing workflows and token clients. Automated in-process integration tests are not browser-level or production deployment tests.

`.github/workflows/tests.yml` runs checks on pull requests to `main`, pushes to `main` and manually triggered runs. Use the actual workflow result for the revision being reviewed as CI evidence; test counts and outcomes should be taken from that run, not assumed from a previous run.

## Documentation

- [API contract and integration](docs/api.md)
- [OpenAPI 3.0 specification](docs/openapi.json)
- [Application architecture](docs/architecture.md)
- [SQLAlchemy persistence design](docs/decisions/sqlalchemy-orm.md)
- [Team collaboration rules](docs/collaboration.md)
- [Django interface notes](docs/frontend.md)
- [AI evaluation scenarios](docs/ai-evaluation.md)

Engineering evidence, review decisions and AI-use disclosures belong in the team's agreed assessment records, with links to the relevant commits, tests and review outcomes.

## Versioned Flask database migrations

The Flask business database uses **Alembic**, separately from Django's
migration system. Each new schema change has a reviewed revision in
`db_migrations/versions/`. This includes table and column changes; adding
columns to a populated database does not require deleting its records.

**Back up an existing Flask database first.** Stop both development servers
and any other writers. Select the actual Flask business database, not Django's
staff database. The following PowerShell example uses SQLite's backup API,
which includes committed data held in a WAL file. The destination must not
already exist; use a separate backup filename and keep it unchanged.

```powershell
$flaskDb = 'C:\path\to\heatshield.sqlite3'
$backupDb = 'C:\path\to\heatshield-before-orm.sqlite3'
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
```

Proceed only after the backup succeeds. Rehearse the migration on a separate
working copy of this backup before upgrading the original file.

**Existing pre-ORM database from `main`:** the supported source is the complete
legacy schema at commit `25f625caf33b5d13498ef484e9788601f729ced3`, with
`PRAGMA user_version = 2`, five business tables and no Alembic revision table.
After backing it up, run:

```powershell
python -m scripts.migrate_legacy_database --database "$flaskDb"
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

**An existing Flask database that already has the current SQLAlchemy schema:**
back it up and stop writers as above, then register it without rebuilding:

```powershell
python -m scripts.stamp_current_schema --database "$flaskDb"
```

This separate command verifies the exact business schema, database integrity
and foreign keys before writing only a revision marker: `hs_0001` for a database
with the five baseline tables (created before US08b), or the latest revision for
a database that already has every current table. An unknown or incomplete schema
is rejected. Do not use Alembic `stamp` directly to bypass verification.

**Apply later revisions after either procedure.** Both procedures leave a
pre-US08b database at `hs_0001`. With writers still stopped, run:

```powershell
python -m alembic -c alembic.ini -x "db=$flaskDb" upgrade head
```

This applies `hs_0002` (US08b), which only adds the `ai_suggestions` table and
its indexes; existing tables and records are not changed. Flask's startup check
requires the current schema, so run this before the verification below.

**Verify the selected database after either procedure:**

```powershell
python -m alembic -c alembic.ini -x "db=$flaskDb" current
@'
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from backend.heatshield_api import create_app

path = Path(sys.argv[1]).resolve()
with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as database:
    if database.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise RuntimeError('Database integrity check failed.')
    if database.execute('PRAGMA foreign_key_check').fetchall():
        raise RuntimeError('Foreign key violations found.')
app = create_app({'DATABASE': str(path)})
app.extensions['heatshield_engine'].dispose()
print('Database integrity and Flask startup verified.')
'@ | python - "$flaskDb"
```

The current revision should now be `hs_0002`. Restart Flask with its database configuration pointing to this same
file. Keep the backup until the application's workflows have been checked.

**New empty Flask database:** before starting the API, run:

```bash
python -m alembic -c alembic.ini upgrade head
python -m alembic -c alembic.ini current
```

This creates the current schema and records its revision in `alembic_version`.
Without `-x db=...`, Alembic uses the default Flask instance database (or
`HEATSHIELD_MIGRATION_DB` if set). Use `-x db=/path/to/new.sqlite3` to select
another new file explicitly. Application startup can also create a genuinely
empty database; use the validated registration command above to adopt that
schema into Alembic.

**A Flask database already registered with Alembic before US08b** (revision
`hs_0001`): back it up, stop writers and run the `upgrade head` command above.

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
