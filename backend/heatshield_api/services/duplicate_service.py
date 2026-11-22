# This file finds exact possible duplicates and records immutable staff decisions.
# Private matching values stay in memory and never enter review or audit records.
# Reads use one snapshot; decisions and their audit share one write transaction.

import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone

from flask import g

from ..db import get_db
from .audit_service import record_audit_event


class DuplicateReviewError(Exception):
    """Describe a request or duplicate-review error using the API envelope."""

    def __init__(self, code, message, http_status):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


@contextmanager
def _read_snapshot():
    """Keep source, matching rows and review state on one SQLite snapshot."""
    db = get_db()
    db.execute("BEGIN")
    try:
        yield db
    finally:
        # Ending this read-only transaction never changes business records.
        db.rollback()


def _request(db, request_id):
    row = db.execute(
        "SELECT * FROM support_requests WHERE id = ?", (request_id,)
    ).fetchone()
    if row is None:
        raise DuplicateReviewError("request_not_found", "Support request not found.", 404)
    return row


def _identity(row):
    """Normalize only the agreed identity fields, retaining meaningful text."""
    name = " ".join(unicodedata.normalize("NFC", row["resident_name"]).casefold().split())
    town = " ".join(unicodedata.normalize("NFC", row["town_city"]).casefold().split())
    # No country-code inference, punctuation removal or fuzzy phone matching.
    phone = row["phone_number"].translate(str.maketrans("", "", " ()-"))
    if not name or not town or not phone.strip():
        return None
    return name, phone, town


def _matches(source, candidate):
    if (
        source["id"] == candidate["id"]
        or source["status"] not in ("open", "in_progress")
        or candidate["status"] not in ("open", "in_progress")
        or source["category"] != candidate["category"]
    ):
        return False
    source_identity = _identity(source)
    return source_identity is not None and source_identity == _identity(candidate)


def _canonical_pair(source_id, candidate_id, source_version, candidate_version):
    """Move each opaque version together with its corresponding request ID."""
    if source_id < candidate_id:
        return source_id, candidate_id, source_version, candidate_version
    return candidate_id, source_id, candidate_version, source_version


class DuplicateService:
    """Read possible duplicates and record decisions without changing requests."""

    def get_request(self, request_id):
        with _read_snapshot() as db:
            return dict(_request(db, request_id))

    def list_candidates(self, request_id):
        with _read_snapshot() as db:
            source = _request(db, request_id)
            result = {
                "request_id": source["id"],
                "request_updated_at": source["updated_at"],
                "candidates": [],
            }
            if source["status"] not in ("open", "in_progress") or _identity(source) is None:
                return result

            reviews = db.execute(
                "SELECT request_id_low, request_id_high, version_low, version_high "
                "FROM duplicate_reviews WHERE request_id_low = ? OR request_id_high = ?",
                (request_id, request_id),
            ).fetchall()
            reviewed_versions = {tuple(row) for row in reviews}
            possible = db.execute(
                "SELECT * FROM support_requests WHERE id != ? AND category = ? "
                "AND status IN ('open', 'in_progress') ORDER BY id",
                (request_id, source["category"]),
            ).fetchall()
            for candidate in possible:
                versions = _canonical_pair(
                    source["id"], candidate["id"], source["updated_at"], candidate["updated_at"]
                )
                if versions not in reviewed_versions and _matches(source, candidate):
                    result["candidates"].append({
                        "id": candidate["id"], "updated_at": candidate["updated_at"]
                    })
            return result

    def list_reviews(self, request_id):
        with _read_snapshot() as db:
            source = _request(db, request_id)
            rows = db.execute(
                "SELECT r.*, low.updated_at AS current_low, high.updated_at AS current_high "
                "FROM duplicate_reviews AS r "
                "JOIN support_requests AS low ON low.id = r.request_id_low "
                "JOIN support_requests AS high ON high.id = r.request_id_high "
                "WHERE r.request_id_low = ? OR r.request_id_high = ? ORDER BY r.id",
                (request_id, request_id),
            ).fetchall()
            reviews = []
            for row in rows:
                review = dict(row)
                review["is_current"] = (
                    review.pop("current_low") == review["version_low"]
                    and review["current_high"] == review["version_high"]
                )
                review.pop("current_high")
                reviews.append(review)
            return {
                "request_id": source["id"],
                "request_updated_at": source["updated_at"],
                "reviews": reviews,
            }

    def review(self, request_id, candidate_request_id, decision,
               expected_request_updated_at, expected_candidate_updated_at):
        """Serialize version validation, an immutable decision and its audit."""
        db = get_db()
        try:
            db.execute("BEGIN IMMEDIATE")
            source = _request(db, request_id)
            candidate = _request(db, candidate_request_id)
            pair = _canonical_pair(
                request_id, candidate_request_id,
                expected_request_updated_at, expected_candidate_updated_at,
            )
            previous = db.execute(
                "SELECT * FROM duplicate_reviews WHERE request_id_low = ? "
                "AND request_id_high = ? AND version_low = ? AND version_high = ?",
                pair,
            ).fetchone()
            # Exact historical retries remain idempotent even after later edits.
            if previous is not None:
                if previous["decision"] != decision:
                    raise DuplicateReviewError(
                        "duplicate_review_conflict", "This pair and its versions already have a different decision.", 409
                    )
                db.rollback()
                return dict(previous), False

            if (
                source["updated_at"] != expected_request_updated_at
                or candidate["updated_at"] != expected_candidate_updated_at
            ):
                raise DuplicateReviewError(
                    "stale_review", "The requests changed. Refresh their details before reviewing.", 409
                )
            if not _matches(source, candidate):
                raise DuplicateReviewError(
                    "not_duplicate_candidate", "These requests are not current duplicate candidates.", 409
                )

            created_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            cursor = db.execute(
                "INSERT INTO duplicate_reviews (request_id_low, request_id_high, "
                "version_low, version_high, decision, staff_user_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (*pair, decision, g.staff_user_id, created_at),
            )
            record_audit_event(
                db, action="duplicate.reviewed", entity_type="duplicate_review",
                entity_id=cursor.lastrowid, before=None,
                after={"request_id_low": pair[0], "request_id_high": pair[1], "decision": decision},
            )
            saved = dict(db.execute(
                "SELECT * FROM duplicate_reviews WHERE id = ?", (cursor.lastrowid,)
            ).fetchone())
            db.commit()
            return saved, True
        except Exception:
            db.rollback()
            raise
