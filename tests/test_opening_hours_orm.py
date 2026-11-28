"""Keep the legacy ORM hours interface over structured minute storage.

All persisted cases use the shared isolated Flask database and fictional centres.
Assertions exercise the model interface, without depending on parser internals.
"""

import pytest
from sqlalchemy.orm import Session

from backend.heatshield_api.db import get_engine, get_session, transaction
from backend.heatshield_api.models import CoolingCentre


HOURS_CASES = [
    pytest.param("09:00-18:00", 540, 1080, "09:00-18:00", id="ordinary"),
    pytest.param("22:00-06:00", 1320, 360, "22:00-06:00", id="overnight"),
    pytest.param("09:00-09:00", 540, 540, "09:00-09:00", id="equal-endpoints"),
    pytest.param("00:00-00:01", 0, 1, "00:00-00:01", id="midnight"),
    pytest.param("23:59-00:00", 1439, 0, "23:59-00:00", id="last-minute"),
    pytest.param("\t 08:05-17:09 \n", 485, 1029, "08:05-17:09", id="trimmed"),
    pytest.param(None, None, None, None, id="null"),
    pytest.param("", None, None, None, id="empty"),
    pytest.param("\u2003 \t\n", None, None, None, id="unicode-whitespace"),
]


def assert_reloaded_hours(centre_id, opens, closes, formatted):
    """Read a new ORM identity rather than relying on a setter's cached value."""
    with Session(get_engine()) as independent:
        saved = independent.get(CoolingCentre, centre_id)
        assert saved is not None
        assert (saved.opens_at_minutes, saved.closes_at_minutes) == (opens, closes)
        assert saved.opening_hours == formatted
        assert saved.name == "Fictional ORM Hours Hall"
        assert saved.capacity == 3
        assert saved.is_open is True
        assert saved.as_dict() == {
            "id": centre_id, "name": "Fictional ORM Hours Hall", "capacity": 3,
            "is_open": True, "area": None, "opening_hours": formatted,
            "is_archived": False,
            "address": None,
            "postcode": None,
            "latitude": None,
            "longitude": None,
            "location_source": None,
        }


@pytest.mark.parametrize("value, opens, closes, formatted", HOURS_CASES)
def test_legacy_hours_constructor_persists_structured_endpoints(
    app, value, opens, closes, formatted,
):
    with app.app_context():
        session = get_session()
        with transaction(session):
            centre = CoolingCentre(
                name="Fictional ORM Hours Hall", capacity=3, opening_hours=value,
            )
            assert (centre.opens_at_minutes, centre.closes_at_minutes) == (opens, closes)
            assert centre.opening_hours == formatted
            session.add(centre)
            session.flush()
            centre_id = centre.id
        assert_reloaded_hours(centre_id, opens, closes, formatted)


@pytest.mark.parametrize("value, opens, closes, formatted", HOURS_CASES)
def test_legacy_hours_setter_replaces_or_clears_both_persisted_endpoints(
    app, value, opens, closes, formatted,
):
    with app.app_context():
        session = get_session()
        with transaction(session):
            centre = CoolingCentre(
                name="Fictional ORM Hours Hall", capacity=3,
                opening_hours="12:15-13:45",
            )
            session.add(centre)
            session.flush()
            centre_id = centre.id
        with transaction(session):
            centre = session.get(CoolingCentre, centre_id)
            centre.opening_hours = value
            assert (centre.opens_at_minutes, centre.closes_at_minutes) == (opens, closes)
            assert centre.opening_hours == formatted
        assert_reloaded_hours(centre_id, opens, closes, formatted)


