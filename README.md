# HeatShield

## Project Overview

HeatShield is a group project for the COM6402 Agile Programming module at the University of Greater Manchester.

The project helps staff coordinate support during heatwaves. It covers support requests, cooling-space bookings and planned AI-assisted suggestions that require human review and approval.

The current implementation provides request and booking Flask APIs, staff login, group-based permissions and Django pages for support-request listing, search, details, status updates, cooling-centre availability and booking creation. The Flask backend also provides audited request and booking operations, centre closure and manual reassignment, exact duplicate reviews (US11), and aggregate JSON/CSV reporting (US15). Django cancellation, centre-closure, reassignment, duplicate-review and report-export controls remain separate frontend work; AI approval is not yet implemented.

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

The Flask URL must be an absolute HTTP or HTTPS URL with a valid hostname and port. Use ASCII/IDNA hostnames and percent-encoded paths. HTTP is allowed only for exact `localhost` or literal loopback IP addresses, including `127.0.0.1` and `[::1]`; these requests bypass environment proxies. Remote servers require HTTPS with normal certificate verification. Credentials, query strings, fragments and malformed URLs are rejected before a staff token is generated. Base paths are preserved when the endpoint path, such as `/api/centres` or `/api/requests`, is appended. The authenticated clients reject all redirects, including same-server redirects, and use five-second timeouts by default with standard HTTPS proxy support.

### 3. Django database and administrator

Django keeps users, groups and sessions in `frontend/db.sqlite3` by default, or in the configured `DJANGO_DATABASE_PATH`. Initialise the selected database and create a local administrator:

```powershell
python frontend/manage.py migrate
python frontend/manage.py createsuperuser
```

Flask owns a separate business database, normally `instance/heatshield.sqlite3`, containing support requests, centres, bookings, append-only audit records and immutable duplicate reviews. Django's authentication migrations do **not** migrate the Flask database. Flask creates missing base tables, then applies pending versioned SQLite migrations: v1 for audit logging and v2 for duplicate-review history. Startup rejects a newer database version before creating base tables; migrations recheck the version within their write transaction. Existing records are preserved, and repeated startup is safe. Future business-table changes still need explicit migrations. See the [API contract](docs/api.md).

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

The request client uses `issue_request_token()` for request permissions; the centre client uses `issue_booking_token()` for booking permissions. Each requires read access to its resource and returns a local 403 before any outbound call when that access is missing. `issue_api_token()` supplies combined permissions for consumers such as the reporting API, which requires both `requests:read` and `bookings:read`.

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

Request viewers can search locations and view details; request editors can
also update statuses. Search fields accept known town/city or area values,
not resident names or phone numbers. Flask performs the filtering. The
interface uses responsive cards on small screens and a table on larger screens.
Bootstrap is loaded from jsDelivr and needs an internet connection.
Use fictional local records only. Authenticated Flask request updates now create staff-attributed audit events. See the [frontend integration notes](docs/frontend.md).

Booking editors can create bookings on `/centres/`. Staff who also have request
access can select an eligible, unbooked cooling-space request; booking-only
editors can enter a request ID without seeing request details. Flask checks the
request, centre and capacity again when the form is submitted. See the
[frontend integration notes](docs/frontend.md#cooling-space-bookings) for details.

## Request and booking workflow

A new booking requires a `cooling_space` request with status `open` or `in_progress`. Other request statuses return HTTP 409 `request_not_bookable`.

While a request has an active booking, cancel that booking before changing the request category away from `cooling_space` or setting its status to `resolved` or `cancelled`. Otherwise the request update returns HTTP 409 `active_booking_conflict` and changes nothing. Cancelled booking history does not block these updates. Cancelling a booking releases its place once and leaves the request status unchanged; update the request separately when needed. See the [API contract](docs/api.md) for the transaction and error details.

## Centre closure, reassignment and auditing

Staff with `bookings:write` can close a centre using `POST /api/centres/{id}/close`, with no body or `{}`. Closure returns the centre with zero available places and flags its active bookings for reassignment. Cancelled history is unchanged. Repeating closure returns 200 without further events or timestamp changes.

Retrieve affected bookings with `GET /api/bookings?centre_id={id}&needs_reassignment=true` using `bookings:read`. Move one with `POST /api/bookings/{id}/reassign` and exactly `{"new_centre_id": 2}` using `bookings:write`. The booking must be active and flagged, its request must still be eligible, and the different destination must be open with capacity. A successful move returns the same booking ID, clears the flag and advances its timestamp. A repeated move returns 409 `invalid_reassignment`.

Booking creation/cancellation, request updates, closure and reassignment save their audit events in the same transaction as the business change. Audit failure rolls back the complete operation. Events use verified staff identity; private request edits record only changed field names, never resident details or tokens. No-op and rejected operations create no success events; request creation has no audit event.

This backend behaviour follows the currently agreed rules; the tutor's separate detailed centre-closure change request still needs to be checked when available. Automatic reassignment and centre reopening are outside this feature. The Django closure and reassignment controls are separate interface work.

## Testing

Use the project virtual environment and installed pinned dependencies. The project has **two separate test suites**; pytest alone is not the complete suite.

- **`tests/`:** pytest exercises Flask APIs, SQLite constraints/migrations, validation, permissions, audit privacy/rollback, request/booking consistency, closure, reassignment, request versions, duplicate-review history, aggregate reports and concurrent operations. It also covers Django token/client and request-interface behaviour. Tests use temporary databases and fictional data; no live API is needed.
- **`frontend/`:** Django's test runner discovers the current `config.tests` and `config.tests_integration` suites and future test modules under this directory. It uses real test users, groups, sessions and templates with isolated databases. Request and booking interface integration tests exercise real Flask routes through an in-process transport, while other transport tests use mocked responses. These are not browser or deployed live HTTP tests. Restricting pytest to `tests/` keeps the two runners separate.

Configure local environment variables first so Django settings can load. Tests use test-only API secrets where authentication is exercised. Running these suites does not require a live Flask server or seeding the development database.

The US11/US15 backend suites cover the implemented duplicate-review and reporting APIs. Flask migration tests exercise application startup through version 2 (immutable duplicate reviews), preserving version 1 audit history. See [the API contract](docs/api.md) for the current schema and deferred frontend integration.

Run both suites and the checks from the repository root:

```powershell
python -m pytest tests -q
python frontend/manage.py test frontend -v 1
python frontend/manage.py check
python -m pip check
git diff --check
```

For just the isolated health check:

```powershell
python -m pytest tests/test_health.py -q
```

Record actual results. `git diff --check` checks tracked diffs; inspect new untracked files separately for whitespace and unintended content. A passing mocked integration test does not establish that two deployed servers can communicate.

### Automated test workflow — US14

`.github/workflows/tests.yml` runs on pull requests targeting `main`, pushes to `main`, and manual dispatch. It uses official checkout/setup-python actions, Python 3.12, a fresh `requirements.txt` installation and fictional test-only environment settings. Separate steps run dependency checks, `pytest tests`, Django directory discovery and Django system checks; a failed command fails the job.

The workflow has been prepared and checked locally. A PR-triggered workflow run using Python 3.12 passed for commit `9c232a5` before the latest frontend integration. The newly integrated revision still needs its own successful workflow run, and an observed failing job remains an acceptance check. No real signing keys or repository secrets are needed. API contracts and deferred frontend ownership are documented in `docs/api.md`.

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
