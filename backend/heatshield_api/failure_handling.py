"""Private HTTP failures and narrowly identified SQLite writer contention.

Transaction owners unwind and roll back before Flask invokes this handler. This
module does not retry, close sessions or change exception propagation in tests.
"""

import sqlite3

from flask import g, jsonify
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError, ProgrammingError
from werkzeug.exceptions import InternalServerError


def _sqlite_result_code(error):
    """Accept only a numeric result attached to an actual wrapped SQLite error."""
    if not isinstance(error, DBAPIError) or not isinstance(error.orig, sqlite3.Error):
        return None
    code = getattr(error.orig, 'sqlite_errorcode', None)
    if type(code) is int and 0 < code <= 0x7fffffff:
        return code
    return None


def is_sqlite_busy(error):
    """Recognise primary/extended BUSY codes, never messages or SQLITE_LOCKED."""
    if not isinstance(error, OperationalError) or not isinstance(error.orig, sqlite3.OperationalError):
        return False
    code = _sqlite_result_code(error)
    return code is not None and code & 0xff == sqlite3.SQLITE_BUSY


def safe_failure_details(error):
    """Return allowlisted diagnostic values without retaining the exception."""
    if is_sqlite_busy(error):
        category = 'sqlite_busy'
    elif isinstance(error, IntegrityError):
        category = 'database_integrity'
    elif isinstance(error, OperationalError):
        category = 'database_operational'
    elif isinstance(error, (ProgrammingError, RuntimeError, TypeError, ValueError, AssertionError)):
        category = 'programming'
    else:
        category = 'internal_error'
    details = {'failure_category': category}
    code = _sqlite_result_code(error)
    if code is not None:
        details['sqlite_errorcode'] = code
    return details


def configure_error_handlers(app):
    """Handle Flask's final 500 boundary after its normal propagation decision."""
    @app.errorhandler(InternalServerError)
    def internal_failure(error):
        original = error.original_exception
        failure = original if original is not None else error
        g.failure_details = safe_failure_details(failure)
        if is_sqlite_busy(failure):
            return jsonify({'error': {
                'code': 'database_unavailable',
                'message': 'Database temporarily unavailable. Please try again.',
            }}), 503
        return jsonify({'error': {
            'code': 'internal_error', 'message': 'An internal error occurred.',
        }}), 500
