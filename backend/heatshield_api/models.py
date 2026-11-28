"""Defines the SQLAlchemy models used by the Flask API.

The models represent support requests, cooling centres, bookings, audit records,
duplicate reviews, saved AI suggestions and emergency flags.
Relationships connect related records through foreign keys.
Database constraints help prevent invalid or inconsistent data.
Django staff accounts are stored in a separate database.
"""

from __future__ import annotations

import re

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DDL,
    ForeignKey,
    Index,
    Integer,
    REAL,
    Text,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
    validates,
)

from .representations import support_request_response
from .sqlite_integrity import (
    AUDIT_HISTORY_TRIGGERS,
    DUPLICATE_REVIEW_HISTORY_TRIGGERS,
    EMERGENCY_FLAG_TRIGGERS,
)


class SQLiteBoolean(Boolean):
    """Combine Python boolean conversion with SQLite INTEGER storage."""


@compiles(SQLiteBoolean, "sqlite")
def compile_sqlite_boolean(_type, _compiler, **_kwargs):
    return "INTEGER"


def optional_text(value, field, max_length):
    """Normalise optional prose without accepting non-text or embedded NULs."""
    if value is None:
        return None
    if type(value) is not str:
        raise ValueError(f"{field} must be text or null.")
    value = value.strip()
    if len(value) > max_length:
        raise ValueError(f"{field} must be {max_length} characters or fewer.")
    if "\x00" in value:
        raise ValueError(f"{field} must not contain null characters.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{field} must contain valid Unicode text.") from None
    return value or None


def parse_opening_hours(value):
    """Convert the compatible optional time range into two minute values."""
    value = optional_text(value, "opening_hours", 11)
    if value is None:
        return None, None
    if (
        re.fullmatch(
            r"(?:[01][0-9]|2[0-3]):[0-5][0-9]-(?:[01][0-9]|2[0-3]):[0-5][0-9]",
            value,
        )
        is None
    ):
        raise ValueError("opening_hours must use HH:MM-HH:MM with valid 24-hour times.")
    return (
        int(value[:2]) * 60 + int(value[3:5]),
        int(value[6:8]) * 60 + int(value[9:11]),
    )


def format_opening_hours(opens, closes):
    """Format informational times without assigning a duration or open state."""
    if opens is None and closes is None:
        return None
    if any(
        type(value) is not int or not 0 <= value <= 1439 for value in (opens, closes)
    ):
        raise ValueError(
            "opening_hours requires two integer minutes from 0 to 1439, or two nulls."
        )
    return f"{opens // 60:02d}:{opens % 60:02d}-{closes // 60:02d}:{closes % 60:02d}"


# The same canonical UK postcode and numeric ranges apply to both entities.
_POSTCODE_CHECK = (
    "postcode IS NULL OR (typeof(postcode) = 'text' AND instr(postcode, char(0)) = 0 "
    "AND length(postcode) BETWEEN 6 AND 8 AND (postcode = 'GIR 0AA' OR ("
    "substr(postcode, -4) GLOB ' [0-9][ABD-HJLNP-UW-Z][ABD-HJLNP-UW-Z]' AND ("
    "substr(postcode, 1, length(postcode) - 4) GLOB '[A-PR-UWYZ][0-9]' OR "
    "substr(postcode, 1, length(postcode) - 4) GLOB '[A-PR-UWYZ][0-9][0-9A-HJKPSTUW]' OR "
    "substr(postcode, 1, length(postcode) - 4) GLOB '[A-PR-UWYZ][A-HK-Y][0-9]' OR "
    "substr(postcode, 1, length(postcode) - 4) GLOB '[A-PR-UWYZ][A-HK-Y][0-9][0-9ABEHMNPRV-Y]'))))"
)
_LATITUDE_CHECK = (
    "latitude IS NULL OR (typeof(latitude) IN ('integer', 'real') AND latitude "
    "BETWEEN -90 AND 90)"
)
_LONGITUDE_CHECK = (
    "longitude IS NULL OR (typeof(longitude) IN ('integer', 'real') AND "
    "longitude BETWEEN -180 AND 180)"
)


