"""Small HTTP response helpers shared by routes, never transaction handlers."""

from flask import jsonify


def error_response(message, fields=None, status=400, code="invalid_request", **details):
    """Preserve endpoint messages, optional field errors and documented extras."""
    error = {"code": code, "message": message}
    if fields:
        error["fields"] = fields
    error.update(details)
    return jsonify({"error": error}), status
