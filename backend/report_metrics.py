"""Framework-independent display precision and invariants shared by dashboard readers."""

from unicodedata import normalize


def unicode_casefold(value):
    """Use HeatShield's existing NFC then casefold identity for locality searches."""
    return normalize("NFC", value).casefold()


def area_key(town_city, area):
    return (
        unicode_casefold((town_city or "").strip()),
        unicode_casefold((area or "").strip()),
    )


def whole_percent(numerator, denominator, *, empty):
    """Match the original US07 KPI rounding and its per-card empty value."""
    return round(numerator * 100 / denominator) if denominator else empty


def available_places(capacity, active, *, bookable):
    return max(0, capacity - active) if bookable else 0


def occupancy_percent(active, capacity):
    """Keep the uncapped occupancy ratio, displayed to one decimal place."""
    return round(active * 100 / capacity, 1) if capacity else None