class Base(DeclarativeBase):
    """Shared metadata for the business entities."""

    def as_dict(self):
        """Serialize mapped scalar columns only; never traverse relationships."""
        return {
            column.key: getattr(self, column.key) for column in self.__table__.columns
        }


# SQLAlchemy needs non-null primary-key metadata for generated ORM identities.
# SQLite generates an ID when an insert supplies a NULL INTEGER PRIMARY KEY.
class SupportRequest(Base):
    __tablename__ = "support_requests"
    __table_args__ = (
        CheckConstraint(
            "category IN ('cooling_space', 'welfare_visit', 'practical_assistance')"
        ),
        CheckConstraint(
            "description IS NULL OR (typeof(description) = 'text' AND length(description) <= 2000 AND instr(description, char(0)) = 0)"
        ),
        CheckConstraint(
            "status IN ('open', 'in_progress', 'resolved', 'cancelled')",
            name="ck_support_requests_status",
        ),
        CheckConstraint(
            "priority IN ('low', 'medium', 'high', 'urgent')",
            name="ck_support_requests_priority",
        ),
        CheckConstraint(
            "typeof(description_revision) = 'integer' AND description_revision >= 1",
            name="ck_support_requests_description_revision",
        ),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    resident_name: Mapped[str] = mapped_column(Text)
    phone_number: Mapped[str] = mapped_column(Text)
    town_city: Mapped[str] = mapped_column(Text)
    area: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="open", server_default="open")
    priority: Mapped[str] = mapped_column(
        Text, default="medium", server_default="medium"
    )
    created_at: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    deleted_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Increased by one whenever the description changes (US10c), so an emergency
    # flag and the staff decision on it record which text they cover.
    description_revision: Mapped[int] = mapped_column(
        Integer, default=1, server_default=text("1")
    )

    postcode: Mapped[str | None] = mapped_column(
        Text, CheckConstraint(_POSTCODE_CHECK, name="ck_support_requests_postcode")
    )
    latitude: Mapped[float | None] = mapped_column(
        REAL, CheckConstraint(_LATITUDE_CHECK, name="ck_support_requests_latitude")
    )
    longitude: Mapped[float | None] = mapped_column(
        REAL,
        CheckConstraint(
            f"({_LONGITUDE_CHECK}) AND ((latitude IS NULL AND longitude IS NULL) OR "
            "(postcode IS NOT NULL AND latitude IS NOT NULL AND longitude IS NOT NULL))",
            name="ck_support_requests_longitude_and_pair",
        ),
    )

    bookings: Mapped[list[Booking]] = relationship(
        back_populates="request", passive_deletes="all"
    )
    reviews_as_low: Mapped[list[DuplicateReview]] = relationship(
        foreign_keys="DuplicateReview.request_id_low",
        back_populates="request_low",
        passive_deletes="all",
    )
    reviews_as_high: Mapped[list[DuplicateReview]] = relationship(
        foreign_keys="DuplicateReview.request_id_high",
        back_populates="request_high",
        passive_deletes="all",
    )

    @validates("description")
    def validate_description(self, key, value):
        return optional_text(value, key, 2000)

    def as_dict(self):
        """Keep legacy callers on the same explicit, location-free representation."""
        return support_request_response(self)


