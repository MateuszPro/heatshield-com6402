
from pathlib import Path

from flask import Flask

from .db import init_db
from .routes.health import health_bp
from .routes.requests import requests_bp


def create_app(test_config=None):
    """Create and configure the HeatShield Flask application."""
    app = Flask(__name__)
    # Default database lives in the git-ignored instance/ folder.
    app.config["DATABASE"] = str(Path(app.instance_path) / "heatshield.sqlite3")
    if test_config:
        app.config.update(test_config)

    init_db(app)

    # Register the API routes.
    app.register_blueprint(health_bp)
    app.register_blueprint(requests_bp)

    return app
