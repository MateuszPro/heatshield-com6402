"""Render isolated Google Maps documents from validated centre display fields."""

from secrets import token_urlsafe

from django.template.loader import render_to_string

from .centre_locations import map_configuration, valid_coordinates


def _render_frame(request, markers, mode):
    config = map_configuration()
    if not config or not markers:
        return None
    return render_to_string(
        "centre_map_frame.html",
        {
            "markers": markers,
            "configuration": config,
            "nonce": token_urlsafe(24),
            "mode": mode,
            "parent_origin": request.build_absolute_uri("/").rstrip("/")
            if mode == "workspace"
            else None,
        },
    )


def render_location_preview(request, latitude, longitude, label):
    """Expose only a single coordinate pair and its staff-facing label."""
    if label not in (
        "Approximate location",
        "Corrected location",
        "Confirmed location",
    ):
        return None
    if not valid_coordinates(latitude, longitude):
        return None
    return _render_frame(
        request,
        [{"latitude": latitude, "longitude": longitude, "label": label}],
        "preview",
    )


def render_workspace_map(request, centres):
    """Index the textual directions links and send only marker details to the frame."""
    markers = []
    for centre in centres:
        if centre.get("directions_url") and not centre.get("is_archived"):
            centre["map_index"] = len(markers)
            markers.append(
                {
                    field: centre[field]
                    for field in (
                        "name",
                        "latitude",
                        "longitude",
                        "map_status",
                        "capacity",
                        "available_places",
                        "opening_hours",
                        "accuracy",
                    )
                }
            )
    return _render_frame(request, markers, "workspace"), bool(markers)
