# HeatShield

## Project Overview

HeatShield is a group project for the COM6402 Agile Programming module at the University of Greater Manchester.

The project helps staff coordinate support during heatwaves. It covers support requests, cooling-space bookings and planned AI-assisted suggestions that require human review and approval.

The current implementation provides a booking API, booking validation, staff login, group-based API permissions, support-request pages and a Django page showing cooling-centre availability and creating bookings. The support-request API supplies the requests used by bookings and uses the shared staff permission checks. AI approval, audit logging, centre closure and reassignment, duplicate detection and reports are planned for later development. The Django interface does not yet provide a booking cancellation form.

## Team Members

- Mateusz
- Jude
- Andre

## Local Development Setup

Run commands from the repository root. Use the existing virtual environment if it is already configured. The commands below are for setting up a local development database, not a test database.

### 1. Repository and environment

You need Git and a Python installation compatible with the pinned packages in `requirements.txt`.

For a fresh checkout, open PowerShell and run:

```powershell
git clone https://github.com/MateuszPro/heatshield-com6402.git
cd heatshield-com6402
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```

In Git Bash, activate the same environment with:

```bash
source .venv/Scripts/activate
```

Install the existing pinned dependencies without changing their versions:

```powershell
python -m pip install -r requirements.txt
```

### 2. Environment variables

For a new setup, copy `.env.example` to `.env`. Keep an existing `.env` rather than overwriting it. Replace the two secret placeholders with separate, randomly generated values.

| Variable | Purpose |
| --- | --- |
| `DJANGO_SECRET_KEY` | Django's own signing key, including its session-related security. It is not the Flask API signing secret. |
| `HEATSHIELD_API_JWT_SECRET` | Shared signing secret: Django signs staff API tokens with it and Flask verifies them using the same value. |
| `DJANGO_DEBUG` | Local development setting; the example uses `true`. |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated Django host names; the local example uses `127.0.0.1,localhost`. |
| `HEATSHIELD_FLASK_API_URL` | Optional Flask base URL, without `/api`; defaults to `http://127.0.0.1:5000`. Remote destinations require HTTPS. |
| `DJANGO_DATABASE_PATH` | Optional separate Django user/session database, such as `instance/heatshield-django-demo.sqlite3`. |

Both applications load the repository-root `.env`. If they run in separate environments, set the **same** `HEATSHIELD_API_JWT_SECRET` in both. Keep it separate from `DJANGO_SECRET_KEY` and do not send it to the browser. Never commit or share the real `.env`, include it in review archives, or copy its contents into documentation. `.env.example` contains placeholders and non-secret local defaults only.

The Flask URL must be an absolute HTTP or HTTPS URL with a valid hostname and port. Use ASCII/IDNA hostnames and percent-encoded paths. HTTP is allowed only for exact `localhost` or literal loopback IP addresses, including `127.0.0.1` and `[::1]`; these requests bypass environment proxies. Remote servers require HTTPS with normal certificate verification. Credentials, query strings, fragments and malformed URLs are rejected before a staff token is generated. Base paths are preserved when `/api/centres` is appended. The authenticated client rejects all redirects, including same-server redirects, and retains the five-second timeout and standard HTTPS proxy support.

### 3. Django database and administrator

Django keeps users, groups and sessions in `frontend/db.sqlite3` by default, or in the configured `DJANGO_DATABASE_PATH`. Initialise the selected database and create a local administrator:

```powershell
python frontend/manage.py migrate
python frontend/manage.py createsuperuser
```

Flask owns a separate business database, normally `instance/heatshield.sqlite3`, containing support requests, centres and bookings. Django's authentication migrations do **not** migrate the Flask database. Flask currently creates missing tables with `CREATE TABLE IF NOT EXISTS`; this does not migrate an existing table to a changed schema. See the follow-up requirements in the [API contract](docs/api.md).

### 4. Request and booking groups and staff accounts

Once Django is running, sign in at `http://127.0.0.1:8000/admin/` with the administrator account. The local developer or deployment administrator is responsible for provisioning accounts and groups.

1. Under **Groups**, create these exact names:
   - `HeatShield Booking Viewers`
   - `HeatShield Booking Editors`
   - `HeatShield Request Viewers`
   - `HeatShield Request Editors`
2. Under **Users**, create the required staff accounts with passwords. For demonstrations, use fictional accounts.
3. Set both **Active** and **Staff status** for each account that needs the staff interface.
4. Assign the appropriate groups. Booking viewers receive `bookings:read`; booking editors receive both `bookings:read` and `bookings:write`. Request viewers receive `requests:read`; request editors receive both `requests:read` and `requests:write`. Staff can belong to request and booking groups together; permissions are combined. Editor access takes precedence within each pair of groups.

The mapping uses these exact group names, not Django's model-permission checkboxes. These groups do not themselves grant permission to administer Django users. A **superuser also needs the relevant request or booking group**; superuser status does not bypass API permissions. Booking membership alone does not grant request access, and request membership alone does not grant centre or booking access. Active staff with none of these groups can log in, but token generation is refused with HTTP 403.

No public registration or separate user-management system is required. The request interface uses the same staff groups and Flask verifies each request permission.

### 5. Fictional cooling centres

Seed the local Flask business database with the existing command:

```powershell
python -m flask --app backend.heatshield_api:create_app seed-centres
```

