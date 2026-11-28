"""Opt-in API reference and tightly bounded, local development execution."""

import ipaddress
import json
from pathlib import Path
import re
from secrets import token_urlsafe

from flask import (
    Blueprint,
    abort,
    current_app,
    make_response,
    render_template,
    request,
    send_file,
    url_for,
)


documentation_bp = Blueprint("documentation", __name__)
SPEC_PATH = Path(__file__).resolve().parents[3] / "docs" / "openapi.json"
SWAGGER_ASSETS = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.34.1/"
ASSET_ROOT = Path(__file__).resolve().parents[1] / "swagger"
VENDOR_ROOT = ASSET_ROOT / "vendor" / "swagger-ui-dist-5.34.1"
LOCAL_ASSETS = {
    "swagger-ui-bundle.js": (VENDOR_ROOT / "swagger-ui-bundle.js", "text/javascript"),
    "swagger-ui.css": (VENDOR_ROOT / "swagger-ui.css", "text/css"),
    "request-policy.js": (ASSET_ROOT / "request_policy.js", "text/javascript"),
}
_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")
_LOCAL_HOST = re.compile(
    r"(?P<host>localhost|(?:[0-9]{1,3}\.){3}[0-9]{1,3}|\[[0-9a-f:]+\])"
    r"(?::(?P<port>[0-9]{1,5}))?",
    re.IGNORECASE | re.ASCII,
)
_FORWARDING_HEADERS = (
    "Forwarded",
    "X-Forwarded-For",
    "X-Forwarded-Host",
    "X-Forwarded-Proto",
    "X-Forwarded-Port",
    "X-Forwarded-Prefix",
    "X-Real-IP",
)


def _loopback(value):
    # Neither zone identifiers nor non-canonical IPv4 shorthand are accepted.
    if not isinstance(value, str) or "%" in value:
        return False
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def _local_request():
    """Use the direct WSGI peer and raw Host, never proxy-supplied identities."""
    if not _loopback(request.environ.get("REMOTE_ADDR")):
        return False
    if "werkzeug.proxy_fix.orig" in request.environ or any(
        name in request.headers for name in _FORWARDING_HEADERS
    ):
        return False
    raw_host = request.environ.get("HTTP_HOST", "")
    match = _LOCAL_HOST.fullmatch(raw_host)
    if not match:
        return False
    host, port = match.group("host", "port")
    if port is not None and not 1 <= int(port) <= 65535:
        return False
    if host.lower() != "localhost" and not _loopback(host.strip("[]")):
        return False
    origin = request.headers.get("Origin")
    return origin is None or origin == f"{request.scheme}://{raw_host}"


@documentation_bp.before_request
def require_local_documentation():
    interactive = current_app.config.get("API_DOCS_INTERACTIVE") is True
    if current_app.config.get("API_DOCS_ENABLED") is not True:
        abort(404)
    if interactive:
        # TESTING deliberately cannot bypass this development-only requirement.
        if current_app.config.get("DEBUG") is not True or not _local_request():
            abort(404)
    elif not (current_app.debug or current_app.testing):
        abort(404)


@documentation_bp.after_request
def prevent_documentation_caching(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    return response


@documentation_bp.get("/api/openapi.json", merge_slashes=False)
def openapi_document():
    """Return only the checked-in, fictional-data contract."""
    return send_file(
        SPEC_PATH, mimetype="application/json", conditional=False, etag=False
    )


@documentation_bp.get("/api/docs/assets/<filename>", merge_slashes=False)
def swagger_asset(filename):
    """Serve only verified assets through the same documentation access gate."""
    asset = LOCAL_ASSETS.get(filename)
    if asset is None:
        abort(404)
    path, mimetype = asset
    return send_file(path, mimetype=mimetype, conditional=False, etag=False)


def _operations():
    """Freeze the executable allowlist from the local contract, never a URL."""
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    operations = []
    for path, item in spec["paths"].items():
        for method in _METHODS:
            if method not in item:
                continue
            operation = item[method]
            parameters = item.get("parameters", []) + operation.get("parameters", [])
            resolved = []
            for parameter in parameters:
                if "$ref" in parameter:
                    parameter = spec["components"]["parameters"][
                        parameter["$ref"].rsplit("/", 1)[1]
                    ]
                resolved.append(parameter)
            operations.append(
                {
                    "path": path,
                    "method": method,
                    "protected": bool(
                        operation.get("security", spec.get("security", []))
                    ),
                    "query": [p["name"] for p in resolved if p["in"] == "query"],
                }
            )
    return operations


@documentation_bp.get("/api/docs/", strict_slashes=False, merge_slashes=False)
def swagger_ui():
    """Preserve read-only defaults; enable execution only after the local gate."""
    nonce = token_urlsafe(18)
    interactive = current_app.config.get("API_DOCS_INTERACTIVE") is True
    operations = _operations() if interactive else []
    config = {
        "url": url_for("documentation.openapi_document"),
        "dom_id": "#swagger-ui",
        "interactive": interactive,
        "operations": operations,
        "supportedSubmitMethods": sorted({op["method"] for op in operations}),
        "tryItOutEnabled": False,
        "validatorUrl": None,
        "persistAuthorization": False,
        "queryConfigEnabled": False,
        "withCredentials": False,
        "requestSnippetsEnabled": False,
        "deepLinking": True,
    }
    asset_base = (
        url_for("documentation.swagger_asset", filename="")
        if interactive
        else SWAGGER_ASSETS
    )
    response = make_response(
        render_template(
            "api_docs.html",
            config=config,
            nonce=nonce,
            asset_base=asset_base,
        )
    )
    scripts = (
        f"'nonce-{nonce}'"
        if interactive
        else f"'nonce-{nonce}' {SWAGGER_ASSETS}swagger-ui-bundle.js"
    )
    styles = "'self'" if interactive else f"{SWAGGER_ASSETS}swagger-ui.css"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; "
        f"script-src {scripts}; style-src 'unsafe-inline' {styles}; "
        "connect-src 'self'; img-src 'self' data:; "
        "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    return response
