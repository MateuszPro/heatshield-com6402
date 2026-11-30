# Django report export verification

| Verification record | Actual result | Evidence reference |
|---|---|---|
| Focused automated tests | Not run | — |
| Full regression, quality and security checks | Not run | — |
| Browser and accessibility scenarios RE01–RE14 | Not run | — |
| Independent review and CI | Pending verification | — |

Record the revision, operating system, browser, date, actual outcome and evidence reference for each run. The objective is to verify that an authorised Django session downloads Flask's aggregate summary safely, including for an empty database and when the API fails. Use fictional residents and staff throughout.

## Isolated environment

Run from the repository root in a new Windows Git Bash terminal. Use the pinned project environment with Python 3.12 and the existing Node.js installation for the JavaScript regression suite. This worktree uses the neighbouring checkout's virtual environment. Keep this terminal for the commands below so both services inherit the same temporary signing configuration.

~~~bash
source ../heatshield-com6402/.venv/Scripts/activate
set +x
export PYTHON_DOTENV_DISABLED=1 PYTHONDONTWRITEBYTECODE=1
export DJANGO_DEBUG=false DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,testserver
export HEATSHIELD_MAPS_ENABLED=0 HEATSHIELD_AI_REVIEW_ENABLED=false
export HEATSHIELD_API_DOCS=0 HEATSHIELD_API_DOCS_INTERACTIVE=0
export DJANGO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export HEATSHIELD_API_JWT_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
report_work="$(mktemp -d -t heatshield-export-XXXXXXXX)" || exit 1
export REPORT_VERIFY_DIR="$(cygpath -am "$report_work")"
export DJANGO_DATABASE_PATH="$REPORT_VERIFY_DIR/test-django.sqlite3"
export HEATSHIELD_MIGRATION_DB="$REPORT_VERIFY_DIR/test-migrations.sqlite3"
export HEATSHIELD_FLASK_API_URL=http://127.0.0.1:5000
~~~

The two keys are generated for this shell and its child processes. Keep keys, passwords, session cookies, databases and raw request headers out of evidence. The automated integration tests create their own Flask databases and dispatch requests in-process. They do not require a running Flask or Django server.

## Automated checks

Run the four new modules first. They cover browser permissions and downloads, report validation, bounded transport and the real Flask reporting pipeline. The integration fixtures include deleted requests, preserved booking history and an active booking requiring reassignment. The route accepts GET with one supported format and a query of at most 128 ASCII bytes. HEAD and other unsupported methods should return 405 for signed-in staff. The transport limits both successful and unsuccessful upstream bodies to 16 KiB. Check that invalid parameters return 400, missing grants return 403, invalid upstream reports return 502 and an unavailable service returns 503.

~~~bash
python frontend/manage.py test \
  config.tests_report_export config.tests_report_export_validation \
  config.tests_report_export_transport config.tests_report_export_integration -v 2
~~~

Use the configured regression and quality commands below. Keep the two coverage databases and their reports separate. Record the outcomes from this revision. The dependency audit requires access to the vulnerability service.

~~~bash
python -m pip check
python -m ruff check --no-cache .
python scripts/check_format.py
python scripts/check_security.py --output "$REPORT_VERIFY_DIR/security.json"
python -m pip_audit --strict --progress-spinner off --format json \
  --output "$REPORT_VERIFY_DIR/dependency-audit.json"
node --test tests/swagger_request_policy.test.cjs tests/centre_map.test.cjs \
  tests/closure_impact.test.cjs tests/allocation_basemap.test.cjs \
  tests/allocation_flow_map.test.cjs

export COVERAGE_FILE="$REPORT_VERIFY_DIR/backend.coverage"
python -m coverage run --rcfile=quality/coverage-backend.ini -m pytest tests -q \
  -W error -p no:cacheprovider --basetemp "$REPORT_VERIFY_DIR/pytest"
python -m coverage json --rcfile=quality/coverage-backend.ini -o "$REPORT_VERIFY_DIR/backend-coverage.json"
python -m coverage xml --rcfile=quality/coverage-backend.ini -o "$REPORT_VERIFY_DIR/backend-coverage.xml"
python -m coverage report --rcfile=quality/coverage-backend.ini
python scripts/check_coverage.py backend "$REPORT_VERIFY_DIR/backend-coverage.json"

export COVERAGE_FILE="$REPORT_VERIFY_DIR/django.coverage"
python -m coverage run --rcfile=quality/coverage-django.ini frontend/manage.py test frontend -v 1
python -m coverage json --rcfile=quality/coverage-django.ini -o "$REPORT_VERIFY_DIR/django-coverage.json"
python -m coverage xml --rcfile=quality/coverage-django.ini -o "$REPORT_VERIFY_DIR/django-coverage.xml"
python -m coverage report --rcfile=quality/coverage-django.ini
python scripts/check_coverage.py django "$REPORT_VERIFY_DIR/django-coverage.json"
python frontend/manage.py check
git diff --check
~~~

## Manual setup

Use the same environment setup and a **fresh** manual directory. Choose two unused loopback ports. The examples use Flask `5515` and Django `8515`. Check `netstat -ano -p tcp` for listeners first and change these values if needed. Leave other local services running.

