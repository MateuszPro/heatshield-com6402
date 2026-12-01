
# This file creates and configures the Flask application.
# I used a layered architecture to separate API routes,
# business logic and database operations.
# It initialises SQLAlchemy and registers the API blueprints.
# Each component has a clear responsibility, making the code
# easier to maintain, test and extend.
#
# Start the Flask API from the project root.
# python -m flask --app backend.heatshield_api:create_app run --no-reload --port 5000
#
# Check that Flask is responding.
# python -m pytest tests/test_health.py -v


from pathlib import Path

import os

from dotenv import load_dotenv

from backend.signing_keys import validate_signing_key

from .db import init_db
from .failure_handling import configure_error_handlers
from .observability import SafeFlask, configure_observability
from .request_limits import DEFAULT_MAX_CONTENT_LENGTH, configure_request_limits
from .routes.health import health_bp
from .routes.audit import audit_bp
from .routes.requests import requests_bp
from .routes.centres import centres_bp
from .routes.bookings import bookings_bp
from .routes.reports import reports_bp
from .routes.duplicates import duplicates_bp
from .routes.documentation import documentation_bp
from .routes.ai_suggestions import ai_suggestions_bp
from .routes.emergency_flags import emergency_flags_bp

from .seed import seed_centres_command
from .services.ai_suggestion_service import RecordedOutputAdapter
from .services.gemini_adapter import DEFAULT_MODEL, GeminiAdapter

# Typed by the person who turns live mode on (US13 review): a written
# statement that only fictional data will be used.
LIVE_ACKNOWLEDGEMENT = "fictional-data-only"

# Load local development settings from the project root.
load_dotenv(Path(__file__).resolve().parents[2] / ".env")

def create_app(test_config=None):
    """Create and configure the HeatShield Flask application."""
    app = SafeFlask(__name__)

    # Configure authentication between Django and Flask.
    app.config.update(
    API_JWT_SECRET=os.getenv("HEATSHIELD_API_JWT_SECRET"),
    API_JWT_ISSUER="heatshield-django",
    API_JWT_AUDIENCE="heatshield-flask",
)

    # Default database lives in the git-ignored instance/ folder.
    app.config["DATABASE"] = str(Path(app.instance_path) / "heatshield.sqlite3")
    # Documentation also requires DEBUG or TESTING; production stays closed.
    app.config["API_DOCS_ENABLED"] = os.getenv("HEATSHIELD_API_DOCS") == "1"
    app.config["API_DOCS_INTERACTIVE"] = os.getenv("HEATSHIELD_API_DOCS_INTERACTIVE") == "1"
    app.config["MAX_CONTENT_LENGTH"] = os.getenv(
        "HEATSHIELD_MAX_CONTENT_LENGTH", DEFAULT_MAX_CONTENT_LENGTH,
    )
    # Recorded outputs are the default; "gemini" calls a live AI (US13).
    app.config["AI_MODE"] = os.getenv("HEATSHIELD_AI_MODE", "recorded")
    if test_config:
        # A test app never takes the AI mode from a developer's .env.
        app.config["AI_MODE"] = test_config.get("AI_MODE", "recorded")
        app.config.update(test_config)
    configure_ai_adapter(app)

    # Refuse insecure deployment configuration before creating business storage.
    # Explicit test applications may exercise missing or fictional short keys.
    if app.config.get("TESTING") is not True:
        validate_signing_key(app.config.get("API_JWT_SECRET"))

    configure_request_limits(app)
    configure_error_handlers(app)
    configure_observability(app)
    init_db(app)

    # Register the API routes.
    app.register_blueprint(health_bp)
    app.register_blueprint(audit_bp)
    app.register_blueprint(requests_bp)
    # Make the sample-data command available through Flask.
    app.cli.add_command(seed_centres_command)
    # Register the cooling centre API endpoints.
    app.register_blueprint(centres_bp)
    # Register the booking API endpoints.
    app.register_blueprint(bookings_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(duplicates_bp)
    app.register_blueprint(documentation_bp)
    # Register the AI suggestion endpoint (read-only, no live AI call).
    app.register_blueprint(ai_suggestions_bp)
    # Emergency-language flags (US10c): history and closing.
    app.register_blueprint(emergency_flags_bp)

    return app


def configure_ai_adapter(app):
    """Choose the AI adapter once at start-up; refuse unclear settings."""
    if app.config.get("AI_ADAPTER") is not None:
        return  # an adapter given directly (tests) is kept
    mode = app.config["AI_MODE"]
    if mode == "recorded":
        app.config["AI_ADAPTER"] = RecordedOutputAdapter()
    elif mode == "gemini":
        key = os.getenv("HEATSHIELD_GEMINI_API_KEY", "")
        if not key.strip():
            raise RuntimeError("HEATSHIELD_AI_MODE=gemini needs HEATSHIELD_GEMINI_API_KEY.")
        if os.getenv("HEATSHIELD_AI_LIVE_ACKNOWLEDGED") != LIVE_ACKNOWLEDGEMENT:
            raise RuntimeError(
                "Live AI mode is for fictional data only: set "
                f"HEATSHIELD_AI_LIVE_ACKNOWLEDGED={LIVE_ACKNOWLEDGEMENT} to confirm."
            )
        model = os.getenv("HEATSHIELD_GEMINI_MODEL") or DEFAULT_MODEL
        try:
            app.config["AI_ADAPTER"] = GeminiAdapter(api_key=key, model=model)
        except ValueError as error:
            raise RuntimeError(f"HEATSHIELD_GEMINI_MODEL: {error}") from error
        app.logger.warning(
            "Live AI mode (Gemini %s): fictional data only. Request descriptions "
            "are sent to Google; names typed into them are not removed.",
            model,
        )
    else:
        raise RuntimeError("HEATSHIELD_AI_MODE must be recorded or gemini.")