class CoolingCentre(Base):
    __tablename__ = "cooling_centres"
    __table_args__ = (
        CheckConstraint("length(trim(name)) > 0"),
        CheckConstraint(
            "typeof(capacity) = 'integer' AND capacity >= 0",
            name="ck_cooling_centres_capacity",
        ),
        CheckConstraint("is_open IN (0, 1)"),
        CheckConstraint(
            "area IS NULL OR (typeof(area) = 'text' AND length(area) <= 100 AND instr(area, char(0)) = 0)"
        ),
        CheckConstraint(
            "(opens_at_minutes IS NULL) = (closes_at_minutes IS NULL)",
            name="ck_cooling_centres_opening_hours_pair",
        ),
        CheckConstraint(
            "opens_at_minutes IS NULL OR (typeof(opens_at_minutes) = 'integer' "
            "AND opens_at_minutes BETWEEN 0 AND 1439)",
            name="ck_cooling_centres_opens_at_minutes",
        ),
        CheckConstraint(
            "closes_at_minutes IS NULL OR (typeof(closes_at_minutes) = 'integer' "
            "AND closes_at_minutes BETWEEN 0 AND 1439)",
            name="ck_cooling_centres_closes_at_minutes",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    capacity: Mapped[int] = mapped_column(Integer)
    is_open: Mapped[bool] = mapped_column(
        SQLiteBoolean, default=True, server_default=text("1")
    )
    area: Mapped[str | None] = mapped_column(Text, nullable=True)
    opens_at_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    closes_at_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    deleted_at: Mapped[str | None] = mapped_column(
        Text,
        CheckConstraint(
            "deleted_at IS NULL OR (is_open = 0 AND typeof(deleted_at) = 'text' "
            "AND length(CAST(deleted_at AS BLOB)) = 24 "
            "AND deleted_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T"
            "[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9]Z' "
            "AND substr(deleted_at, 1, 4) BETWEEN '0001' AND '9999' "
            "AND strftime('%Y-%m-%dT%H:%M:%fZ', deleted_at, '+0 seconds') IS deleted_at)",
            name="ck_cooling_centres_archival",
        ),
        nullable=True,
    )
    address: Mapped[str | None] = mapped_column(
        Text,
        CheckConstraint(
            # SQLite trim() defaults to ASCII space; spell out Python str.strip() whitespace.
            "address IS NULL OR (typeof(address) = 'text' AND length(address) BETWEEN 1 AND 250 "
            "AND instr(address, char(0)) = 0 AND address = trim(address, "
            "char(9,10,11,12,13,28,29,30,31,32,133,160,5760,8192,8193,8194,8195,8196,"
            "8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288)))",
            name="ck_cooling_centres_address",
        ),
        nullable=True,
    )
    postcode: Mapped[str | None] = mapped_column(
        Text,
        CheckConstraint(
            _POSTCODE_CHECK,
            name="ck_cooling_centres_postcode",
        ),
        nullable=True,
    )
    latitude: Mapped[float | None] = mapped_column(
        REAL,
        CheckConstraint(
            _LATITUDE_CHECK,
            name="ck_cooling_centres_latitude",
        ),
        nullable=True,
    )
    longitude: Mapped[float | None] = mapped_column(
        REAL,
        CheckConstraint(
            _LONGITUDE_CHECK,
            name="ck_cooling_centres_longitude",
        ),
        nullable=True,
    )
    location_source: Mapped[str | None] = mapped_column(
        Text,
        CheckConstraint(
            "(latitude IS NULL AND longitude IS NULL AND location_source IS NULL) OR "
            "(latitude IS NOT NULL AND longitude IS NOT NULL AND location_source IS NOT "
            "NULL AND (location_source = 'manual' OR (location_source = 'postcode' AND "
            "postcode IS NOT NULL)))",
            name="ck_cooling_centres_location_source",
        ),
        nullable=True,
    )
    bookings: Mapped[list[Booking]] = relationship(
        back_populates="centre", passive_deletes="all"
    )

    @validates("area")
    def validate_area(self, key, value):
        return optional_text(value, key, 100)

    @property
    def opening_hours(self):
        """Keep the existing string/null interface without storing a second copy."""
        return format_opening_hours(self.opens_at_minutes, self.closes_at_minutes)

    @opening_hours.setter
    def opening_hours(self, value):
        # Validate the entire input before changing either endpoint.
        opens, closes = parse_opening_hours(value)
        self.opens_at_minutes = opens
        self.closes_at_minutes = closes

    @property
    def is_archived(self):
        """Derive archival state without storing a second flag."""
        return self.deleted_at is not None

    def as_dict(self):
        """Keep internal time and archival markers out of public responses."""
        values = super().as_dict()
        values.pop("opens_at_minutes")
        values.pop("closes_at_minutes")
        values.pop("deleted_at")
        values["opening_hours"] = self.opening_hours
        values["is_archived"] = self.is_archived
        return values


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'cancelled')"),
        CheckConstraint("needs_reassignment IN (0, 1)"),
        Index(
            "idx_bookings_one_active_per_request",
            "request_id",
            unique=True,
            sqlite_where=text("status = 'active'"),
        ),
        Index(
            "idx_bookings_active_centre",
            "centre_id",
            sqlite_where=text("status = 'active'"),
        ),
        Index("idx_bookings_request", "request_id"),
        Index(
            "idx_bookings_reassignment",
            "id",
            sqlite_where=text("needs_reassignment = 1"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("support_requests.id"))
    centre_id: Mapped[int] = mapped_column(ForeignKey("cooling_centres.id"))
    status: Mapped[str] = mapped_column(Text, default="active", server_default="active")
    needs_reassignment: Mapped[bool] = mapped_column(
        SQLiteBoolean, default=False, server_default=text("0")
    )
    created_at: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)
    request: Mapped[SupportRequest] = relationship(back_populates="bookings")
    centre: Mapped[CoolingCentre] = relationship(back_populates="bookings")


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        CheckConstraint("length(trim(action)) > 0"),
        CheckConstraint("length(trim(entity_type)) > 0"),
        CheckConstraint("entity_id > 0"),
        CheckConstraint("length(trim(staff_user_id)) > 0"),
        CheckConstraint("length(trim(created_at)) > 0"),
        Index("idx_audit_logs_entity", "entity_type", "entity_id", "id"),
        Index("idx_audit_logs_staff", "staff_user_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    action: Mapped[str] = mapped_column(Text)
    entity_type: Mapped[str] = mapped_column(Text)
    entity_id: Mapped[int] = mapped_column(Integer)
    staff_user_id: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    before_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class DuplicateReview(Base):
    __tablename__ = "duplicate_reviews"
    __table_args__ = (
        CheckConstraint("length(version_low) > 0"),
        CheckConstraint("length(version_high) > 0"),
        CheckConstraint("decision IN ('accepted', 'rejected')"),
        CheckConstraint("length(trim(staff_user_id)) > 0"),
        CheckConstraint("length(trim(created_at)) > 0"),
        CheckConstraint("request_id_low > 0 AND request_id_low < request_id_high"),
        UniqueConstraint(
            "request_id_low", "request_id_high", "version_low", "version_high"
        ),
        Index("idx_duplicate_reviews_high", "request_id_high", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id_low: Mapped[int] = mapped_column(ForeignKey("support_requests.id"))
    request_id_high: Mapped[int] = mapped_column(ForeignKey("support_requests.id"))
    version_low: Mapped[str] = mapped_column(Text)
    version_high: Mapped[str] = mapped_column(Text)
    decision: Mapped[str] = mapped_column(Text)
    staff_user_id: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    request_low: Mapped[SupportRequest] = relationship(
        foreign_keys=[request_id_low], back_populates="reviews_as_low"
    )
    request_high: Mapped[SupportRequest] = relationship(
        foreign_keys=[request_id_high], back_populates="reviews_as_high"
    )


class AiSuggestion(Base):
    """An AI suggestion saved for staff review (US08b).

    The AI's values are never changed after saving; staff edits are kept in the
    staff_* columns. Only one suggestion per request can be pending at a time.
    """

    __tablename__ = "ai_suggestions"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'rejected')"),
        CheckConstraint("source IN ('recorded_ai_output', 'test_fixture')"),
        CheckConstraint(
            "category IS NULL OR category IN ('cooling_space', 'welfare_visit', 'practical_assistance')"
        ),
        CheckConstraint(
            "priority IS NULL OR priority IN ('low', 'medium', 'high', 'urgent')"
        ),
        CheckConstraint(
            "staff_category IS NULL OR staff_category IN ('cooling_space', 'welfare_visit', 'practical_assistance')"
        ),
        CheckConstraint(
            "staff_priority IS NULL OR staff_priority IN ('low', 'medium', 'high', 'urgent')"
        ),
        CheckConstraint("length(trim(summary)) > 0"),
        CheckConstraint("length(trim(reason)) > 0"),
        CheckConstraint("length(trim(support_option)) > 0"),
        CheckConstraint("length(trim(created_by)) > 0"),
        CheckConstraint("length(trim(created_at)) > 0"),
        CheckConstraint("length(trim(request_updated_at)) > 0"),
        Index(
            "idx_ai_suggestions_one_pending_per_request",
            "request_id",
            unique=True,
            sqlite_where=text("status = 'pending'"),
        ),
        Index("idx_ai_suggestions_request", "request_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("support_requests.id"))
    status: Mapped[str] = mapped_column(
        Text, default="pending", server_default="pending"
    )
    source: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str] = mapped_column(Text)
    support_option: Mapped[str] = mapped_column(Text)
    # A JSON list of text items, as returned by the AI.
    missing_information: Mapped[str] = mapped_column(Text)
    staff_category: Mapped[str | None] = mapped_column(Text, nullable=True)
    staff_priority: Mapped[str | None] = mapped_column(Text, nullable=True)
    staff_support_option: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(Text)
    # The request version (its updated_at) that the AI assessed, so a later
    # change to the request can be detected before staff act on the suggestion.
    request_updated_at: Mapped[str] = mapped_column(Text)
    edited_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    edited_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class EmergencyFlag(Base):
    """A possible emergency found in a request's description (US10c).

    Raised automatically from fixed word patterns, never by the AI. It stays open
    until staff close it as escalated (simulated) or dismissed, with a note.
    Closed flags are final and no flag is ever deleted (see sqlite_integrity.py).
    """

    __tablename__ = "emergency_flags"
    __table_args__ = (
        CheckConstraint(
            "status IN ('open', 'escalated', 'dismissed')",
            name="ck_emergency_flags_status",
        ),
        CheckConstraint(
            "(status = 'open' AND closed_by IS NULL AND closed_at IS NULL "
            "AND closed_for_revision IS NULL AND note IS NULL) "
            "OR (status IN ('escalated', 'dismissed') "
            "AND closed_by IS NOT NULL AND length(trim(closed_by)) > 0 "
            "AND closed_at IS NOT NULL AND length(trim(closed_at)) > 0 "
            "AND typeof(closed_for_revision) = 'integer' AND closed_for_revision >= 1 "
            "AND typeof(note) = 'text' AND length(trim(note)) > 0 AND length(note) <= 500)",
            name="ck_emergency_flags_closing_fields",
        ),
        CheckConstraint(
            "json_valid(groups) AND json_type(groups) = 'array' AND json_array_length(groups) > 0",
            name="ck_emergency_flags_groups",
        ),
        CheckConstraint(
            "typeof(raised_for_revision) = 'integer' AND raised_for_revision >= 1",
            name="ck_emergency_flags_raised_for_revision",
        ),
        CheckConstraint(
            "length(trim(raised_at)) > 0", name="ck_emergency_flags_raised_at"
        ),
        Index(
            "idx_emergency_flags_one_open_per_request",
            "request_id",
            unique=True,
            sqlite_where=text("status = 'open'"),
        ),
        Index("idx_emergency_flags_request", "request_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("support_requests.id"))
    # A JSON list of group names, never the request text.
    groups: Mapped[str] = mapped_column(Text)
    raised_for_revision: Mapped[int] = mapped_column(Integer)
    raised_at: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="open", server_default="open")
    closed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    closed_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    closed_for_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


# SQLite triggers are the small schema feature ordinary ORM constraints cannot
# express. Their SQL has one definition in sqlite_integrity.py.
for history_table, statements in (
    (AuditLog.__table__, AUDIT_HISTORY_TRIGGERS),
    (DuplicateReview.__table__, DUPLICATE_REVIEW_HISTORY_TRIGGERS),
    (EmergencyFlag.__table__, EMERGENCY_FLAG_TRIGGERS),
):
    for statement in statements:
        event.listen(
            history_table, "after_create", DDL(statement).execute_if(dialect="sqlite")
        )
