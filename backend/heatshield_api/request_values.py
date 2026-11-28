"""Shared runtime request choices; released migration definitions stay frozen."""

CATEGORIES = ("cooling_space", "welfare_visit", "practical_assistance")
PRIORITIES = ("low", "medium", "high", "urgent")
STATUSES = ("open", "in_progress", "resolved", "cancelled")
OPEN_REQUEST_STATUSES = ("open", "in_progress")


def choices_message(choices):
    return "Must be one of: " + ", ".join(choices) + "."
