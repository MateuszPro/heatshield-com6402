"""Shared runtime request choices; released migration definitions stay frozen."""

CATEGORIES = ("cooling_space", "welfare_visit", "practical_assistance")
PRIORITIES = ("low", "medium", "high", "urgent")
STATUSES = ("open", "in_progress", "resolved", "cancelled")
OPEN_REQUEST_STATUSES = ("open", "in_progress")


def cooling_booking_ineligibility(category, status):
    """Classify an existing, undeleted request for real or simulated bookings."""
    if category != "cooling_space":
        return "not_cooling_space"
    if status not in OPEN_REQUEST_STATUSES:
        return "request_not_bookable"
    return None


def choices_message(choices):
    return "Must be one of: " + ", ".join(choices) + "."
