# Django support request interface

## Local frontend and API integration

The Django pages are served at `/requests/` (list, search and filters) and
`/requests/<id>/` (request details and status update). `/` is the staff
dashboard. Django's `config.api` service uses Python's standard-library
`urllib` to exchange JSON with Flask at `HEATSHIELD_FLASK_API_URL` (default
`http://127.0.0.1:5000`). The shared URL validation requires HTTPS for remote
servers, bypasses proxies for loopback HTTP and rejects redirects.

The centre workspace uses booking permissions for availability and closure, and
`centres:write` for management. Emergency history and staff decisions use the
separate Flask request permissions. The dedicated Django emergency interface
is tracked in [PR #41](https://github.com/MateuszPro/heatshield-com6402/pull/41).

## Audit Trail

Active staff in **HeatShield Audit Viewers** can open **Audit Trail** in the
workspace navigation or visit `/audit/` directly. Audit-only staff land there
after sign-in. Membership is assigned in Django administration. Superusers
need the same group. The server issues a five-minute `audit:read` JWT for the
protected Flask GET, including for staff who also have operational groups.
Removing the group stops new audit requests through Django. Flask accepts an
already-issued token until expiry.

Filter by action, entity, record ID, staff ID or UTC date range. **Apply
filters** starts at the first page. **Refresh** repeats the current selection,
and **Reset filters** returns to the unfiltered list. **Inspect** opens
`/audit/<event_id>/`. The comparison shows approved before and after values
and changed-field names. It tells staff when the historical states cannot be
confirmed as complete. A displayed staff ID has the expected numeric format.
Account lookup is unnecessary for viewing historical attribution. **Back to audit
trail** preserves both the filters and page. Query parameters carry these
selections, so staff should treat filtered URLs as internal.

The server renders labelled filters, keyboard-accessible links and horizontally
scrollable tables on narrow screens. The Django audit pages enforce the same
2,048-byte raw query limit as the Flask list endpoint. A page that contradicts
the selected filters or the documented ordering displays a retrieval error.
Error responses tell staff when to check
filters, sign in or retry. Audit responses use Django's never-cache headers and
`Referrer-Policy: no-referrer`. Tokens stay in server-side HTTP requests.

With the test environment from the README, run the focused verification from
the repository root:

```text
python -m pytest tests/test_audit_reader_api.py tests/test_audit_representation.py tests/test_openapi_contract.py -q -W error -p no:cacheprovider
python frontend/manage.py test config.tests_audit config.tests_audit_integration -v 1
```

## Staff login

The login page uses a desktop split-screen layout: a deep teal branded panel
with the HeatShield mark and the local skyline/sun artwork, beside a warm ivory
area containing a compact, centred form. Django's authentication, CSRF token,
`next` redirect and staff-only checks are unchanged. The form has labelled
username and password fields, an accessible password visibility toggle, and no
registration, recovery or remember-me controls. Below 992px the branding and
form stack into a single column with visible focus indicators.

The support-request frontend uses:

- `GET /api/requests` to list and filter requests.
- `GET /api/requests/<id>` to read one request.
- `POST /api/requests` to create a request.
- `PATCH /api/requests/<id>` to change a request's status.

The detail page retrieves the requested record by ID, displays the
description and converts timestamps to Europe/London time.
Staff with booking-viewer or booking-editor access also see active bookings
and their centres, using `GET /api/bookings?request_id=<id>` and
`GET /api/centres`. Missing booking access never grants access to booking data;
loading failures are shown rather than treated as empty bookings.

The request list uses a table on larger screens and stacked request cards on
smaller screens. Both layouts show the same status and priority labels.
Keyboard users can use the skip link to reach the main content.
Results are paginated in Django after fetching the existing Flask response,
with ten requests per page. Pagination is not a backend data-volume limit.

For form searches and filters, Django sends the supported
`q`, `category`, `status`, `priority` and `area` parameters to Flask and renders
the returned results. The interface search form itself uses POST, keeping
search input out of the browser URL. The search box suggests known town/city
and area values; before forwarding `q`, Django checks the unfiltered records
and forwards only a canonical known location (an exact match or a unique
partial match), even when that location contains digits or also appears in a
resident's name. Area filters are selected from known areas. Arbitrary search
text that does not resolve to a known location is not forwarded to Flask.
Flask searches location fields, not resident names or telephone numbers. Area
filters remain supported as required by US05.
Filter choices are drawn from the unfiltered request list even after another
filter is applied, so areas and location suggestions remain available when a
filtered search returns no results. The detail page's "Back to all requests"
link resets the filters; browser Back returns to the previous page and may ask
to resubmit a filtered form. Pagination links contain an opaque identifier;
the associated filters stay in the staff session, not the URL. Recent filtered
views are retained separately, so another tab can apply different filters.
An expired filtered view must be applied again.

## Possible Duplicate Requests (US11)

Active staff in **HeatShield Request Viewers** or **HeatShield Request
Editors** see possible matches and review history on the request detail page.
Django reads the candidate IDs and their versions from
`GET /api/requests/<id>/duplicate-candidates`. It uses the protected
individual request endpoint for up to ten candidates per page. Each card
shows the request ID, town or city, category, status and creation time.
A link opens the associated request. The section explains the criteria
Flask applied to the pair and keeps the candidate's telephone number and
free-text notes out of the comparison.

Flask compares visible open or in-progress requests in the same category.
Resident names and towns or cities are NFC-normalised, case-folded and
compared after collapsing whitespace. Phone comparison removes spaces,
parentheses and hyphens. Country codes and leading zeroes remain significant.
Only Flask determines which pairs qualify.

Request editors tick the confirmation for the displayed pair and select
**Accept Match** or **Reject Match**. Django checks write access on the
CSRF-protected POST and sends
`candidate_request_id`, `decision`, `expected_request_updated_at` and
`expected_candidate_updated_at` to `POST /api/requests/<id>/duplicate-reviews`.
The two version strings come from the displayed pair. Django compares them
with the fetched details and passes them unchanged. A change during lookup
requires a fresh review. Flask checks both versions again when recording the
decision. HTTP 201 confirms a new decision, and HTTP 200 confirms an exact
replay. Both requests, their versions and bookings remain intact.

Django uses five-minute, server-side JWTs scoped to `requests:read` for
these lookups and `requests:write` for the decision. A missing, changed
or unverifiable candidate has no decision controls. A history failure also
withholds the controls until staff can inspect existing decisions. A GET
response above 1 MiB or a decision receipt above 64 KiB fails validation.

History comes from `GET /api/requests/<id>/duplicate-reviews`. Flask supplies
the decision, staff identifier, timestamp and `is_current` flag. Editing
either request moves the previous decision into history. A pair can appear
again if it still matches. Flask omits deleted counterparts from the
surviving request's history. Each new decision and its `duplicate.reviewed`
audit entry share a transaction. Reading this section requires only
`requests:read`. The separate Audit Trail retains its own access rules.

After a submission, staff can inspect the refreshed candidates and history.
Flask returns HTTP 409 with `stale_review` when either version changed,
`duplicate_review_conflict` when a different decision already exists for
the pair of versions, or `not_duplicate_candidate` when the pair no longer
qualifies. If the connection fails after submission, check history before
deciding again. Django sends each confirmed POST once. A lost response can
follow a successful commit.

The reads use separate Flask snapshots. Django checks the source and
candidate versions before rendering, and a concurrent review can remove a
candidate between reads. If Flask reports that the source disappeared or its
read access was denied, Django discards the previously fetched source details.
Request details and decision responses carry `Cache-Control: no-store`.

### US11 automated verification

On 30 November 2026 the local checks used the existing Python 3.12 project
environment. Django's test runner isolated staff accounts, and the in-process
Flask fixtures isolated requests, bookings, decisions and audits. The seven
Django–Flask integration tests include a lost response after commit, two
staff submitting opposing decisions, and deletion during a detail-page read.

| Focused command from the repository root | Passed |
| --- | ---: |
| `python frontend/manage.py test config.tests_duplicate_review config.tests_duplicate_review_api config.tests_duplicate_review_integration -v 1` | 29 |
| `python -m pytest tests/test_duplicate_reviews.py tests/test_duplicate_integrity.py tests/test_duplicate_review_concurrency.py -q -W error -p no:cacheprovider --basetemp .cache/us11-checks/flask-focused` | 119 |
| `python frontend/manage.py test config.tests_report_export config.tests_report_export_transport config.tests_report_export_validation config.tests_report_export_integration -v 1` | 25 |

The full regression commands below use the existing test runners. Use a
fresh repository-local output directory for each run's pytest scratch files
and separate coverage data files for backend and Django.

```powershell
$env:COVERAGE_FILE = '.cache/us11-checks/backend.coverage'
python -m coverage run --rcfile=quality/coverage-backend.ini -m pytest tests -q -W error -p no:cacheprovider --basetemp .cache/us11-checks/backend-suite
python -m coverage json --rcfile=quality/coverage-backend.ini -o .cache/us11-checks/backend-coverage.json
python scripts/check_coverage.py backend .cache/us11-checks/backend-coverage.json
$env:COVERAGE_FILE = '.cache/us11-checks/django-complete.coverage'
python -m coverage run --rcfile=quality/coverage-django.ini frontend/manage.py test frontend -v 1
python -m coverage json --rcfile=quality/coverage-django.ini -o .cache/us11-checks/django-coverage.json
python scripts/check_coverage.py django .cache/us11-checks/django-coverage.json
node --test tests/swagger_request_policy.test.cjs tests/centre_map.test.cjs tests/closure_impact.test.cjs tests/allocation_basemap.test.cjs tests/allocation_flow_map.test.cjs
```

| Full local suite | Passed | Application line coverage | Application branch coverage |
| --- | ---: | ---: | ---: |
| Backend pytest | 3,112 | 99.06% | 97.48% |
| Django | 382 | 95.10% | 90.19% |
| JavaScript | 100 | — | — |

Local quality checks included `python -m pip check`,
`python -m ruff check --no-cache .`, `python scripts/check_format.py`,
`python scripts/check_security.py`, `python frontend/manage.py check` and
`git diff --check`. All passed. Bandit found 29 existing reviewed exceptions
and zero new findings. The installed-dependency check
(`python -m pip_audit --strict --progress-spinner off --cache-dir .cache/us11-checks/audit-cache --format json --output .cache/us11-checks/dependency-audit.json`)
found zero known vulnerabilities across 72 packages.

Desktop and mobile viewport checks in a browser, peer review, hosted CI and
merge remain pending.

## Creating support requests (US07f)

The dashboard and request list offer **New support request** to active staff
in the `HeatShield Request Editors` group. `/requests/new/` enforces this
membership on both GET and POST; Django superusers also need the group because
superuser status alone does not grant Flask request permissions. There is no
resident registration or login.

The form accepts the resident's name, phone, town/city, area, category,
priority (medium by default), and optional description. It checks required
fields, choices, lengths and telephone format before sending one authenticated
`POST /api/requests`. Flask remains authoritative for validation, persistence,
IDs, status and timestamps. On success Django redirects to the new detail page;
refreshing that page does not repeat the POST. Form and Flask validation errors
preserve the entered values. If a timeout, connection failure, unexpected
response or server error makes the outcome uncertain, staff must check the
request list before trying again; Django does not automatically retry.

To test locally, use fictional data and the setup in the README. Sign in as an
active request editor, create a request from either button and confirm the
detail page, request list and dashboard count. The Cancel link returns to the
list without saving. A request viewer should not see the buttons and cannot
open or submit the creation page. Run automated checks with
`python frontend/manage.py test config` and `python -m pytest tests -q`.

### Current support location

Enter the town/city and area where the resident currently needs support. The
postcode is optional. When staff supply a postcode, Flask sends the canonical
postcode alone to Postcodes.io for an approximate position. A blank postcode
allows creation without a lookup. An unrecognised postcode and a temporary
provider failure have separate messages. Either can leave a valid postcode saved
without coordinates.

Request viewers can open the support location panel on the detail page. On an
open or in-progress request, editors can review and save the town/city, area and
postcode together. Staff enter the local names themselves. Saving an unchanged
postcode with an available position reuses its coordinates. Retry is available
when the postcode has no position. Confirmed removal clears the recorded
postcode and coordinates and retains the town/city and area.

The panel distinguishes saved values from unsaved input and shows validation
errors beneath the affected field. After a stale edit, review the current state
before submitting again. An unchanged save leaves the request version alone.
Resolved and cancelled requests have read-only locations. If a write times out,
check the saved record before trying again. The client never repeats a write
automatically.

Location writes and request creation with a postcode use a 20-second transport
timeout to cover the bounded three-second lookup, SQLite lock waits and local
transport overhead. Other operations keep their existing timeout. Postcodes
and approximate positions are private. The panel has no resident map, and staff
should keep location details out of AI-visible free text.

## Editing and deleting support requests

Request editors see **Edit request** and **Delete request** on the support
request detail page. Both actions require membership of
`HeatShield Request Editors`; the views enforce this on every request, and
superusers also need the group. Viewers keep read-only access. The detail page
loads one record through `GET /api/requests/{id}`; it does not download the
collection to find it.

The edit form pre-fills the resident name, phone number, description, category
and priority from the current record. Status and support location keep their
existing separate workflows and are not changed by this form. Django validates
the five fields before any API call, then sends `PATCH /api/requests/{id}` with
those fields and the exact `expected_request_updated_at` displayed on the form.
Flask remains authoritative for validation, audit history, emergency detection
and business rules.

If the request has changed since it was opened, Flask returns
`409 request_changed`. Nothing is saved. Django shows the latest request
information, keeps the staff member's proposed values in the form and updates
the hidden version only for a new, explicit submission after review. It never
retries with a fresh version automatically. An unchanged submission reports
that no changes were made and does not write an audit event. A changed
description runs the existing emergency-language assessment; a new open flag
appears on the detail page exactly as it does for any other request.

Deletion uses a separate confirmation page that explains the soft delete:
the request disappears from lists, search, dashboard totals and reports, while
its audit, duplicate-review and booking history are kept. Confirmation is
required, the form is CSRF-protected and Django sends
`DELETE /api/requests/{id}?expected_request_updated_at=...` with the reviewed
version. Flask refuses deletion when the request has an active booking or an
open emergency flag, and the page explains which limit applied. A stale deletion
shows the latest record and asks for confirmation again; nothing is deleted and
no write is retried.

A timeout, server error or unreadable reply is treated as an uncertain outcome:
Django refreshes the request instead of reporting success or retrying. Updated
categories and deletions appear in the request list and dashboard on the next
read because both are built from Flask data.

## Cooling centre lifecycle management

The existing `/centres/` workspace includes **Current centres** and **Archived
centres** filters. Current centres include open, full and temporarily closed
centres. Archived cards retain their centre names, hours and capacity, show a
neutral Archived badge and offer no booking, editing, closure or reopening
controls. Historical booking and audit records remain in Flask.

An administrator provisions the exact Django group **HeatShield Centre Managers**
and assigns it only to authorised active staff. It grants `centres:write` through
the existing general JWT issuer. Staff must additionally belong to **HeatShield
Booking Viewers** or **HeatShield Booking Editors** to enter the centre workspace.
Centre management never implies booking-write or support-request permissions,
and superuser status grants no automatic API claims. Creation, editing, reopening
and archiving use a narrowly scoped centre-write token. Reads use the existing
booking token; closure and booking/reassignment remain booking-editor actions.
Both Django routes and Flask endpoints enforce their own permissions.

| Staff action | Django page | Flask operation |
| --- | --- | --- |
| Add centre | `/centres/new/` | `POST /api/centres` |
| Edit centre | `/centres/<id>/edit/` | `PATCH /api/centres/{id}` |
| Reopen centre | `/centres/<id>/reopen/` | `POST /api/centres/{id}/reopen` |
| Archive centre | `/centres/<id>/archive/` | `DELETE /api/centres/{id}` |
| Archived list | `/centres/?archived=true` | `GET /api/centres?archived=true` |

Creation and editing reuse one form template built on `base.html`, the existing
HeatShield stylesheet, Bootstrap controls and shared card/button styles. The form
contains centre name, area, capacity and native opening/closing time inputs. Both
times must be present or absent; ordinary, overnight and equal times preserve
the existing canonical `opening_hours` string. Blank optional fields become null.
The API independently validates values and rejects capacity below current active
occupancy, including reassignment-flagged bookings.

Editing compares submitted values with a signed snapshot of the values displayed
when the form opened and sends only changed fields. The snapshot is bound to the
centre ID and expires after an hour; an invalid/expired form must be reloaded.
It is not an optimistic lock: edits to different fields preserve omitted values,
while concurrent edits to the same field retain the API's last-write-wins
behaviour for ordinary metadata. Coordinate replacements additionally check the saved location context. An unchanged form sends no empty PATCH and creates no audit event.

Reopening and archival have explicit CSRF-protected confirmation pages. Reopening
clears outstanding reassignment flags on active bookings still at the centre.
Their places and original booking details are preserved. To reconcile legacy
flags at an already-open centre, a Centre Manager with booking-read access can
visit `/centres/<id>/reopen/`, check the centre name and confirm. Opening the
page only reads the record. After submission the refreshed queue excludes the
resolved bookings. Repeating the operation after clearance creates no audit events.
Archival explains removal from operational lists, preservation of history
and the absence of application restoration. The archive action is offered only
for a closed centre whose active booking count was successfully confirmed as zero.
If occupancy cannot be loaded, the card hides the action and direct archival URLs
refuse to proceed. Flask rechecks closure and occupancy inside its write
transaction, so a stale interface cannot authorise an unsafe archive.

Successful writes use post-redirect-get feedback. Validation and conflict errors
retain form values and provide fixed, clear messages. A timeout, unavailable API,
unexpected status or malformed success response is an uncertain outcome: Django
warns staff to verify current state and never automatically retries the write.
Archival success requires an exact empty HTTP 204 response. Archived details
remain readable through the API, but ordinary lifecycle changes are refused.

Focused verification uses isolated fictional Django/Flask databases and includes
real staff-group token issuance, lifecycle transactions, audit rollback, preserved
flagged/cancelled bookings, CSRF, permission boundaries and response-loss handling:

```text
python frontend/manage.py test config.tests_centre_management config.tests_integration.BookingInterfaceIntegrationTests config.tests_integration.DjangoFlaskIntegrationTests config.tests_integration.FlaskTransportPolicyTests config.tests_integration.RequestTransportPolicyTests -v 1
```

No business database is accessed directly by the Django interface. Existing
booking/reassignment panels, occupancy indicators and shared visual design are
preserved. Browser demonstration and the complete regression suites remain
separate verification activities.

## Closure impact workspace

From **Cooling centres**, select the closure impact action on a current centre. Access requires one booking-read group and one request-read group, including the corresponding editor groups. The selected source determines whether staff are exploring a prospective closure or reviewing an existing closure. Recalculate explicitly to read fresh data.

The impact cards and priority coverage use every affected active booking as their population. The separate eligible-coverage figure shows how many of the eligible bookings could receive places. The priority-flow diagram and its textual table include the unallocated outcome. The detailed rows distinguish ineligibility, exhausted capacity and an unavailable operational destination. Unknown distances require manual location suitability assessment. A known value rounded to zero is displayed as “Under 0.04 mi”, a conservative upper bound that includes coincident positions.

Select **Optimised** or **Greedy** to inspect each complete plan from the same read. The comparison uses measured solver times, visible counts and rounded geographical values. The simulator displays miles (mi) in the summary, recommendations, comparison and technical mean. Conversion occurs only after the API's 100-metre privacy rounding; the solver and API retain metres. Two decimal places in miles distinguish adjacent published rounding bins without revealing unrounded distances. The technical mean is derived from the published total and rounded again before conversion. Displayed totals are rounded independently of individual distances. Percentage comparisons require a comparable known booking population and a difference visible at the published precision. The expandable technical details explain each algorithm and its counters. The responsive tables and both plans are available without JavaScript. Local detail filters enhance navigation without changing the headline population.

**Geographical allocation flows** uses the existing Google Maps browser configuration. Staff can pan and zoom the basemap. The HeatShield layer marks stored centre positions, draws arrows towards the proposed destinations and labels their incoming counts. Thicker arrows indicate more proposed bookings. The arrows describe centre-to-centre allocations. Booking distances use resident-to-destination positions and are approximate straight-line measures. The centre key includes destinations without a stored position. The schematic remains available when the interactive map cannot load or JavaScript is disabled.

Switching plans updates HeatShield's layer from the two plans in the same snapshot. The basemap opens at a general area obtained from the ordinary centre directory. HeatShield keeps the selected centres, booking counts and distance information on the staff page. Google receives ordinary map service requests for the visible area as staff pan and zoom. The separate centre map and centre-card previews continue to use the configuration described below.

Use the authorised request link to inspect the booking and the existing reassignment section to make a fresh manual decision. Prospective closure alone does not flag a booking. Reopening clears the outstanding flags at that centre. If a centre's status or availability changes, a booking is moved or cancelled, or a request changes, revisit the live records and recalculate as needed. Read-only staff can inspect the full analysis. Booking editors can submit a move through the existing form.

## Centre locations and maps

Enter the street address and postcode, then choose **Find location**. The
preview shows an approximate position, which can differ from the building
entrance. Check the marker or open the Google Maps link. To move the pin,
open **Advanced location settings**, enter both coordinates and preview the
correction. Tick **I confirm this location is correct** and choose
**Confirm location**. Save the centre to apply the confirmed position.
Looking up or previewing a position leaves the stored centre unchanged.

Editing the address or postcode invalidates the previous preview. Changing
either coordinate requires reviewing the corrected position before confirming
it. Staff can cancel an unsaved preview and keep the saved location, or
deliberately remove the saved location and save the change. Changing the
address or postcode on save still clears an old position unless staff confirm
its replacement. If another staff member moves or clears the saved point
before removal completes, the save reports a conflict. Reload the centre and
review the current location before deciding whether to remove it.

The same form actions work with JavaScript disabled. The Google Maps link
remains available when a preview cannot load. A postcode lookup failure
still permits saving the address and postcode or previewing a manual location.

Both the list and map workspace require booking-read membership. The textual
list remains available when the map cannot load. Centres with valid positions
offer an on-demand card preview, a Google Maps search link and directions
to the centre. If one centre has malformed location data, its card marks the
location as unavailable and omits the links and marker. Its status, occupancy
and availability remain visible, and staff can still book or reassign places.
A malformed operational response still prevents the list from being used.
Google chooses the origin after staff open directions. HeatShield does not access
browser geolocation. [Google Maps URLs](https://developers.google.com/maps/documentation/urls/get-started).

### Configure and run Google Maps locally

Use the team-supplied feature checkout, or an integrated release containing
the centre location feature and migration `hs_0007`.
Each person can use their own Python environment, two persistent local SQLite
databases and a fictional staff login. The interactive map needs JavaScript
and network access to Google. Live postcode lookup needs network access from
Flask to Postcodes.io. The application already includes the map loader.

#### Choose a browser key

| Option | How to set it up |
| --- | --- |
| Personal Demo Key | Sign in with an eligible personal Google Account, open Google's guide, choose **Get a Demo Key** and accept the demo terms. Place the resulting key in your private `.env`. This evaluation option supports maps and markers without entering billing information. Google Workspace accounts are ineligible and location restrictions apply. Use `DEMO_MAP_ID` for this prototype. [Google's Demo Key guide](https://developers.google.com/maps/documentation/javascript/demo-key) · [Demo Project terms](https://cloud.google.com/terms/maps-platform/demo-project-terms) |
| Authorised shared team key | Ask the university or team project owner to authorise this assessment, the people using the key and the exact Django origins. Obtain the restricted browser key and JavaScript map ID through the owner's approved private channel. Use your own HeatShield staff login. The owner retains control of access, quotas, billing and revocation. If demo credentials are offered, the owner must also check the Demo Project terms for the intended use. [Maps Platform terms](https://cloud.google.com/maps-platform/terms) · [Key security guidance](https://developers.google.com/maps/api-security-best-practices) |
| Standard Google Cloud key | In an authorised billing-enabled project, enable **Maps JavaScript API** and create an API key under **APIs & Services → Credentials**. Set **Application restrictions → Websites** and **API restrictions → Restrict key → Maps JavaScript API**. Under **Google Maps Platform → Map Management**, create a map ID of type **JavaScript** and copy its ID. Use a dedicated development key and configure quotas before testing. Standard usage can incur charges. [API setup](https://developers.google.com/maps/documentation/javascript/get-api-key) · [Create a map ID](https://developers.google.com/maps/documentation/javascript/map-ids/get-map-id) |

For a website-restricted key, allow `http://127.0.0.1:8000` if you follow
the commands below. Add `http://localhost:8000` separately only if you
also use that address. HeatShield requests origin-only authorisation, so
match the scheme, hostname and port of the **Django page** without a route
such as `/centres/map/`. The public test map ID `DEMO_MAP_ID` can also be
used with a standard key during development. The key authorises API use;
the map ID enables features including advanced markers.
[Google's loader options](https://developers.google.com/maps/documentation/javascript/load-maps-js-api) · [Advanced marker requirements](https://developers.google.com/maps/documentation/javascript/advanced-markers/start)

#### Configure the checkout

1. From the repository root, create and activate a Python 3.12 virtual
   environment. On Windows use `py -3.12 -m venv .venv`, then
   `source .venv/Scripts/activate` in Git Bash or
   `.\.venv\Scripts\Activate.ps1` in PowerShell. On macOS or Linux use
   `python3.12 -m venv .venv` and `source .venv/bin/activate`.
2. Install the pinned dependencies in that environment:

   ```text
   python -m pip install -r requirements-bootstrap.txt
   python -m pip install -r requirements.txt
   ```

3. For a **fresh checkout**, the following command creates a private root
   `.env` from the example and replaces both signing placeholders with
   independent random values without displaying them. It refuses to overwrite
   an existing file. If you already have a `.env`, retain it and edit only
   the required local settings.

   ```text
   python -c "from pathlib import Path
   from secrets import token_urlsafe
   import os
   os.umask(0o077)
   template = Path('.env.example').read_text(encoding='utf-8')
   for placeholder in ('replace-with-a-unique-django-secret', 'replace-with-a-separate-shared-api-secret'):
       template = template.replace(placeholder, token_urlsafe(48))
   with Path('.env').open('x', encoding='utf-8') as config_file:
       config_file.write(template)"
   ```

4. Edit the three entries **in that root `.env`**. Enter your authorised
   browser key after `HEATSHIELD_GOOGLE_MAPS_API_KEY=`. For a project-specific map ID,
   replace `DEMO_MAP_ID` with that JavaScript map ID.

   ```dotenv
   HEATSHIELD_MAPS_ENABLED=1
   HEATSHIELD_GOOGLE_MAPS_API_KEY=
   HEATSHIELD_GOOGLE_MAPS_MAP_ID=DEMO_MAP_ID
   ```

Keep the example's local defaults for these instructions:
`DJANGO_DEBUG=true` for development static files,
`DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost`,
`HEATSHIELD_FLASK_API_URL=http://127.0.0.1:5000` and
`DJANGO_DATABASE_PATH=instance/heatshield-django-demo.sqlite3`.
Use a normal shell without inherited test overrides or
`PYTHON_DOTENV_DISABLED=1`. Django loads the root `.env` during settings
initialisation. An already exported variable takes precedence. Restart Django
after editing the file. Browser keys are visible to the browser when used;
keep real values out of Git, shared patches, screenshots and diagnostics.

#### Initialise the databases and start both servers

Run these commands once from the root of a fresh checkout, before starting
Flask. Alembic and the default Flask factory select the same persistent
business database when no database override is set. Django uses the
separate staff database configured above. For an existing populated Flask
database, follow the [backup and versioned upgrade procedure](../README.md#versioned-flask-database-migrations)
first.

```text
python -c "from pathlib import Path; Path('instance').mkdir(exist_ok=True)"
python -m alembic -c alembic.ini upgrade head
python -m alembic -c alembic.ini current
python frontend/manage.py migrate
```

With the current schema, Alembic should report `hs_0008 (head)`. Create
a fictional **local staff account** on first setup and choose its password
at the prompt. On subsequent runs, reuse that account.

```text
python frontend/manage.py shell -c "from django.contrib.auth import get_user_model; from django.contrib.auth.models import Group; u=get_user_model().objects.create_user(username='map_reviewer', is_staff=True); u.groups.add(*(Group.objects.get_or_create(name='HeatShield '+n)[0] for n in ('Centre Managers','Booking Editors','Request Editors')))"
python frontend/manage.py changepassword map_reviewer
```

An active staff member in `HeatShield Booking Viewers` can read the list and
map (`bookings:read`). Adding `HeatShield Centre Managers` permits lookup,
creation and location editing (`centres:write`). The example uses
`HeatShield Booking Editors` for booking read/write, closure and reassignment,
and `HeatShield Request Editors` to create fictional requests. Map access
requires explicit group membership even for a Django superuser.

Use two terminals at the repository root with the same virtual environment
activated. Start Flask in terminal one:

```text
python -m flask --app backend.heatshield_api:create_app run --no-reload --host 127.0.0.1 --port 5000
```

In terminal two, check what normal Django startup loaded, then start Django:

```text
python frontend/manage.py check
python frontend/manage.py shell -c "from django.conf import settings as s; from config.centre_locations import map_configuration; print('Maps enabled:', s.HEATSHIELD_MAPS_ENABLED, '| Key present:', bool(s.HEATSHIELD_GOOGLE_MAPS_API_KEY), '| Map ID present:', bool(s.HEATSHIELD_GOOGLE_MAPS_MAP_ID), '| Interactive configuration accepted:', bool(map_configuration()))"
python frontend/manage.py runserver 127.0.0.1:8000 --noreload
```

The four indicators should be `True` for interactive testing. They confirm
local configuration loading and syntax. The browser check below verifies
provider authorisation and marker rendering. Open
`http://127.0.0.1:5000/api/health`, then sign in at
`http://127.0.0.1:8000/centres/` as `map_reviewer`.

#### Manual location checks

Use a fictional centre name such as **Assessment Hall**. For a repeatable
live lookup, use the public venue postcode `SW7 2DD` from the Science Museum's
visitor information. For the other two markers, use distinct fictional test
points such as `51.5000, -0.1800` and `51.5040, -0.1720` so all three can be
selected independently. [Science Museum visitor information](https://www.sciencemuseum.org.uk/visit)

| Action | What to verify |
| --- | --- |
| Add a fictional centre with a positive capacity and no location. Edit it and select **Find location** using a public venue's full UK postcode. | The form shows **Location found**, an approximate marker and a Google Maps link. Another tab still shows the saved centre without a location. |
| Confirm the preview and save. Open **Show map preview** on its card, then **View on Google Maps** and **Get directions**. | The card loads its marker on demand. The search and directions link to the saved centre. Directions specify only the destination. Capacity and availability are unchanged. |
| Enter a different point under **Advanced location settings** and select **Correct location**. Then confirm and save. Separately change the postcode, discard a preview and remove a saved location. | The preview moves before confirmation. The saved manual point shows **Confirmed location**. Changing the postcode invalidates a previous confirmation. Discard leaves a previously saved point intact when its address and postcode are unchanged. Removal takes effect on save. |
| Create three located centres: open with available places, open with capacity zero, and closed. Visit `/centres/map/`. | The workspace shows **Open**, **Full** and **Closed** markers. Select each marker, inspect its centre information and focus its directions link. Check keyboard navigation and a narrow viewport. An unlocated centre remains in the textual list; archived centres are absent from the operational workspace. |
| In the root `.env`, set `HEATSHIELD_MAPS_ENABLED=0` and leave `HEATSHIELD_GOOGLE_MAPS_API_KEY=` empty. Restart Django in the same clean environment. | The startup check reports the flag, key presence and interactive configuration as `False`. Lookup and manual confirmation still work. Located centres retain their keyless Google Maps links, the workspace offers the textual list, and an open centre without a location can still receive a booking or reassignment. Restore your private settings and restart Django to resume interactive testing. |

Use fictional centre details in evidence. Capture the rendered interface only.
The first two steps verify the embedded form and card markers; successful
postcode lookup or an external directions page alone does not verify the
interactive provider.

#### Troubleshooting the map

| Symptom | Check and action |
| --- | --- |
| The configuration check reports `False` | Check the root `.env` for this checkout, the exact variable names and `HEATSHIELD_MAPS_ENABLED=1`. Supply both the browser key and a JavaScript map ID. A test shell can disable dotenv or override values, even with an empty setting. Start a fresh shell, activate the environment and restart Django. Use the boolean check above without printing settings. |
| All indicators are true but Google rejects the credential | Check the provider's error **name**. For a standard key, confirm the key, billing, enabled Maps JavaScript API and API restriction in the owning project. For a referrer error, check the exact Django origin, including its port; `localhost` and `127.0.0.1` are separate hosts. [Google's error reference](https://developers.google.com/maps/documentation/javascript/error-messages) |
| Maps stop after earlier successful use | A personal Demo Key can reach its daily limit; service resumes the following day. For a team or standard project, ask the owner to check usage and quotas before authorising changes. Use the textual list and external links meanwhile. [Demo Key limits](https://developers.google.com/maps/documentation/javascript/demo-key) |
| The base map fails, or advanced markers are unavailable | Use a supported browser with JavaScript enabled. Check network access to Google and use `DEMO_MAP_ID` for local testing or the project's JavaScript map ID. The frame falls back if the provider fails to load, times out or reports that advanced markers are unavailable. [Advanced markers](https://developers.google.com/maps/documentation/javascript/advanced-markers/start) |
| **Find location** fails while saved maps work | Check Flask health, the staff groups, the full postcode and Flask's connection to Postcodes.io. An unknown postcode or a provider outage still permits manual entry and saving the centre without a location. |

The sandbox runs with an opaque origin. Some browser and referrer combinations
may still be refused by the provider. Keep the frame CSP, `allow-scripts`
sandbox and website/API restrictions in place. In that case record the
fallback outcome and use the keyless links. Only approved centre display
information enters the map frame. Resident records, session credentials and
booking details stay outside it.

To check a missing key independently of the off switch, leave the key blank,
set `HEATSHIELD_MAPS_ENABLED=1` and restart Django. The enabled indicator
should be `True` and interactive configuration accepted should be `False`.
The same fallback should remain available.

For deterministic checks, run `node --test tests/centre_map.test.cjs`. Run
`python frontend/manage.py test config.tests_centre_location config.tests_centre_management`
in the [isolated quality environment](../README.md#automated-quality-checks)
with dotenv disabled, the map flag set to `0` and no exported Google key.

## Emergency review (US10c)

Flask detects emergency flags, orders requests and stores review history in
the schema introduced by `hs_0005`. Django presents that history and submits
staff decisions through the emergency endpoints.

- `GET /api/requests` supplies `description_revision` and `emergency`. Django
  validates these fields together and accepts older responses that omit both.
  Django sends `GET /api/requests?emergency=open` only when staff select the
  emergency filter and the response has demonstrated support.
- `GET /api/requests/<id>/emergency-flags` supplies the newest-first history.
  The endpoint is called only when request records contain the emergency
  fields, avoiding repeated calls to an unavailable route.
- `POST /api/emergency-flags/<id>/close` sends exactly `outcome`, `note` and
  `expected_request_updated_at`. Django never sends a staff identity, review
  time or description revision.
- The request list shows an accessible emergency-review indicator only for open
  flags and preserves the order returned by Flask. The emergency filter combines
  with the existing location, category, status and priority filters and is
  retained by the existing opaque filter view. If it returns no results, the
  selection stays visible with "Clear filters" and "Show all requests", so the
  filter can always be removed. When the database has no requests at all, the
  filter is still available and produces the ordinary empty state locally,
  without calling an emergency endpoint an older backend may not provide.
- The detail page shows the warning, matched groups as readable staff labels
  (for example "Explicit emergency" rather than `explicit_emergency`), raised
  time, raised description version and an accessible warning when the
  description has since changed. The wording is fixed to the agreed proposal
  and states that HeatShield does not contact emergency services or give
  medical advice.
- Emergency history is progressively disclosed. It shows reviewer identity,
  decision time, description revision and note, with a warning when a decision
  covers an older description version. Notes are rendered as escaped text and
  are never exposed in the list or ordinary request response.
- Request editors see the escalation/dismissal form; viewers see history only.
  Server-side group membership, CSRF, form validation and the API client enforce
  the same restriction. Notes are trimmed and must be 1–500 characters.
- While a flag is open, the interface blocks approving an AI suggestion and
  resolving or cancelling the request. Deletion is backend-only and Django has
  never exposed a delete control, so no deletion interface was added. The
  backend `409 emergency_review_required` is also handled. Editing and rejecting
  AI suggestions and other permitted operations remain available.
- If the request changes while an editor is recording a decision, the current
  request and history are reloaded, the staff note and chosen outcome are kept,
  and the refreshed version is shown with an explanation. Nothing is retried
  automatically: the editor must review the updated request and submit the
  decision again, and the new version is sent only by that explicit submission.
  If the flag has closed in the meantime, the note is not saved and the page
  says so.
- Stale-request, already-closed, unavailable-history and permission errors are
  shown explicitly. An API failure is never displayed as “no emergency flags”,
  and a failed close is never reported as saved.
- When the backend does not supply emergency fields, the interface states that
  emergency review is unavailable with the connected backend and does not
  repeatedly call unsupported endpoints. No production mock responses or new
  feature flag were added.

The original browser checks in this change used a separate local mocked API. An
additional independent pre-merge check ran this branch against PR #38
(`fe92b97`) with `hs_0005` on isolated disposable databases. It covered the real
open-flag list and filter, readable group labels in the banner and history,
revision/note history, viewer restrictions and the empty-database filter, with
no horizontal overflow at 1440/768/390/320 or console errors. These observations
apply to the pre-merge browser checks.

The original frontend verification included 38 new tests in
`config.tests_emergency`. The complete Django suite (186 tests), backend suite
(1,579 tests), `manage.py check` and `pip check` passed in that run.
The branch was refreshed onto the merged US09, US10b and structured
opening-hours work before this run. The mocked browser checks covered 1440, 768,
390 and 320 px, the open and closed states, viewer restrictions, validation and
a stale-request response, with no horizontal overflow or console errors.

## AI-assisted triage (US08c integration)

The request detail page keeps the original request separate from the AI review
section. A suggestion is a recommendation, not a medical assessment or an
approved decision. The interface displays its source as either recorded AI
output or a team-written test fixture; missing category or priority is shown
as "Not assessed". A missing description prevents generation.

The interface is disabled by default (`HEATSHIELD_AI_REVIEW_ENABLED` is false)
and leaves manual request and booking workflows available. It now targets the
final Flask contract in `docs/api.md` and `docs/openapi.json`, including the
US08b decision endpoints and US10b safeguards. Keep it disabled until the
integration evidence below has been reviewed for the deployment concerned.
No live AI service is configured: generation uses Flask's recorded-output or
test-fixture adapter only.

The client requests all suggestions with
`GET /api/ai/suggestions?request_id=<id>`, retaining the API's newest-first
order. It requires the exact `{"count", "results"}` list shape and validates
each suggestion's `request_updated_at`, `safety_flags`, version fields and
`staff_values` before rendering it. Reviewed suggestions are read-only. A
duplicate generation conflict is resolved by finding the pending suggestion in
the list and retrieving it by ID. Review history shows status, reviewer, review
time and rejection reason; original values, staff amendments and effective
values can be expanded separately.

The section uses the modern HeatShield card, typography and colour tokens. The
category and priority approval will apply, plus the support option for staff
action, are summarised before approval. The output source remains visible next
to the review status. The original suggestion and staff amendments are collapsed,
and the edit and reject actions are progressively disclosed. Review-history
entries are collapsed and labelled by suggestion number and status.

Edits are partial. A blank choice means "no change"; the explicit "Use AI value
(clear)" choice sends JSON `null` to restore the AI value. Every PATCH,
approval and rejection carries `expected_edited_at`, copied from the exact
`edited_at` on the page. The view blocks a write when that visible version is
already stale, and surfaces Flask's `409 suggestion_changed` when another
staff member edits between the read and the write. Flask keeps the AI's
original values unchanged and records staff amendments in nullable
`staff_values`; a non-null staff value takes precedence for category and
priority. If every staff value is cleared, Flask returns `staff_values: null`,
which the client confirms as a successful clear rather than a failed edit.

Approval shows the effective category and priority and requires two explicit
confirmations. It sends `safety_review` with exactly those values. A flagged
suggestion additionally requires a staff-entered support option before
approval; the warning explains that flags are prompts, not proof that
unflagged text is safe. Approval applies only category and priority to an open
or in-progress request, checks the assessed request version and active booking
rules, and never changes request status or creates a booking. Booking editors
may use the existing centres page afterwards; a failed booking leaves the
approval in place. Contact details in AI-written text are displayed by Flask
as `[email removed]` or `[phone number removed]`, with the stored text kept.

Request viewers can read suggestions. Request editors can generate, edit,
approve and reject them. Flask remains authoritative: its validation,
permissions, audit records and version checks are not weakened by the forms.
Conflict codes such as `suggestion_not_ready`, `suggestion_flagged`,
`safety_review_mismatch`, `request_changed` and `active_booking_conflict` are
shown as staff messages with a manual next step. On `request_changed`, staff
reject the stale suggestion and ask for a fresh assessment.

Failed or unavailable AI reads do not disable manual actions. Write failures
with uncertain outcomes are never retried automatically: further AI actions
in that session are blocked until the latest suggestion state can be retrieved.
Generating is different when Flask answers `503 ai_unavailable` or
`502 ai_invalid_response`: Flask returns these before saving anything, so the
outcome is known. Staff see that the AI failed and to continue managing the
request manually, and nothing is blocked (US10a). A timeout, another server
error or an unreadable reply while generating is still treated as uncertain.
If an edit, approval or rejection receives a successful write response but
the updated state cannot be confirmed, the interface distinguishes that from
a rejected write and asks staff to refresh and verify the suggestion, request
and booking status before acting again. Edit confirmation also checks that
the returned staff values match the submitted amendments. A refresh alone
cannot guarantee that a delayed server operation will never finish.

Run the mocked client tests with
`python frontend/manage.py test config.tests_ai_review`. Mocked tests do not
demonstrate Flask integration or a live AI service. In-process Django-to-Flask
tests in `config.tests_integration` use isolated fictional SQLite databases
and cover generation, partial edits and clearing, stale versions, flagged
approval, rejection and regeneration, masked legacy text, request-scoped JWTs
and approval without a booking.

## Security and integration limitations

The pages require active Django staff and the `HeatShield Request Viewers` or
`HeatShield Request Editors` group. Django issues short-lived request-scoped
tokens with the authenticated staff ID. Flask verifies `requests:read` for
listing and `requests:write` for updates, including manually submitted forms.
Editors receive both permissions; viewers receive read access only.

Resident information is displayed on both list and detail pages. Keep the
applications bound to loopback for local development, use fictional data only,
and do not treat these development settings as production-ready.

Actual status changes now persist a US06b audit event with the verified staff
identity in the same transaction as the request update. Audit failure rolls
both back; no-op or rejected updates create no success event. Existing booking
restrictions remain enforced by Flask. The statuses `open`, `in_progress`,
`resolved` and `cancelled` remain subject to wider team agreement.

Bootstrap 5.3.3 CSS and JavaScript are loaded from jsDelivr with Subresource
Integrity attributes. Internet access is needed for those assets; the custom
stylesheet now supplies the HeatShield design tokens, compact components,
responsive layouts and login split-screen, alongside smaller branding details.

## Django Report Export Integration

On the staff dashboard, **Export Reports** provides **Download CSV** and
**Download JSON** links. Both are keyboard-accessible, wrap on narrow screens
and work with JavaScript disabled. An ordinary dashboard load requests only
the existing authorised US12 panels. Each download initiates a new snapshot.

An active staff account must belong to **HeatShield Request Viewers** or
**HeatShield Request Editors** and also to **HeatShield Booking Viewers** or
**HeatShield Booking Editors**. Both the controls and the download require
`requests:read` and `bookings:read`. Superuser status alone confers neither
grant. Django checks membership again on the next request.

Use `GET /reports/export/?format=csv` or `GET /reports/export/?format=json`.
Supply exactly one format. The raw query is limited to 128 ASCII bytes.
Django uses a five-minute server-side staff JWT restricted to those two reads
to request `/api/reports/summary` from Flask. The transfer uses the configured
API timeout and rejects redirects. Both success and error bodies are limited
to 16 KiB. A download is released only after the complete UTF-8 response has
passed media-type, structure, count and consistency checks.

CSV contains the header `metric,category,count` and 14 ordered aggregate rows.
JSON contains the UTC generation timestamp and the request and booking totals
and breakdowns. An empty dataset has the complete schema and zero counts.
Soft-deleted requests are excluded and historical bookings are retained.
The export contract has no resident names, telephone numbers, locations,
descriptions or individual records. Tokens and upstream headers stay on the server.

The browser receives an attachment named `heatshield-summary.csv` (`text/csv`,
UTF-8) or `heatshield-summary.json` (`application/json`). Both downloads and
errors carry `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`
and `Referrer-Policy: no-referrer`. Staff sign-in follows the usual redirect.
Insufficient permissions return 403 and invalid parameters return 400. Only
GET is supported, including a 405 response to HEAD. CSRF middleware can reject
an unsafe method before the view. An unverifiable upstream response returns
502, a service or connection outage returns 503, and an upstream permission
denial returns 403. Errors have no attachment.

After configuring isolated test settings, run the feature tests from the
repository root:

```bash
python frontend/manage.py test config.tests_report_export config.tests_report_export_transport config.tests_report_export_validation config.tests_report_export_integration
```

The [verification guide](report-export-verification.md) provides the Git Bash
setup, regression commands, manual scenarios and results record.

## Staff dashboard (US07d and US12)

At `/`, Django reads `GET /api/reports/demand` server-side for active staff with
a request-viewer or request-editor grant. A booking-viewer or booking-editor
grant in addition enables a separate `GET /api/reports/occupancy` call. Each
token contains only the read grant for its report. Booking-only staff see the
existing 403 page with a link to Cooling centres. Staff without either grant
see the request-access message. Anonymous visitors are directed to sign in.

The outstanding card counts open and in-progress requests. The completed card
counts resolved requests. Each retains its filtered request-list links. Open
share is the open percentage of outstanding requests. Resolution rate is
resolved divided by all non-cancelled requests, rounded to the nearest whole
percent with ties to even. An empty denominator gives a zero open share or an
unavailable resolution rate. Soft-deleted requests are excluded throughout.

* **Demand by area and category.** Each row distinguishes the outstanding count
  from the total across all statuses. Areas are grouped within their town or city
  and ordered by outstanding demand. Missing place names are labelled explicitly.
  All known categories and the unknown category remain visible even at zero.
* **Age of outstanding requests.** Staff see the average and oldest elapsed time
  since creation among open and in-progress requests, with the valid sample and
  exclusion counts. Missing, invalid, date-only and future creation times still
  contribute to request counts. No valid sample displays **Not available**.
  A genuine zero displays **0 s**. This is the proposed interpretation of waiting
  time for US12. Team agreement is pending.
* **Cooling-centre occupancy.** Each current centre shows its open/closed status,
  capacity, active bookings, available places and occupied percentage. A flagged
  active booking still occupies one place. Closed centres have zero bookable
  places. Zero capacity gives an unavailable percentage. An excess keeps its
  actual percentage and an **Over capacity** label. The panel links to the
  existing centre management and booking page.

Each panel displays its own UTC snapshot time. **Refresh dashboard** fetches
fresh figures. Empty request and centre lists have explicit messages.
A failed occupancy read leaves available demand figures visible with a warning.
If demand fails, the page returns its mapped error status and can still display
a separately authorised occupancy result. Malformed data produces a verification
message. The dashboard and error responses use `Cache-Control: no-store`.

Tables have row and column headings, text counts and focusable, scrollable
regions for narrow screens and long lists. All entries remain accessible
without JavaScript.

## Cooling-space bookings

The `/centres/` page displays current Flask centre capacity and availability.
Area and opening hours show "Not provided" when the API returns no value.
The page counts active bookings from its existing bookings read. Centre cards
and the dashboard use the same occupied percentage, rounded to one decimal
place. The visual gauge stops at 100% and its accessible value text gives the
actual occupancy, including any excess. Labels follow the active locale. CSS and
numeric ARIA attributes use a decimal point. Zero capacity displays an unavailable
percentage. Centre and booking data are separate reads and may briefly differ
if bookings change between them. A failed booking read displays an unavailable
message.
Booking editors can submit a request and an open centre with available places.
With request-viewer or request-editor access, staff can select from cooling-space
requests that are open or in progress and do not already have an active booking.
Booking-only editors instead enter a request ID; they are not given access to
request details. Booking viewers can see centres but cannot submit bookings.

Django sends the two IDs to `POST /api/bookings` using a booking-scoped staff
token and redirects back to refreshed availability after success. These
selections are only a convenience: Flask validates permissions, eligibility,
duplicates and availability atomically at submission time. If a connection
fails during submission, the page warns that the outcome is unknown; check
the booking before retrying.

### Booking management and cancellation

Staff with `bookings:read` can open **Bookings** in the workspace navigation.
The page lists active and cancelled bookings from `GET /api/bookings`, including
bookings flagged for reassignment. Flask applies the filters: booking status,
cooling centre and reassignment requirement. Unknown, repeated or unsupported
filter values are rejected before any API call. Centre names come from the
current and archived centre lists, so historical bookings keep a readable name.
Each row links to `/bookings/<id>/` and shows the support request ID, centre,
status, reassignment state and created and updated timestamps in UK local time.
The list is a table on desktop and cards on narrow screens; empty and
filtered-empty results have separate messages.

The detail page shows the booking and centre availability, the linked support
request when the staff member also has `requests:read`, and the timestamps.
Cancellation is available only to **HeatShield Booking Editors** and only for an
active booking. It requires an explicit confirmation checkbox, is a
CSRF-protected POST, and is reachable from the active-booking section of the
support request detail page. Django sends `PATCH /api/bookings/{id}` with
exactly `{"status": "cancelled"}` on the staff member's behalf; the browser never
receives a token.

Flask remains authoritative: it frees the place, keeps the cancelled row and
audit record, and leaves the support request at its current status. Dashboard
occupancy and centre availability are read again from Flask, so the freed place
appears immediately on the next page load. Cancelling an already cancelled
booking shows a no-change message and does not write again. When Flask returns a
confirmed error, staff see a safe message. A timeout, server error or
unreadable reply is treated as an uncertain outcome: the page refreshes the
booking and asks staff to verify before retrying, because Flask may already have
completed the cancellation. Booking-only staff see the request ID but no request
details, and viewers cannot cancel.

### Centre closure and manual reassignment (US07e)

Booking editors can close an open centre from `/centres/` after explicitly
confirming that its active bookings will be flagged for reassignment. Django
uses `POST /api/centres/{id}/close`; Flask closes the centre and marks affected
active bookings. **Bookings needing reassignment** lists active bookings with
an unresolved flag. Each row shows the current centre and its open or closed
status, or **Unavailable** if the centre details cannot be matched. An open
centre can appear here if its legacy flags have yet to be reconciled.

Editors select a booking and a different, open centre with space. Changing the
booking updates the destinations and clears an invalid selection. Without
JavaScript, **Show destinations** refreshes the choices before submission. The
form explains when there is no alternative and disables the move. Django
rechecks the choices on submission and sends valid moves to
`POST /api/bookings/{id}/reassign`. Flask validates the state again under the
write lock and records the move. Cancellation, manual reassignment and
reopening all remove resolved bookings from the refreshed queue.

If a closure or reassignment request times out or returns a server error, the
page does not report success. It redirects to refresh the current centre and
booking information and tells staff to verify the result before retrying,
because Flask may have completed the operation before the connection failed.
Loading errors for eligible requests and affected bookings are reported in
their respective sections. Automatic reassignment is not performed.

For local setup, group provisioning and run commands, see the
[README local setup](../README.md#local-development-setup).

### Isolated booking and reassignment demonstration (PowerShell)

This creates separate fictional-data databases and leaves existing databases
and `.env` untouched. Open PowerShell in the repository root and first ensure
ports 15000 and 18000 are free; if either is occupied, do not stop an
unrelated process:

```powershell
.\.venv\Scripts\Activate.ps1
Get-NetTCPConnection -State Listen -LocalPort 15000,18000 -ErrorAction SilentlyContinue
```

If the port check shows no listeners, run the following in the same terminal.
It refuses to reuse an existing demonstration directory. Keep the existing
`.env` file: Django and Flask load it automatically.

```powershell
$demo = Join-Path (Get-Location) 'instance\us07c-review'
if (Test-Path $demo) { throw "Demo directory exists; choose a new path rather than overwrite it." }
New-Item -ItemType Directory -Path $demo | Out-Null
$env:DJANGO_DATABASE_PATH = Join-Path $demo 'django.sqlite3'
$env:US07C_FLASK_DATABASE = Join-Path $demo 'flask.sqlite3'
$env:HEATSHIELD_FLASK_API_URL = 'http://127.0.0.1:15000'
$env:DJANGO_DEBUG = 'true'
python frontend\manage.py migrate
if ($LASTEXITCODE -ne 0) { throw "Django migration failed." }
python frontend\manage.py createsuperuser --username us07c-review
if ($LASTEXITCODE -ne 0) { throw "Staff account creation failed." }

@'
import os
import sys
sys.path.insert(0, "frontend")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from config.api_tokens import issue_request_token
from backend.heatshield_api import create_app
from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres

staff = get_user_model().objects.get(username="us07c-review")
for name in ("HeatShield Booking Editors", "HeatShield Request Editors"):
    staff.groups.add(Group.objects.get_or_create(name=name)[0])
app = create_app({"DATABASE": os.environ["US07C_FLASK_DATABASE"]})
with app.app_context():
    seed_cooling_centres(get_session())
response = app.test_client().post(
    "/api/requests",
    headers={"Authorization": "Bearer " + issue_request_token(staff)},
    json={"resident_name": "Fictional Resident", "phone_number": "07700 900123",
          "town_city": "Bolton", "area": "Town Centre",
          "category": "cooling_space", "priority": "high"},
)
if response.status_code != 201:
    raise RuntimeError(f"Creating the fictional request failed: HTTP {response.status_code}")
print("Fictional request and centres are ready.")
'@ | python -
if ($LASTEXITCODE -ne 0) { throw "Demo data setup failed." }
python -c "import os; from backend.heatshield_api import create_app; create_app({'DATABASE': os.environ['US07C_FLASK_DATABASE']}).run(host='127.0.0.1', port=15000)"
```

Leave Flask running and start Django in a **second** PowerShell terminal opened
in the repository root:

```powershell
.\.venv\Scripts\Activate.ps1
$env:DJANGO_DATABASE_PATH = Join-Path (Get-Location) 'instance\us07c-review\django.sqlite3'
$env:HEATSHIELD_FLASK_API_URL = 'http://127.0.0.1:15000'
$env:DJANGO_DEBUG = 'true'
python frontend\manage.py runserver 127.0.0.1:18000
```

Open `http://127.0.0.1:18000/centres/`, sign in as `us07c-review`
using the password chosen above, and note the available places at Cooling
Centre A. Select the fictional request and centre, then confirm the booking.
The confirmation appears and available places decrease by one. The request
will no longer appear in the selector. To exercise US07e, check the confirmation
box on Cooling Centre A's card and close it. Verify the closed status and the
affected booking in the reassignment section. Select that booking and an
available destination such as Cooling Centre B, then submit the reassignment.
The confirmation appears and the destination's remaining places decrease by
one. If the interface reports an uncertain outcome, verify the displayed
centre and booking state before retrying. To repeat the workflow, add another
fictional cooling-space request through the API. Stop each server with Ctrl+C
when finished; the separate demo databases remain in the named directory.
