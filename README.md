
# HeatShield

## Project Overview

HeatShield is a group project for the COM6402 Agile Programming module at the University of Greater Manchester.

The project focuses on developing a system to help staff coordinate support during heatwaves.

The application will support:
- Managing support requests.
- Booking spaces at cooling centres.
- Providing AI-assisted suggestions that require human review and approval.

## Team Members

- Mateusz
- Jude
- Andre


## Local Development Setup

### Requirements
- Python (3.15.2 used for the initial setup)
- Git
- A Python virtual environment

### 1. Clone the repository

git clone https://github.com/MateuszPro/heatshield-com6402.git
cd heatshield-com6402

### 2. Create and activate a virtual environment

On Windows using Git Bash:

py -m venv .venv
source .venv/Scripts/activate

### 3. Install dependencies

python -m pip install -r requirements.txt

### 4. Configure environment variables

Copy `.env.example` to `.env`.

Generate a unique secret key for local development.
Replace the example DJANGO_SECRET_KEY value with your generated key.

Never commit `.env` to GitHub.

### 5. Initialise Django's database

python frontend/manage.py migrate

### 6. Run the Flask backend

python -m flask --app backend.heatshield_api:create_app run --port 5000

Health endpoint:
http://127.0.0.1:5000/api/health

### 7. Run the Django frontend

Open a second terminal with the virtual environment activated.

python frontend/manage.py runserver 8000

Frontend:
http://127.0.0.1:8000/

### Run the support request interface locally

The Django interface calls the Flask JSON API over HTTP. It does not read or
write Flask's SQLite database directly. For a safe demonstration, use the
separate, git-ignored `instance/heatshield-demo.sqlite3` database and fictional
resident data only. The commands below also put Django's session database in
the ignored `instance/` folder, rather than the regular frontend database.

In the first PowerShell terminal, from the repository root, start Flask with the
demo database:

```powershell
.\.venv\Scripts\python.exe -c "from pathlib import Path; from backend.heatshield_api import create_app; create_app({'DATABASE': str(Path('instance') / 'heatshield-demo.sqlite3')}).run(host='127.0.0.1', port=5000, debug=False)"
```

In a second PowerShell terminal, generate a temporary Django signing key,
configure the local API address, and start Django:

```powershell
$env:DJANGO_SECRET_KEY = (& .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(50))").Trim()
$env:DJANGO_DEBUG = "true"
$env:HEATSHIELD_API_URL = "http://127.0.0.1:5000"
$env:DJANGO_DATABASE_PATH = "instance/heatshield-django-demo.sqlite3"
.\.venv\Scripts\python.exe frontend\manage.py migrate
.\.venv\Scripts\python.exe frontend\manage.py runserver 127.0.0.1:8000
```

Open <http://127.0.0.1:8000/>; the home page links to the support request list
at `/requests/`. Add fictional requests to the local demo database from a
third PowerShell terminal:

```powershell
$demoRequests = @(
    @{ resident_name = "Casey Example"; phone_number = "07700 900101"; town_city = "Bolton"; area = "Town Centre"; category = "cooling_space"; priority = "high" },
    @{ resident_name = "Jordan Sample"; phone_number = "07700 900102"; town_city = "Salford"; area = "Pendleton"; category = "welfare_visit"; priority = "medium" },
    @{ resident_name = "Taylor Fiction"; phone_number = "07700 900103"; town_city = "Bolton"; area = "Harwood"; category = "practical_assistance"; priority = "urgent" }
)
foreach ($demoRequest in $demoRequests) {
    Invoke-RestMethod -Uri "http://127.0.0.1:5000/api/requests" `
        -Method Post -ContentType "application/json" `
        -Body ($demoRequest | ConvertTo-Json)
}
```

Select a row to view its details and change its status. Use the list form to
search town/city or area and combine category, status, priority, and area
filters. Search terms are submitted to Django in a POST body; the search box
suggests known town/city and area values, and Django forwards only a matching
known location (never the entered arbitrary text). Resident names and
digit-containing terms are rejected. The current status values are provisional. Bootstrap 5 is loaded
from jsDelivr, so the browser needs an internet connection to load the styling
and responsive navigation.

**Security limitation:** US06a staff authentication and US06b staff-attributed
audit logging are not implemented. The API and frontend are unauthenticated and
display resident data; run them only on loopback for local development. Do not
bind them to a public interface, deploy them, or use real resident information.
See [the frontend integration notes](docs/frontend.md).

### 8. Run automated tests

See the [Testing](#testing) section below for test setup and commands.

### 9. Check Django configuration

python frontend/manage.py check

## Testing

The project uses pytest, which is pinned in `requirements.txt`. Tests are kept in
`tests/` and use pytest's default `test_*.py` file discovery. The example health
check test is `tests/test_health.py`.

### Set up the test environment

Run these commands from the repository root. If you already created and
activated the virtual environment during local development, continue at the
dependency installation step.

Create a virtual environment:

```powershell
py -m venv .venv
```

Activate it in PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

Or activate it in Git Bash:

```bash
source .venv/Scripts/activate
```

Install the project's pinned dependencies:

```powershell
python -m pip install -r requirements.txt
```

### Run tests and checks

Run the complete test suite from the repository root:

```powershell
python -m pytest -v
```

To run only the example health check test:

```powershell
python -m pytest tests/test_health.py -v
```

Pytest exits with a non-zero status if a test fails. For the Django
configuration check, first configure the local `.env` file as described above,
then run:

```powershell
python frontend/manage.py check
```

### Record test-first and refactoring evidence

For each feature, keep genuine evidence of the red-green-refactor steps in that
feature's pull request. Each developer is responsible for recording evidence
for their own work:

1. **Red:** Add or update a focused test before the implementation. Run that
   test and record the command, the failing result, and why that failure was
   expected.
2. **Green:** Make the smallest change that satisfies the test. Run the same
   test again and record its passing result.
3. **Refactor:** Refactor without changing the behavior, then rerun the focused
   test and the full suite. Record what changed and link to the relevant diff
   or commit, together with the actual passing results.

In the pull request, include the branch or commit, Python and pytest versions,
commands run, and the test summary for each step. Attach terminal output,
screenshots, or CI log links that show the actual red, green, and post-refactor
runs. Do not invent or recreate results after the fact, and do not include
secrets from `.env` in evidence.

## Development Notes

- Flask provides the backend REST API.
- Django provides the staff-facing interface.
- SQLite is used for persistent data.
- Each developer works on a separate feature branch.
- All changes require testing and peer review before merging.
- See docs/api.md for the proposed API contract.
