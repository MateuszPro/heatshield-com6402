"""Bound protected write bodies before business operations, after permissions.

Flask retains its read-time limit. The explicit check also covers operations
such as DELETE that deliberately do not parse a body.
"""

from io import BytesIO

from flask import current_app, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge


DEFAULT_MAX_CONTENT_LENGTH = 32 * 1024
_WRITE_METHODS = frozenset({'POST', 'PUT', 'PATCH', 'DELETE'})


def _validated_limit(value):
    """Accept positive integers, including decimal environment configuration."""
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            value = int(value)
        except ValueError:
            value = None
    if type(value) is not int or value <= 0:
        raise ValueError('MAX_CONTENT_LENGTH must be a positive integer number of bytes.')
    return value


def configure_request_limits(app):
    """Validate configuration before database initialisation and register HTTP 413."""
    app.config['MAX_CONTENT_LENGTH'] = _validated_limit(app.config['MAX_CONTENT_LENGTH'])

    @app.errorhandler(RequestEntityTooLarge)
    def request_too_large(_error):
        return jsonify({'error': {
            'code': 'request_too_large',
            'message': 'Request body exceeds the configured size limit.',
        }}), 413


def enforce_request_body_limit():
    """Run after authentication and permissions, before the route reads its body.

    Only a server-terminated WSGI stream can safely be read without a declared
    length. Read at most one byte beyond the limit to distinguish the exact byte
    boundary from an oversized body, including bodies ignored by the route. The
    bounded buffer is then exposed to Flask with its known length; normal Flask
    read-time enforcement still applies. Unframed streams retain Werkzeug's safe
    empty-stream fallback rather than risking an unbounded or blocking read.
    """
    if request.method not in _WRITE_METHODS:
        return

    limit = _validated_limit(current_app.config['MAX_CONTENT_LENGTH'])
    request.max_content_length = limit
    if request.content_length is not None and request.content_length > limit:
        raise RequestEntityTooLarge()

    if 'wsgi.input_terminated' not in request.environ:
        return

    stream = request.environ['wsgi.input']
    body = bytearray()
    while len(body) <= limit:
        chunk = stream.read(min(8192, limit + 1 - len(body)))
        if not chunk:
            break
        body.extend(chunk)
        if len(body) > limit:
            raise RequestEntityTooLarge()

    request.environ['wsgi.input'] = BytesIO(body)
    request.environ['CONTENT_LENGTH'] = str(len(body))
    # The buffered body now has a verified length rather than chunked framing.
    # Werkzeug otherwise treats a terminated stream as an unknown-length input,
    # and Transfer-Encoding takes precedence over the new Content-Length.
    request.environ.pop('wsgi.input_terminated', None)
    request.environ.pop('HTTP_TRANSFER_ENCODING', None)
    request.content_length = len(body)
