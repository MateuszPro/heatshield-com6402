
from flask import Blueprint

health_bp = Blueprint("health", __name__)


@health_bp.get("/api/health")
def health_check():
    """Return the API health status."""
    return {"status": "ok"}, 200
