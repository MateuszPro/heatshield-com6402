# HeatShield

HeatShield is a Python-based coordination prototype for the University of Greater Manchester's COM6402 Agile Programming module. Staff record fictional requests for cooling spaces, welfare visits and practical assistance during a heatwave. Cooling-space bookings are managed through protected Flask APIs and a Django staff interface.

## Application components

| Component | Responsibility |
| --- | --- |
| Django (`frontend/`) | Staff login, request list and search, request details and status updates, centre availability and booking form |
| Flask (`backend/heatshield_api/`) | REST API, request and booking validation, access control, centre closure and reassignment, audit records, duplicate reviews and reporting |
| SQLAlchemy + SQLite | Business records and transactional integrity in the Flask database |
| Django ORM + SQLite | Staff identities, groups, sessions and permissions in a separate database |
| OpenAPI (`docs/openapi.json`) | Machine-readable contract for 21 implemented API operations |
| GitHub Actions | Python 3.12 dependency, backend and Django test checks |

Django supports staff-facing request management and booking creation. Cancellation, request deletion, centre closure/reassignment, duplicate-review and report-export operations are available through the Flask backend; the corresponding Django controls are outside the present interface. `POST /api/ai/suggestions` (US08a, US08b) saves an AI suggestion as pending for staff review, from saved test fixtures with no live AI service; it never changes a request or booking. `GET /api/ai/suggestions` and `GET /api/ai/suggestions/{id}` list and show saved suggestions. Approving, editing and rejecting suggestions (US08b part 2) and the AI evaluation workflow are not implemented yet.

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
| `http://127.0.0.1:8000/` | Staff home |
| `http://127.0.0.1:8000/requests/` | Request list, search and filters |
| `http://127.0.0.1:8000/requests/<id>/` | Request detail and permitted status update |
| `http://127.0.0.1:8000/centres/` | Centre availability and booking form |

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

**New empty Flask database:** before starting the API, run:

```bash
python -m alembic -c alembic.ini upgrade head
python -m alembic -c alembic.ini current
```

This creates the current schema and records its revision in `alembic_version`.

**An existing Flask database that already has the current SQLAlchemy schema:**
back up the `.sqlite3` file, ensure neither server is writing to it, and run
this one-time, validation-first command:

```bash
python -m scripts.stamp_current_schema --database PATH_TO_EXISTING_FLASK_SQLITE_FILE
```

It verifies the exact business schema, database integrity and foreign keys
before writing only the latest revision marker. An unknown or incomplete
schema is rejected. Do not use Alembic `stamp` directly to bypass verification.

**A Flask database created before US08b (five tables, no `ai_suggestions`):**
if it already has an `alembic_version` table, back it up and run
`python -m alembic -c alembic.ini upgrade head`, which adds only the
`ai_suggestions` table (`hs_0002`). An older database without `alembic_version`
is rejected at startup as incomplete; because all local data is fictional,
create a new empty database with the commands above instead.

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