This adds fictional Cooling Centre A (10 places, open), B (15 places, open) and C (8 places, closed). Repeating the command does not add another centre with the same name. Availability is calculated from active bookings, so existing bookings affect the displayed count.

### 6. Start Flask and Django

Use two terminals, each at the repository root with the same virtual environment activated and the environment variables configured.

**Flask terminal:**

```powershell
python -m flask --app backend.heatshield_api:create_app run --port 5000
```

**Django terminal:**

```powershell
python frontend/manage.py runserver 8000
```

| Address | Purpose |
| --- | --- |
| `http://127.0.0.1:5000/api/health` | Public Flask health check. |
| `http://127.0.0.1:8000/login/` | Staff login. |
| `http://127.0.0.1:8000/admin/` | Administrator account and group setup. |
| `http://127.0.0.1:8000/` | Staff home page. |
| `http://127.0.0.1:8000/requests/` | Staff support-request list, search and filters. |
| `http://127.0.0.1:8000/requests/<id>/` | Request details and status update for authorised editors. |
| `http://127.0.0.1:8000/centres/` | Staff cooling-centre availability, retrieved from Flask on the server. |

Log in with an active staff account in a booking group to view centres. Logout uses the existing CSRF-protected POST form. Flask protects the request, centre and booking APIs with a Bearer token; opening those API URLs directly in a browser without a token returns HTTP 401. Request listing, search and filtering require `requests:read`; creating or updating a request requires `requests:write`. A valid token without the endpoint's permission returns HTTP 403. The health check remains public.

Booking editors can create bookings on `/centres/`. Staff who also have request
access can select an eligible, unbooked cooling-space request; booking-only
editors can enter a request ID without seeing request details. Flask checks the
request, centre and capacity again when the form is submitted. See the
[frontend integration notes](docs/frontend.md#cooling-space-bookings) for details.

Request viewers can search locations and view details; request editors can
also update statuses. Search fields accept known town/city or area values,
not resident names or phone numbers. Flask performs the filtering. The
interface uses responsive cards on small screens and a table on larger screens.
Bootstrap is loaded from jsDelivr and needs an internet connection.
Use fictional local records only; staff-attributed audit logging remains
outstanding. See the [frontend integration notes](docs/frontend.md).

## Request and booking workflow

A new booking requires a `cooling_space` request with status `open` or `in_progress`. Other request statuses return HTTP 409 `request_not_bookable`.

While a request has an active booking, cancel that booking before changing the request category away from `cooling_space` or setting its status to `resolved` or `cancelled`. Otherwise the request update returns HTTP 409 `active_booking_conflict` and changes nothing. Cancelled booking history does not block these updates. Cancelling a booking releases its place once and leaves the request status unchanged; update the request separately when needed. See the [API contract](docs/api.md) for the transaction and error details.

## Testing

Use the project virtual environment and installed pinned dependencies. The project has **two separate test suites**; pytest alone is not the complete suite.

- **`tests/`:** pytest exercises Flask APIs, SQLite constraints, validation, request and booking permissions, cancellation, competing bookings and request/booking consistency in both concurrent operation orders. Flask fixtures use temporary SQLite databases and fictional data. Token tests also check a Django-issued token against Flask using fictional user/group objects.
- **`config.tests` and `config.tests_integration`:** Django's test runner exercises real Django test users, groups, sessions, login and templates with an isolated test database. Integration tests include real Flask routes backed by a temporary database through mocked HTTP transport; they are not live HTTP or browser tests.

Configure local environment variables first so Django settings can load. Tests use test-only API secrets where authentication is exercised. Running these suites does not require a live Flask server or seeding the development database.

Run the focused ID regressions, both suites and the checks:

```powershell
python -m pytest tests/test_booking_id_validation.py -q
python -m pytest -q
python frontend/manage.py test config.tests config.tests_integration -v 1
python frontend/manage.py check
git diff --check
```

For just the isolated health check:

```powershell
python -m pytest tests/test_health.py -q
```

Record actual results. `git diff --check` checks tracked diffs; inspect new untracked files separately for whitespace and unintended content. A passing mocked integration test does not establish that two deployed servers can communicate.

### Record test-first and refactoring evidence

For each feature, keep genuine evidence of the red–green–refactor steps in that feature's pull request. Each developer is responsible for recording evidence for their own work:

1. **Red:** Add or update a focused test before the implementation. Run the test and record the command, the failing result and why that failure was expected.
2. **Green:** Make the smallest change that satisfies the test. Run the same test again and record its passing result.
3. **Refactor:** Refactor without changing the behaviour, then rerun the focused test and both project test suites. Record what changed and link to the relevant diff or commit, together with the actual passing results.

In the pull request, include the branch or commit, Python and pytest versions, commands run and the test summary for each step. Attach terminal output, screenshots or CI log links that show the actual red, green and post-refactor runs. Do not invent or recreate results after the fact, and do not include secrets from `.env` in evidence.

## Architecture and Collaboration

- Flask provides the backend REST API; Django provides the staff-facing interface.
- All Flask business operations share one SQLite database through `get_db()`; Django has a separate authentication database.
- Each developer works on a separate feature branch, and changes require testing and peer review before merging.
- [API contract](docs/api.md): implemented functionality and planned integration contracts.
- [Collaboration rules](docs/collaboration.md): team review and Git workflow.