~~~bash
mkdir "$report_work/manual" || exit 1
export DJANGO_DATABASE_PATH="$REPORT_VERIFY_DIR/manual/staff.sqlite3"
export REPORT_FLASK_DB="$REPORT_VERIFY_DIR/manual/operations.sqlite3"
export REPORT_FLASK_PORT=5515 REPORT_DJANGO_PORT=8515
export HEATSHIELD_FLASK_API_URL="http://127.0.0.1:$REPORT_FLASK_PORT"
export DJANGO_DEBUG=true
python frontend/manage.py migrate --noinput
python frontend/manage.py shell --no-imports -c '
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
for name, groups in (
    ("export-editor", ["HeatShield Request Editors", "HeatShield Booking Editors"]),
    ("request-viewer", ["HeatShield Request Viewers"]),
):
    user = get_user_model().objects.create_user(username=name, is_staff=True)
    user.groups.set([Group.objects.get_or_create(name=g)[0] for g in groups])
'
winpty python frontend/manage.py changepassword export-editor
winpty python frontend/manage.py changepassword request-viewer
~~~

These are normal staff accounts in the new Django database. Enter their passwords privately. Start the Django verification server as a background job and the Flask verification server in the foreground. The seed adds fictional centres so a booking can be made later. There are initially zero requests and bookings.

~~~bash
python frontend/manage.py runserver "127.0.0.1:$REPORT_DJANGO_PORT" --noreload &
python - <<'PY'
import os
from pathlib import Path
from backend.heatshield_api import create_app
from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres

path = Path(os.environ["REPORT_FLASK_DB"])
if path.exists():
    raise SystemExit("Choose a fresh verification directory.")
app = create_app({"DATABASE": str(path)})
with app.app_context():
    seed_cooling_centres(get_session())
app.run(host="127.0.0.1", port=int(os.environ["REPORT_FLASK_PORT"]),
        debug=False, use_debugger=False, use_reloader=False)
PY
~~~

Open `http://127.0.0.1:8515/` (or the chosen Django port). Sign in as `export-editor`. Start with RE01 and RE07. After the empty check, use **New support request** to create a fictional open cooling-space request and **Book a cooling space** to book it at Cooling Centre A. Leave the postcode blank. On this fixture expect one open cooling-space request, one active booking, zero cancellations and zero reassignments. Run comparisons before making further changes. For RE05–RE06 use a separate private browser session as `request-viewer`. Run RE10 last.

## Manual record

| ID | Action | Expected result | Actual result / evidence |
|---|---|---|---|
| RE01 | Open the dashboard as `export-editor`. | **Export Reports**, **Download CSV** and **Download JSON** are visible. | Not run |
| RE02 | Select **Download CSV**. | `heatshield-summary.csv` downloads with header `metric,category,count` and 14 ordered data rows. | Not run |
| RE03 | Select **Download JSON**. | `heatshield-summary.json` downloads with `generated_at`, `requests` and `bookings`. | Not run |
| RE04 | Compare the two files against the unchanged one-request/one-booking fixture. | Totals, status and category buckets and the reassignment count agree with the fixture in both formats. | Not run |
| RE05 | Open the dashboard as `request-viewer`. | The request dashboard is available and export controls are absent. | Not run |
| RE06 | In that session, open `/reports/export/?format=csv` directly. | HTTP 403 with a staff-facing explanation and no attachment. | Not run |
| RE07 | Before adding operational data, download both files. | All expected buckets appear, with zero counts. JSON still has a valid generation timestamp. | Not run |
| RE08 | Inspect both complete files as text. | Only the fixed aggregate contract is present. There are no names, phone numbers, identifiers, individual rows or authentication details. | Not run |
| RE09 | Inspect the download **response** headers in the browser Network panel. | HTTP 200, expected media type, fixed attachment filename, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`. Errors carry the private headers without an attachment. | Not run |
| RE10 | Stop only this guide's foreground Flask service with Ctrl+C. Request another download as `export-editor` while Django remains running. | HTTP 503 with a retry message and a dashboard link. No file downloads. | Not run |
| RE11 | Disable JavaScript, reload and select each link. | Both downloads work through ordinary Django GET requests. | Not run |
| RE12 | Check a desktop viewport and a narrow mobile viewport. | Both labelled links remain usable and the section fits the viewport without horizontal scrolling. | Not run |
| RE13 | Navigate from the dashboard to each download using Tab, then activate with Enter. | Focus is visible on each link and Enter starts the requested download. | Not run |
| RE14 | Inspect request demand and centre occupancy after booking. Open the existing request and centre pages. | Both authorised panels reflect the fictional records and the existing workflows remain accessible. The ordinary dashboard request makes no summary export call (see the automated dashboard regression). | Not run |

After RE10, use `jobs` in the original terminal to identify the guide's Django job. Bring only that job to the foreground with `fg %<job-number>` and stop it with Ctrl+C. Close the verification shell. Retain only redacted evidence according to project practice.

## Evidence and limitations

- Capture the dashboard with both links, one pair of file contents/downloads on the unchanged fictional fixture, the direct-access rejection and the actual focused test summary. Record viewport and keyboard observations against RE12–RE13; a screenshot cannot establish the keyboard behaviour on its own.
- Each download reads a separate Flask snapshot. Concurrent changes can alter counts between downloads. JSON timestamps can differ on successive downloads, and CSV has no timestamp field.
- Coverage and in-process tests complement browser checks. They do not verify responsive rendering, browser download behaviour, remote deployment or a hosted CI run. Keep those outcomes pending until observed.

See the [Django integration contract](frontend.md#django-report-export-integration) and [configured CI workflow](../.github/workflows/tests.yml).
