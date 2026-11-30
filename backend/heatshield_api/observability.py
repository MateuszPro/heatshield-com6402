"""Request-local correlation and private diagnostics using standard logging."""

import logging
import math
from time import monotonic
from uuid import uuid4

from flask import Flask, g, has_request_context, request

from backend.audit_access_logging import AuditAccessFilter

from .failure_handling import safe_failure_details


_METHODS = frozenset({'GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS', 'TRACE', 'CONNECT'})
_UNMATCHED_ROUTE = '<unmatched>'
_STARTED = 'heatshield.observability_started'


def _start_request():
    # Reset even if a caller deliberately reuses an application context. The
    # server-owned WSGI marker distinguishes a new request before normal hooks.
    g.request_id = str(uuid4())
    g.request_started = monotonic()
    g.failure_details = {}
    g.request_completion_logged = False
    request.environ[_STARTED] = True


def _ensure_request_started():
    if not request.environ.get(_STARTED):
        _start_request()


def _request_metadata():
    """Return only a server identifier and trusted/allowlisted HTTP metadata."""
    _ensure_request_started()
    return {
        'request_id': g.request_id,
        'method': request.method if request.method in _METHODS else 'OTHER',
        'route': request.url_rule.rule if request.url_rule is not None else _UNMATCHED_ROUTE,
    }


def _failure_fields(error):
    details = safe_failure_details(error)
    if has_request_context():
        metadata = _request_metadata()
        g.failure_details = details
    else:
        metadata = {'request_id': None, 'method': 'OTHER', 'route': _UNMATCHED_ROUTE}
    return {'event': 'request.failed', **metadata, **details}


_FAILURE_MESSAGE = (
    'request.failed request_id=%s method=%s route=%s failure_category=%s sqlite_errorcode=%s'
)


def _failure_arguments(fields):
    return (fields['request_id'], fields['method'], fields['route'],
            fields['failure_category'], fields.get('sqlite_errorcode'))


class _SafeExceptionFilter(logging.Filter):
    """Sanitise other Flask exception paths, including repeated finalisation errors."""

    def filter(self, record):
        if record.exc_info:
            fields = _failure_fields(record.exc_info[1])
            record.msg = _FAILURE_MESSAGE
            record.args = _failure_arguments(fields)
            record.__dict__.update(fields)
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True


class SafeFlask(Flask):
    """Replace Flask's pre-handler exception logging without retaining exceptions."""

    def log_exception(self, exc_info):
        # Flask invokes this before its 500 handler. Its default implementation
        # formats the original exception/traceback, including SQL parameter data.
        # Derive approved metadata now; never pass that exception to logging.
        fields = _failure_fields(exc_info[1])
        self.logger.error(_FAILURE_MESSAGE, *_failure_arguments(fields), extra=fields)

    def finalize_request(self, rv, from_error_handler=False):
        # Flask may handle a second postprocessing failure by logging it and
        # returning its existing error response. Complete diagnostics only once
        # that work finishes, rather than inside a fallible after_request chain.
        response = super().finalize_request(rv, from_error_handler=from_error_handler)
        metadata = _request_metadata()
        response.headers['X-Request-ID'] = metadata['request_id']
        if not g.request_completion_logged:
            elapsed = (monotonic() - g.request_started) * 1000
            duration = elapsed if math.isfinite(elapsed) and elapsed >= 0 else 0.0
            details = g.failure_details
            level = logging.ERROR if response.status_code >= 500 else logging.INFO
            g.request_completion_logged = True
            self.logger.log(
                level,
                'request.completed request_id=%s method=%s route=%s status_code=%s '
                'duration_ms=%.3f failure_category=%s sqlite_errorcode=%s',
                metadata['request_id'], metadata['method'], metadata['route'], response.status_code,
                duration, details.get('failure_category'), details.get('sqlite_errorcode'),
                extra={'event': 'request.completed', **metadata, 'status_code': response.status_code,
                       'duration_ms': duration, **details},
            )
        return response


def configure_observability(app):
    """Emit safe diagnostics and redact private URLs in the built-in server."""
    server_logger = logging.getLogger('werkzeug')
    if not any(isinstance(item, AuditAccessFilter) for item in server_logger.filters):
        server_logger.addFilter(AuditAccessFilter())
    app.logger.setLevel(logging.INFO)
    if not any(isinstance(item, _SafeExceptionFilter) for item in app.logger.filters):
        app.logger.addFilter(_SafeExceptionFilter())
    # Incoming correlation values are intentionally never read or trusted.
    app.before_request(_ensure_request_started)
