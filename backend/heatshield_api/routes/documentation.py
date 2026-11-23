
# API Documentation - Flask Blueprint.
# This API provides OpenAPI documentation through Swagger UI.
# It describes endpoints, request formats and HTTP responses.
# Swagger is available only when enabled for development.
# The interface is read-only and cannot execute API requests.
# Security controls restrict access and prevent caching.


from pathlib import Path
from secrets import token_urlsafe

from flask import Blueprint, abort, current_app, make_response, render_template, send_file, url_for


documentation_bp = Blueprint("documentation", __name__)
SPEC_PATH = Path(__file__).resolve().parents[3] / "docs" / "openapi.json"
SWAGGER_ASSETS = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.34.1/"


@documentation_bp.before_request
def require_local_documentation():
    if current_app.config.get("API_DOCS_ENABLED") is not True or not (
        current_app.debug or current_app.testing
    ):
        abort(404)


@documentation_bp.after_request
def prevent_documentation_caching(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@documentation_bp.get("/api/openapi.json")
def openapi_document():
    """Return only the checked-in, fictional-data contract."""
    return send_file(SPEC_PATH, mimetype="application/json", conditional=False, etag=False)


@documentation_bp.get("/api/docs/")
def swagger_ui():
    """Render Swagger without token entry, request execution or external validation."""
    nonce = token_urlsafe(18)
    config = {
        "url": url_for("documentation.openapi_document"),
        "dom_id": "#swagger-ui",
        "supportedSubmitMethods": [],
        "tryItOutEnabled": False,
        "validatorUrl": None,
        "persistAuthorization": False,
        "queryConfigEnabled": False,
        "withCredentials": False,
        "deepLinking": True,
    }
    response = make_response(render_template(
        "api_docs.html", config=config, nonce=nonce, asset_base=SWAGGER_ASSETS,
    ))
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; "
        f"script-src 'nonce-{nonce}' {SWAGGER_ASSETS}swagger-ui-bundle.js; "
        f"style-src 'unsafe-inline' {SWAGGER_ASSETS}swagger-ui.css; "
        "connect-src 'self'; img-src 'self' data:; "
        "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    return response