@pytest.mark.parametrize("invalid", [
    pytest.param(12, id="integer"),
    pytest.param(True, id="boolean"),
    pytest.param(1.5, id="real"),
    pytest.param(b"09:00-18:00", id="bytes"),
    pytest.param([], id="list"),
    pytest.param({}, id="dictionary"),
    pytest.param("24:00-18:00", id="invalid-opening-hour"),
    pytest.param("09:60-18:00", id="invalid-opening-minute"),
    pytest.param("07:30-25:00", id="invalid-closing-hour"),
    pytest.param("07:30-18:60", id="invalid-closing-minute"),
    pytest.param("9:00-18:00", id="missing-leading-zero"),
    pytest.param("09:00 -18:00", id="internal-space"),
    pytest.param("09:00\u201318:00", id="wrong-separator"),
    pytest.param("09:00-18:00x", id="too-long"),
    pytest.param("09:00-18:0\x00", id="embedded-nul"),
    pytest.param("\ud800", id="high-surrogate"),
    pytest.param("\udfff", id="low-surrogate"),
    pytest.param("\uff10\uff19:\uff10\uff10-\uff11\uff18:\uff10\uff10", id="non-ascii-digits"),
])
def test_invalid_legacy_setter_preserves_the_previous_pair(invalid):
    centre = CoolingCentre(
        name="Fictional ORM Hours Hall", capacity=3, opening_hours="22:00-06:00",
    )
    with pytest.raises(ValueError, match="opening_hours"):
        centre.opening_hours = invalid
    assert (centre.opens_at_minutes, centre.closes_at_minutes) == (1320, 360)
    assert centre.opening_hours == "22:00-06:00"


def test_invalid_setter_on_persisted_centre_leaves_the_database_unchanged(app):
    with app.app_context():
        session = get_session()
        with transaction(session):
            centre = CoolingCentre(
                name="Fictional ORM Hours Hall", capacity=3,
                opening_hours="22:00-06:00",
            )
            session.add(centre)
            session.flush()
            centre_id = centre.id
        with transaction(session):
            centre = session.get(CoolingCentre, centre_id)
            with pytest.raises(ValueError, match="opening_hours"):
                centre.opening_hours = "07:30-25:00"
            assert (centre.opens_at_minutes, centre.closes_at_minutes) == (1320, 360)
            assert not session.is_modified(centre)
        assert_reloaded_hours(centre_id, 1320, 360, "22:00-06:00")


@pytest.mark.parametrize("opens, closes, formatted", [
    pytest.param(540, 1080, "09:00-18:00", id="ordinary"),
    pytest.param(1320, 360, "22:00-06:00", id="overnight"),
    pytest.param(0, 1439, "00:00-23:59", id="boundaries"),
    pytest.param(0, 0, "00:00-00:00", id="equal-midnight"),
    pytest.param(None, None, None, id="unspecified"),
])
def test_structured_constructor_derives_legacy_hours_after_reload(
    app, opens, closes, formatted,
):
    with app.app_context():
        session = get_session()
        with transaction(session):
            centre = CoolingCentre(
                name="Fictional ORM Hours Hall", capacity=3,
                opens_at_minutes=opens, closes_at_minutes=closes,
            )
            assert centre.opening_hours == formatted
            session.add(centre)
            session.flush()
            centre_id = centre.id
        assert_reloaded_hours(centre_id, opens, closes, formatted)


def test_derived_hours_follow_endpoint_changes_and_orm_expiration(app):
    with app.app_context():
        session = get_session()
        with transaction(session):
            centre = CoolingCentre(
                name="Fictional ORM Hours Hall", capacity=3,
                opening_hours="09:00-18:00",
            )
            session.add(centre)
            session.flush()
            centre_id = centre.id
        with transaction(session):
            centre = session.get(CoolingCentre, centre_id)
            assert centre.opening_hours == "09:00-18:00"
            centre.opens_at_minutes = 1320
            centre.closes_at_minutes = 360
            assert centre.opening_hours == "22:00-06:00"
            session.flush()
            session.expire(centre)
            assert centre.opening_hours == "22:00-06:00"
        assert_reloaded_hours(centre_id, 1320, 360, "22:00-06:00")
