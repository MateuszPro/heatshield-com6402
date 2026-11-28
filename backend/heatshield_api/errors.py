"""Expected application errors without a Flask response dependency."""


class ApplicationError(Exception):
    """Carry a stable public error contract for the HTTP boundary to render."""

    def __init__(self, code, message, http_status, *, fields=None, details=None):
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.fields = fields
        self.details = {} if details is None else dict(details)
