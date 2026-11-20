
from flask import Flask

from .routes.health import health_bp


def create_app():
    """Create and configure the HeatShield Flask application."""
    app = Flask(__name__)

    # Register the health-check API routes.
    app.register_blueprint(health_bp)

    return app
