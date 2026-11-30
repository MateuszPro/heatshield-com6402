"""Keep private audit URLs out of bundled server access and error logs."""

import logging
from urllib.parse import unquote, urlsplit


def _audit_root(path):
    if isinstance(path, str):
        for root in ("/api/audit", "/audit"):
            if path == root or path.startswith(root + "/"):
                return root
    return None


class AuditAccessFilter(logging.Filter):
    def filter(self, record):
        # Django's application error records carry a request. Its development
        # server and Werkzeug instead place the HTTP request line in args[0].
        root = _audit_root(getattr(getattr(record, "request", None), "path_info", None))
        status = getattr(record, "status_code", None)
        args = record.args
        if (
            root is None
            and isinstance(args, tuple)
            and len(args) == 3
            and isinstance(args[0], str)
        ):
            words = args[0].split(None, 2)
            if len(words) >= 2:
                target = words[1]
                # The bundled HTTP server normalises leading slashes before
                # dispatch. Django's access log keeps the original request line.
                if target.startswith("//"):
                    target = "/" + target.lstrip("/")
                try:
                    root = _audit_root(unquote(urlsplit(target).path))
                except ValueError:
                    return True  # Not a parseable development-server request target.
                status = args[1]
        if root is not None:
            # Admin email/error handlers can inspect the original request and
            # traceback independently of the rendered message. Clear both.
            status = str(status)
            record.msg = "Audit request %s (HTTP %s)"
            record.args = (
                root,
                status
                if status.isascii() and status.isdecimal() and len(status) == 3
                else "unknown",
            )
            record.request = record.exc_info = record.exc_text = record.stack_info = (
                None
            )
            record.__dict__.pop("message", None)
        return True
