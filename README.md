# HeatShield

HeatShield is a Python-based coordination prototype for the University of Greater Manchester's COM6402 Agile Programming module. Staff record fictional requests for cooling spaces, welfare visits and practical assistance during a heatwave. Cooling-space bookings are managed through protected Flask APIs and a Django staff interface.

## Application components

| Component | Responsibility |
| --- | --- |
| Django (`frontend/`) | Staff login, dashboard showing demand, outstanding-request age and cooling-centre occupancy, CSV/JSON summary downloads, request creation and search, request details and status updates, centre lifecycle management, availability and booking form |
| Flask (`backend/heatshield_api/`) | REST API, request and booking validation, access control, centre lifecycle and booking reassignment, emergency flags and staff decisions, audit records, duplicate reviews and reporting |
| SQLAlchemy + SQLite | Business records and transactional integrity in the Flask database |
| Django ORM + SQLite | Staff identities, groups, sessions and permissions in a separate database |
| OpenAPI (`docs/openapi.json`) | Machine-readable contract for 36 implemented API operations |
| GitHub Actions | Python 3.12 linting, security, dependency, backend/Django and coverage checks |

Django supports request management, duplicate review, booking creation, centre creation/editing,
closure, reopening, archival and manual booking reassignment. Booking cancellation,
request deletion and emergency flag review
are available through the Flask API.
Staff can review possible matches and previous decisions on each request's
detail page. [Duplicate review workflow](docs/frontend.md#possible-duplicate-requests-us11)
Staff with both request-read and booking-read access can download the anonymised
operational summary from **Export Reports** on the Django dashboard. For a local
check, sign in with both read grants, download both formats and compare the counts
using the same fictional data. [Frontend guide](docs/frontend.md#django-report-export-integration)
and [verification steps](docs/report-export-verification.md).
The default AI adapter uses saved test fixtures, with no live AI service; an optional
Gemini mode for fictional data is described in [docs/api.md](docs/api.md). Staff can read,
edit, approve or reject saved suggestions; approval updates request category and
priority but never creates a booking. Django AI review screens are implemented
behind `HEATSHIELD_AI_REVIEW_ENABLED`, disabled by default pending team contract
verification. Automated evaluation verifies application safeguards using
fictional fixtures; it does not establish live AI accuracy or human usability.

The application is an educational prototype using **fictional information only**. It is not an emergency-response or clinical decision-making system.

<a id="local-development-setup"></a>

## Prerequisites

- Git and Python 3.12, the version used by the project's verification workflow.
- Two local terminals for Flask and Django.
- One Python virtual environment shared by both applications.

Commands below run from the repository root. On Windows PowerShell:

```powershell
git clone https://github.com/MateuszPro/heatshield-com6402.git
cd heatshield-com6402
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-bootstrap.txt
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
| `HEATSHIELD_AI_REVIEW_ENABLED` | Set to `true` to enable the implemented Django AI review screens after verifying the agreed contract; default `false` |
| `HEATSHIELD_API_DOCS` | Set to `1` to enable the local API reference in Flask debug/testing mode; disabled by default |
| `HEATSHIELD_API_DOCS_INTERACTIVE` | Separate opt-in (`1`) for interactive Swagger; also requires the documentation flag, explicit Flask DEBUG and direct loopback access |
| `HEATSHIELD_MAPS_ENABLED` | Set to `1` to enable form and card previews and the map workspace. The default is `0`. Restart Django after changes. |
| `HEATSHIELD_GOOGLE_MAPS_API_KEY` | A personal Google Maps Demo Key or an authorised restricted browser key. Enter it only in the private root `.env`. |
| `HEATSHIELD_GOOGLE_MAPS_MAP_ID` | Use the public `DEMO_MAP_ID` for local testing or a JavaScript map ID from the project's Google Cloud account. |
| `HEATSHIELD_MAX_CONTENT_LENGTH` | Optional positive request-body limit in bytes; default `32768` |

The Django API clients require HTTPS for remote destinations, reject redirected requests and apply request timeouts. Loopback HTTP is permitted for local development. The JWT secret is only exchanged between the two servers; do not expose it in browser pages.

The shared HS256 key must contain at least 32 bytes of UTF-8 key material.
Missing, blank, incorrectly typed and documented placeholder values are rejected;
debug mode does not relax this requirement. Flask checks configuration before
database initialisation and again before token verification. Django checks before
issuing a token. Only explicit Flask `TESTING=True` allows short fictional keys;
Django test fixtures use sufficiently long fictional keys without a bypass.

Generate a key privately with Python's `secrets.token_urlsafe(32)` and put the
result in the git-ignored `.env` as `HEATSHIELD_API_JWT_SECRET`, shared by both
applications. Generate `DJANGO_SECRET_KEY` separately. Never paste generated
values into source files, tickets, logs or test evidence. A minimum length check
does not establish entropy: repeated text and memorable phrases are not suitable
signing keys. CI's existing fictional key is sufficiently long and is for tests
only.

Protected writes have a default request-body limit of 32,768 bytes, separate
from field-length validation. The Flask `MAX_CONTENT_LENGTH` configuration must
be a positive integer; invalid settings are rejected. Authentication and
permissions are checked before body-size enforcement. Oversized authorised
requests return a JSON HTTP 413 response before business writes. Deployment
servers and reverse proxies must still enforce request framing, resource limits
and timeouts. See the [request-body contract](docs/api.md#request-body-size) and
[security architecture](docs/architecture.md) for stream boundaries,
configuration and verification details.

## Databases and staff access

Django uses its configured SQLite database for users, groups and sessions. On a fresh checkout using `.env.example`, initialise the two local databases and create a development administrator:

```powershell
python -c "from pathlib import Path; Path('instance').mkdir(exist_ok=True)"
python -m alembic -c alembic.ini upgrade head
python frontend/manage.py migrate
python frontend/manage.py createsuperuser
```

For a populated Flask database, follow the [backup and upgrade procedure](#versioned-flask-database-migrations) before running Alembic. The [map setup guide](docs/frontend.md#initialise-the-databases-and-start-both-servers) provides a staff-only account setup for assessment.

In `http://127.0.0.1:8000/admin/`, create these **exact** Django group names and assign the appropriate group(s) to active staff users:

| Django group | Flask API permissions |
| --- | --- |
| `HeatShield Request Viewers` | `requests:read` |
| `HeatShield Request Editors` | `requests:read`, `requests:write` |
| `HeatShield Booking Viewers` | `bookings:read` |
| `HeatShield Booking Editors` | `bookings:read`, `bookings:write` |
| `HeatShield Centre Managers` | `centres:write` |
| `HeatShield Audit Viewers` | `audit:read` |

To grant audit access, create the **HeatShield Audit Viewers** group under
**Administration → Authentication and Authorization → Groups**. Add the group to
the intended active staff account under **Users** and save. The group name is
sufficient. Audit-only staff can sign in and open **Audit Trail** at `/audit/`.
Removing membership prevents subsequent audit token issuance. Already-issued
tokens remain valid until their five-minute expiration. See the
[audit viewer guide](docs/frontend.md#audit-trail).

Staff users must be active, marked as staff and assigned to the relevant groups. A Django superuser does not automatically receive Flask API permissions. There is **no public registration endpoint**; staff accounts are provisioned through Django administration. Django issues five-minute HS256 JWTs for authorised server-to-server API requests.

To enable centre management, create `HeatShield Centre Managers` in Django
administration and add the intended active staff users. They also need explicit
`HeatShield Booking Viewers` or `HeatShield Booking Editors` membership to enter
the centre workspace. Centre management grants no booking-write or request
permissions; closing a centre still requires Booking Editor membership. No
existing staff or superuser gains these claims automatically.

Flask stores requests, cooling centres, bookings, audit entries, duplicate-review decisions, AI suggestions and emergency flags in its own SQLite database, configured as `app.instance_path/heatshield.sqlite3` by default. `backend/heatshield_api/models.py` defines the business schema; `db.py` creates a genuinely empty database from SQLAlchemy metadata and validates a populated schema at application startup. Schema incompatibilities cause a startup error without modifying existing records. An existing database must not be deleted or replaced without a separate data-preservation decision. Django migrations apply only to the Django database.

Supported Flask, Alembic and legacy-maintenance writer connections enable and
verify `PRAGMA recursive_triggers = ON` before starting transactions. This makes
the existing immutable-history DELETE triggers reject conflicting SQLite
replacement writes as well as explicit deletes. No new trigger or schema revision
is required. External connections that disable recursion remain outside this
protection; see the [persistence safeguards](docs/decisions/sqlalchemy-orm.md).

The database enforces these named checks, retaining the existing `NOT NULL`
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
See the [benchmark evidence and live report command](docs/booking-index-performance.md).

Before seeding or starting Flask with an older populated database, follow the
[versioned migration instructions](#versioned-flask-database-migrations).
Startup does not apply the new constraints to an existing schema automatically.

Seed three fictional cooling centres after setting up the environment:

```powershell
python -m flask --app backend.heatshield_api:create_app seed-centres
```

The seed command is repeatable and preserves existing names, including archived centres; it never restores archived records. The management API permits legitimate duplicate names.

## Run the application

**Terminal 1 — Flask:**

```powershell
python -m flask --app backend.heatshield_api:create_app run --no-reload --host 127.0.0.1 --port 5000
```

**Terminal 2 — Django:**

```powershell
python frontend/manage.py runserver 127.0.0.1:8000 --noreload
```

| URL | Available functionality |
| --- | --- |
| `http://127.0.0.1:5000/api/health` | Flask health check |
| `http://127.0.0.1:8000/login/` | Staff login |
| `http://127.0.0.1:8000/admin/` | Staff administration |
| `http://127.0.0.1:8000/` | Staff dashboard with request KPIs, demand and outstanding-request age. Staff with both read grants also see occupancy and CSV/JSON summary downloads. |
| `http://127.0.0.1:8000/requests/` | Request list, search and filters |
| `http://127.0.0.1:8000/requests/new/` | Create a request (request editors only) |
| `http://127.0.0.1:8000/requests/<id>/` | Request detail and permitted status update |
| `http://127.0.0.1:8000/centres/` | Current/archived centres, permission-gated lifecycle actions, bookings and reassignment |
| `http://127.0.0.1:8000/centres/map/` | Staff map workspace, centre list and keyless directions |

The REST API is protected by JWT permissions; opening a protected endpoint directly in a browser without a token returns HTTP 401.

## Centre lifecycle

Centre Managers can add and edit centres, reopen temporarily closed centres and
archive eligible closed centres. Opening hours use native time inputs and remain
informational. Capacity cannot fall below active occupancy, including bookings
flagged for reassignment. Reopening clears the flags on active bookings still
assigned to that centre. They keep their places. Each clearance appears in the
audit trail. A Centre Manager can use the same reopen confirmation to reconcile
legacy flags at an already-open centre. [Cooling centres and bookings API](docs/api.md#cooling-centres-and-bookings)
Archive only after closing and cancelling or reassigning every active booking.
Archived records remain available in the Archived centres filter and historical
API reads, with zero availability and no management or booking actions.

The API stores a private canonical UTC deletion timestamp and derives
`is_archived`; it never physically deletes a centre. Business changes and audit
records commit together. Metadata-only audits contain approved changed-field
names, not centre names or area text. Partial edits preserve omitted fields;
concurrent changes to the same field use last-write-wins behaviour. Django does
not retry uncertain writes. See the [API contract](docs/api.md#cooling-centres-and-bookings)
and [staff interface guide](docs/frontend.md) for validation and manual checks.

### Centre locations

Centre Managers can store an optional address and UK postcode, look up a postcode
centroid, and confirm or correct the coordinates. Changing the address or postcode
clears a saved position unless staff confirm its replacement. Availability and
booking work with or without a location. Staff can preview a position on the
form, open a map on an individual centre card, or view centres together in
the map workspace. Google Maps search and directions links work with the
interactive map disabled.

For a team or assessor setup, start with the [Google Maps configuration and startup guide](docs/frontend.md#configure-and-run-google-maps-locally). It covers obtaining a personal Demo Key, using an authorised team key, restricting a standard key and verifying Django's settings without displaying the key. The [manual checks](docs/frontend.md#manual-location-checks) cover live markers, previews, directions and operation without a key. The [lookup and confirmation contract](docs/api.md#centre-locations) describes the API.

## API documentation

`/api/docs/` provides Swagger UI and `/api/openapi.json` provides the checked-in
OpenAPI contract. Documentation is disabled by default. With
`HEATSHIELD_API_DOCS=1`, Flask debug/testing mode permits the existing **read-only**
reference: no token entry or API execution. The separate
`HEATSHIELD_API_DOCS_INTERACTIVE=1` opt-in enables Authorize and Try it out only
with explicit Flask DEBUG and direct loopback access. TESTING alone cannot enable
interactive mode. Production with DEBUG disabled stays closed even if both flags
are set.

Interactive Swagger runs the real API: writes modify the selected development
database. Use fictional data and a dedicated local database. Bind to
`127.0.0.1` or `::1`, disable the debugger/reloader, and never expose interactive
Swagger through a public reverse proxy or deployed development server. Exact
[Git Bash demonstration and verification commands](docs/api.md#api-documentation-and-validation)
create a fresh temporary Flask database and reuse an existing active Django staff
account's actual permissions.

A developer obtains a five-minute JWT through the existing Django issuer and
pastes it privately into Authorize; the signing secret never enters the browser.
Authorisation stays in memory, with no localStorage/sessionStorage persistence.
The normal staff UI still keeps API tokens server-side. Interactive Swagger uses
locally served, integrity-checked Swagger UI 5.34.1 assets; the read-only mode
retains its pinned CDN assets and static JSON fallback. Swagger fetch executions
are restricted to same-origin documented methods, omit cookie credentials and
reject redirects. Ordinary browser navigation and asset loading retain the
browser's cookie policy. Use a trusted browser profile; application CSP cannot
control privileged browser extensions.

To return to read-only mode, explicitly set
`HEATSHIELD_API_DOCS_INTERACTIVE=0` and restart Flask. To close documentation,
set `HEATSHIELD_API_DOCS=0` and `HEATSHIELD_API_DOCS_INTERACTIVE=0`, then restart.
Use explicit `0` values in the shell or `.env`; unsetting a shell variable can
allow `.env` to restore its previous enabled value.
Clearing Authorize or reloading the page removes its in-memory credential;
opening documentation never grants API permissions.

## Tests and verification

The codebase has separate pytest and Django test suites. They run against isolated fictional-data databases and do not require the development servers to be running.

Install the pinned development dependencies before running the complete suite:

```text
python -m pip install -r requirements-bootstrap.txt
python -m pip install -r requirements-dev.txt
```

The bootstrap file pins the patched installer. The shared constraints preserve
transitive versions while dependency metadata selects Windows/Linux packages.
The development file adds Ruff, Bandit, pip-audit and coverage; it includes the
existing application requirements. Review all three requirement layers when
updating dependencies, and verify a clean installation with `python -m pip check`.

The root `pytest.ini` sets `testpaths = tests`. Running pytest without an
explicit path from the repository root discovers the backend suite in `tests/`
instead of searching the frontend and temporary database directories. Explicit
test paths still work. This setting does not alter assertions, configure
database isolation or run Django's separate test suite.

```powershell
python -m pytest -q -W error
python frontend/manage.py test frontend -v 1
python frontend/manage.py check
python -m pip check
python -m openapi_spec_validator docs/openapi.json
git diff --check
```

### Automated quality checks

Run from the repository root with the development environment activated:

```text
python -m ruff check --no-cache .
python scripts/check_format.py
python scripts/check_security.py
python -m pip_audit --strict --progress-spinner off
```

These commands check without rewriting files. Formatting covers new/adopted
files automatically; `quality/formatting-baseline.json` names the existing
formatting debt and the four frozen migration revisions explicitly. To adopt a
legacy file, format that file and remove its deferred entry. Missing or already
formatted deferred entries fail the check. New files cannot inherit a directory
exemption. Do not reformat released migrations.

Bandit keeps every rule active. Its reviewed, source-bound exceptions are in
`quality/bandit-baseline.json`; new findings or changed safeguards require review.
See the [quality policy](docs/architecture.md#automated-quality-assurance) for
the individual exception groups, dependency and coverage boundaries.

Measure both suites once, keeping data and reports outside the repository. On
PowerShell, use a new temporary directory and fictional settings:

```powershell
$qualityOutput = Join-Path ([IO.Path]::GetTempPath()) ('heatshield-quality-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $qualityOutput | Out-Null
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHON_DOTENV_DISABLED = '1'
$env:DJANGO_SECRET_KEY = 'fictional-quality-django-key-not-for-production-2026'
$env:HEATSHIELD_API_JWT_SECRET = 'fictional-quality-shared-key-not-for-production-2026'
$env:DJANGO_DATABASE_PATH = Join-Path $qualityOutput 'fictional-django.sqlite3'
$env:DJANGO_DEBUG = 'false'
$env:DJANGO_ALLOWED_HOSTS = 'localhost,127.0.0.1,testserver'
$env:HEATSHIELD_FLASK_API_URL = 'http://127.0.0.1:5000'
$env:COVERAGE_FILE = Join-Path $qualityOutput 'backend.coverage'
python -m coverage run --rcfile=quality/coverage-backend.ini -m pytest tests -q -W error -p no:cacheprovider --basetemp "$qualityOutput/pytest"
python -m coverage json --rcfile=quality/coverage-backend.ini -o "$qualityOutput/backend-coverage.json"
python -m coverage report --rcfile=quality/coverage-backend.ini
python scripts/check_coverage.py backend "$qualityOutput/backend-coverage.json"
$env:COVERAGE_FILE = Join-Path $qualityOutput 'django.coverage'
python -m coverage run --rcfile=quality/coverage-django.ini frontend/manage.py test frontend -v 1
python -m coverage json --rcfile=quality/coverage-django.ini -o "$qualityOutput/django-coverage.json"
python -m coverage report --rcfile=quality/coverage-django.ini
python scripts/check_coverage.py django "$qualityOutput/django-coverage.json"
python frontend/manage.py check
```

On Linux use `mktemp -d` and `export` for the equivalent environment variables;
the Python commands and configuration files are the same. The workflow contains
the complete Ubuntu invocation. Threshold checks report independent line and
branch metrics and remain **provisional** until an equivalent Linux run is
reviewed. Missing or incomplete coverage data fails even in provisional mode.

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

### Test-first evidence and regression baseline

The following historical TDD results distinguish the initial failing checks from
the same checks after implementation. They are retained assessment evidence for
isolated fictional databases, not additional tests to add to the current total.

| Technical area | Initial RED result | Original cases after implementation |
| --- | --- | --- |
| Database constraints | 10 expected failures, 33 passes | 43 passed; independent targeted verification covered 73 cases |
| Structured opening hours | 60 expected failures for unimplemented requirements | 60 passed |
| Immutable history and replacement writes | 31 failures, 29 passes | 60 passed; eight additional connection-refusal cases followed |
| Historical timestamp compatibility | 13 failures, 28 passes | 41 passed; nine shared-utility cases followed |
| Request services and explicit representations | 9 failures, 27 passes | 36 passed |
| Authentication, body limits and Unicode safety | 40 failures, 45 passes | 85 passed; security coverage subsequently grew to 185 cases |
| Database failures and private diagnostics | 28 failures, 11 passes | 39 passed; 46 additional boundary/contract cases followed |

Database constraint tests reproduced invalid stored values accepted through
SQLite. Missing structured columns represented unimplemented requirements, not
proof of a pre-existing validation defect. Architectural requirements and
reproduced functional failures were distinguished during review. Tests retained
their behavioural assertions; fixture/import changes preserve discovery, and
privacy tests now require sanitised failure metadata instead of raw exceptions.

The [database constraint](tests/test_database_integrity_constraints.py),
[migration](tests/test_database_integrity_migration.py) and
[Alembic/registration](tests/test_alembic_migrations.py) tests provide the
reproducible targeted checks. Combined `hs_0004` verification recorded 1,556
backend and 145 Django passes on 27 November 2026. It covered all six entities,
exact hours reconstruction, indexes/triggers/sequences, malformed UTF-8 and NUL
rejection, durable journals, WAL, rollback and fresh ORM equivalence. Historical
revision assertions remain pinned before the general upgrade-to-head check.

The recorded backend quality baseline is **2,024 backend tests**, including 44
quality-gate tests, and **145 Django tests**. The full backend suite uses strict
warning enforcement. Coverage measures line and branch execution independently;
see the [quality policy](docs/architecture.md#automated-quality-assurance) for
scope, provisional floors and Linux verification requirements. These local
results do not establish a hosted CI result or a demonstration-database upgrade.
The [benchmark record](docs/booking-index-performance.md) retains separate
original and implemented-index measurements and their reproduction command.

If Windows denies access to pytest's existing temporary directory, choose a
new directory for that run. Never reuse a database or backup directory as
`--basetemp`: pytest clears an existing base directory.

```powershell
$pytestTemp = Join-Path ([IO.Path]::GetTempPath()) ('heatshield-tests-' + [guid]::NewGuid().ToString('N'))
if (Test-Path -LiteralPath $pytestTemp) { throw 'Choose a new test directory.' }
python -m pytest -q -W error -p no:cacheprovider --basetemp "$pytestTemp"
```

`.github/workflows/tests.yml` runs checks on pull requests to `main`, pushes to `main` and manually triggered runs. Use the actual workflow result for the revision being reviewed as CI evidence; test counts and outcomes should be taken from that run, not assumed from a previous run.

## Documentation

- [API contract and integration](docs/api.md)
- [OpenAPI 3.0 specification](docs/openapi.json)
- [Application architecture](docs/architecture.md)
- [SQLAlchemy persistence design](docs/decisions/sqlalchemy-orm.md)
- [Booking index evidence and reproducible benchmark](docs/booking-index-performance.md)
- [Team collaboration rules](docs/collaboration.md)
- [Django interface notes](docs/frontend.md)
- [AI evaluation scenarios](docs/ai-evaluation.md)

Engineering evidence, review decisions and AI-use disclosures belong in the team's agreed assessment records, with links to the relevant commits, tests and review outcomes.

The API and OpenAPI documents describe current implementation behaviour. AI
evaluation and recorded-output documents retain their dated observations and
individual scenario statuses; unexecuted historical cases must not be treated
as current verified results. Team review records and academic AI-use declarations
remain part of the assessment evidence.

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
| `hs_0006` | Checked nullable archival timestamp on cooling centres |
| `hs_0007` | Optional centre address, postcode, paired WGS84 coordinates and location source |
| `hs_0008` | Optional current support postcode and private postcode-derived coordinates on requests |

The current head is `hs_0008`, directly following `hs_0007`. Upgrading an existing
database remains an explicit operator action. `hs_0005` raises open emergency
flags for current requests whose descriptions match its frozen word patterns.
`hs_0006` preserves those flags and staff decisions.

`hs_0007` validates the complete frozen archival schema and appends five nullable
columns. All historical centres start with unknown locations. No postcode lookup
is part of the upgrade. Rehearse on the backup copy using the procedure below
and verify both historical data and the registered head before upgrading a shared database.

`hs_0008` appends three nullable fields to support requests in one transaction.
Existing requests retain their town/city, area and versions. The new postcode
and coordinate fields start empty. The migration performs no lookup. Editors can
save the town/city, area and optional postcode together on an editable request.
Flask looks up a supplied postcode and can save it even if lookup fails. See the
[staff workflow](docs/frontend.md#current-support-location).

A local test database created with an earlier, unpublished `hs_0007` already
reports the same revision. Alembic will skip the updated checks on that file.
Use a fresh temporary database for testing. For data that must be retained,
preserve the file and rehearse the upgrade from a verified `hs_0006` backup.

**Back up an existing Flask database first.** Stop both development servers
and any other writers. Select the actual Flask business database, not Django's
staff database. The following PowerShell example uses SQLite's backup API,
which includes committed data held in a WAL file. The destination must not
already exist; use a separate backup filename and keep it unchanged.

```powershell
$flaskDb = 'C:\path\to\heatshield.sqlite3'
$backupDb = 'C:\path\to\heatshield-before-upgrade.sqlite3'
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
| Emergency flags, description revision and checked centre archival column | `hs_0006` |
| Archival schema plus five checked geographical fields on cooling centres | `hs_0007` |
| Centre location schema plus three checked geographical fields on support requests | `hs_0008` |

Each definition is frozen independently of current ORM metadata. Table count
alone is not sufficient. Registration rechecks the schema and
integrity under `BEGIN IMMEDIATE` in the same transaction as stamping, so a
schema changed after the initial inspection is refused. Unknown, incomplete
or already registered databases are rejected. Do not use Alembic `stamp`
directly to bypass verification. Registration of a historical schema does not
make its records compatible with the stricter checks; the upgrade validates
them separately.

**Apply outstanding revisions.** This also applies to databases already
registered at `hs_0001` through `hs_0005`; do not register them again. With a verified
backup and writers still stopped, run:

```powershell
python -m alembic -c alembic.ini -x "db=$flaskDb" upgrade head
if ($LASTEXITCODE -ne 0) { throw 'Upgrade failed; stop and inspect the diagnostic.' }
```

Alembic applies only outstanding revisions. `hs_0002` adds AI suggestions;
`hs_0003` validates the exact predecessor schema, stored capacity types,
request choices, foreign keys, integrity and request ID sequence before changing
the schema. Incompatible records produce a diagnostic naming the affected
field and count; no values are silently rounded, replaced or discarded.

The `hs_0003` integrity migration keeps foreign keys enabled throughout. It takes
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

The archival migration (`hs_0006`) validates the complete frozen `hs_0005` schema,
then uses transactional `ALTER TABLE ... ADD COLUMN` to append nullable
`deleted_at`. Existing values remain null; no centre or child table is rebuilt.
The named `ck_cooling_centres_archival` constraint permits a timestamp only when
the centre is closed, and requires a real canonical UTC date/time with millisecond
precision. Existing indexes, triggers, IDs, relationships, storage types and
sequences remain intact. The Alembic revision update shares the transaction;
failed schema changes or revision updates roll back completely. Startup never
repairs or migrates populated databases.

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
from alembic.config import Config
from alembic.script import ScriptDirectory

head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
path = Path(sys.argv[1]).resolve()
with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as database:
    if database.execute('SELECT version_num FROM alembic_version').fetchall() != [(head,)]:
        raise RuntimeError('Database revision must match the single current Alembic head.')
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
at the single current Alembic head. Compare the retained records with the rehearsal/backup and check
the request, booking, emergency-flag, centre archival, review and audit workflows before retiring the backup.
Restart Flask with its database configuration pointing to this same file.
These instructions and the isolated test results do not mean that the existing
demonstration database has been migrated.

**New empty Flask database:** select a new path explicitly before starting the
API, rather than relying on the default demonstration database path:

```powershell
$newFlaskDb = 'C:\path\to\new-heatshield.sqlite3'
if (Test-Path -LiteralPath $newFlaskDb) { throw 'Choose a new path or follow the existing-database procedure.' }
python -m alembic -c alembic.ini -x "db=$newFlaskDb" upgrade head
if ($LASTEXITCODE -ne 0) { throw 'Database creation failed; inspect the diagnostic.' }
python -m alembic -c alembic.ini -x "db=$newFlaskDb" current
```

This creates the current schema and records its revision in `alembic_version`.
Without `-x db=...`, Alembic uses the default Flask instance database (or
`HEATSHIELD_MIGRATION_DB` if set). Use `-x db=/path/to/new.sqlite3` to select
another new file explicitly. Application startup can also create a genuinely
empty database; use the validated registration command above to adopt that
schema into Alembic.

**A Flask database already registered at `hs_0001` through `hs_0005`:** use the
backup, `upgrade head` and verification procedure above. Do not run a registration
command or reset the database to resolve a startup mismatch.

**Earlier local archival prototypes.** A database with the provisional archival
revision, or with the archival column but no emergency flag table, falls outside
the released sequence. For disposable manual testing, keep the old file and
create a new database at a fresh path using the command above. If the data is
needed, stop writers, preserve a verified SQLite backup and rehearse a separately
reviewed conversion on a copy, checking records, flag backfill, relationships,
schema and integrity before considering any replacement. Stamping the current
head would skip the emergency schema and backfill.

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
