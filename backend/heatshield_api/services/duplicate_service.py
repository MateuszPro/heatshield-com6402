

# This service identifies possible duplicate support requests.
# It compares normalised names, phone numbers, towns and categories.
# Only undeleted open or in-progress requests are considered.
# Staff can accept or reject possible matches.
# Requests are never automatically merged or deleted.
# Version checks prevent decisions based on outdated information.
# Decisions and audit records are saved in one transaction.




import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone

from flask import g
from sqlalchemy import or_, select
from sqlalchemy.orm import aliased

from ..db import get_session, transaction
from ..models import DuplicateReview, SupportRequest
from .audit_service import record_audit_event
from .emergency_service import request_response


class DuplicateReviewError(Exception):
    """Describe a request or duplicate-review error using the API envelope."""

    def __init__(self, code, message, http_status):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


@contextmanager
def _read_snapshot():
    """Keep source, matching rows and review state on one SQLite snapshot."""
    session = get_session()
    with transaction(session, write=False):
        # Ending this read-only transaction never changes business records.
        yield session


def _request(session, request_id):
    row = session.get(SupportRequest, request_id)
    if row is None or row.deleted_at is not None:
        raise DuplicateReviewError("request_not_found", "Support request not found.", 404)
    return row


def _identity(row):
    """Normalize only the agreed identity fields, retaining meaningful text."""
    name = " ".join(unicodedata.normalize("NFC", row.resident_name).casefold().split())
    town = " ".join(unicodedata.normalize("NFC", row.town_city).casefold().split())
    # No country-code inference, punctuation removal or fuzzy phone matching.
    phone = row.phone_number.translate(str.maketrans("", "", " ()-"))
    if not name or not town or not phone.strip():
        return None
    return name, phone, town


def _matches(source, candidate):
    if (
        source.id == candidate.id
        or source.deleted_at is not None
        or candidate.deleted_at is not None
        or source.status not in ("open", "in_progress")
        or candidate.status not in ("open", "in_progress")
        or source.category != candidate.category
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
            # US10c: the single-request response also shows the latest emergency flag.
            return request_response(db, _request(db, request_id))

    def list_candidates(self, request_id):
        with _read_snapshot() as db:
            source = _request(db, request_id)
            result = {
                "request_id": source.id,
                "request_updated_at": source.updated_at,
                "candidates": [],
            }
            if source.status not in ("open", "in_progress") or _identity(source) is None:
                return result

            reviews = db.execute(select(
                DuplicateReview.request_id_low, DuplicateReview.request_id_high,
                DuplicateReview.version_low, DuplicateReview.version_high,
            ).where(or_(
                DuplicateReview.request_id_low == request_id,
                DuplicateReview.request_id_high == request_id,
            )))
            reviewed_versions = {tuple(row) for row in reviews}
            possible = db.scalars(select(SupportRequest).where(
                SupportRequest.id != request_id,
                SupportRequest.deleted_at.is_(None),
                SupportRequest.category == source.category,
                SupportRequest.status.in_(("open", "in_progress")),
            ).order_by(SupportRequest.id))
            for candidate in possible:
                versions = _canonical_pair(
                    source.id, candidate.id, source.updated_at, candidate.updated_at
                )
                if versions not in reviewed_versions and _matches(source, candidate):
                    result["candidates"].append({
                        "id": candidate.id, "updated_at": candidate.updated_at
                    })
            return result

    def list_reviews(self, request_id):
        with _read_snapshot() as db:
            source = _request(db, request_id)
            low = aliased(SupportRequest)
            high = aliased(SupportRequest)
            rows = db.execute(select(DuplicateReview, low.updated_at, high.updated_at)
                .join(low, low.id == DuplicateReview.request_id_low)
                .join(high, high.id == DuplicateReview.request_id_high)
                # Retain immutable decisions internally, but do not disclose a
                # deleted counterpart through the surviving request's history.
                .where(low.deleted_at.is_(None), high.deleted_at.is_(None),
                       or_(DuplicateReview.request_id_low == request_id,
                           DuplicateReview.request_id_high == request_id))
                .order_by(DuplicateReview.id))
            reviews = []
            for row, current_low, current_high in rows:
                review = row.as_dict()
                review["is_current"] = (
                    current_low == review["version_low"]
                    and current_high == review["version_high"]
                )
                reviews.append(review)
            return {
                "request_id": source.id,
                "request_updated_at": source.updated_at,
                "reviews": reviews,
            }

    def review(self, request_id, candidate_request_id, decision,
               expected_request_updated_at, expected_candidate_updated_at):
        """Serialize version validation, an immutable decision and its audit."""
        db = get_session()
        with transaction(db, write=True):
            source = _request(db, request_id)
            candidate = _request(db, candidate_request_id)
            pair = _canonical_pair(
                request_id, candidate_request_id,
                expected_request_updated_at, expected_candidate_updated_at,
            )
            previous = db.scalar(select(DuplicateReview).where(
                DuplicateReview.request_id_low == pair[0],
                DuplicateReview.request_id_high == pair[1],
                DuplicateReview.version_low == pair[2],
                DuplicateReview.version_high == pair[3],
            ))
            # Exact historical retries remain idempotent after later edits,
            # provided both requests are still visible (checked above).
            if previous is not None:
                if previous.decision != decision:
                    raise DuplicateReviewError(
                        "duplicate_review_conflict", "This pair and its versions already have a different decision.", 409
                    )
                return previous.as_dict(), False

            if (
                source.updated_at != expected_request_updated_at
                or candidate.updated_at != expected_candidate_updated_at
            ):
                raise DuplicateReviewError(
                    "stale_review", "The requests changed. Refresh their details before reviewing.", 409
                )
            if not _matches(source, candidate):
                raise DuplicateReviewError(
                    "not_duplicate_candidate", "These requests are not current duplicate candidates.", 409
                )

            created_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            review = DuplicateReview(
                request_id_low=pair[0], request_id_high=pair[1],
                version_low=pair[2], version_high=pair[3], decision=decision,
                staff_user_id=g.staff_user_id, created_at=created_at,
            )
            db.add(review)
            db.flush()
            record_audit_event(
                db, action="duplicate.reviewed", entity_type="duplicate_review",
                entity_id=review.id, before=None,
                after={"request_id_low": pair[0], "request_id_high": pair[1], "decision": decision},
            )
            return review.as_dict(), True
