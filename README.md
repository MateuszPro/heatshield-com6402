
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

### 8. Run automated tests

python -m pytest -v

### 9. Check Django configuration

python frontend/manage.py check

## Development Notes

- Flask provides the backend REST API.
- Django provides the staff-facing interface.
- SQLite is used for persistent data.
- Each developer works on a separate feature branch.
- All changes require testing and peer review before merging.
- See docs/api.md for the proposed API contract.
