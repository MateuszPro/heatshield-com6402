"""Render isolated Google Maps documents from validated centre display fields."""

from math import floor
from secrets import token_urlsafe

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, HttpResponseBadRequest
from django.template.loader import render_to_string
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET

from .api_tokens import EDITORS_GROUP, VIEWERS_GROUP
from .centre_locations import map_configuration, valid_coordinates
from .flask_client import FlaskAPIError, get_cooling_centres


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


def _catalogue_bounds(centres):
    """Round the entire operational catalogue outwards to quarter-degree cells."""
    points = [
        (row["latitude"], row["longitude"] % 360)
        for row in centres
        if valid_coordinates(row.get("latitude"), row.get("longitude"))
        and abs(row["latitude"]) <= 85.05112878
    ]
    if not points:
        return {"south": 49.5, "west": -8.5, "north": 61, "east": 2}
    latitudes, longitudes = zip(*points, strict=True)
    ordered = sorted(longitudes)
    # Cut at the largest empty arc so a catalogue spanning the date line stays local.
    following = ordered[1:] + [ordered[0] + 360]
    gap = max(range(len(ordered)), key=lambda i: following[i] - ordered[i])
    start = following[gap] % 360
    span = 360 - (following[gap] - ordered[gap])
    west = floor(start * 4) / 4
    east = (floor((start + span) * 4) + 1) / 4
    if east - west >= 360:
        west, east = -180, 180
    else:
        west, east = (west + 180) % 360 - 180, (east + 180) % 360 - 180
    return {
        "south": max(-85.05112878, floor(min(latitudes) * 4) / 4),
        "north": min(85.05112878, (floor(max(latitudes) * 4) + 1) / 4),
        "west": west,
        "east": east,
    }


@never_cache
@xframe_options_sameorigin
@require_GET
def allocation_basemap(request):
    """Serve the same neutral basemap URL for every source and allocation plan."""
    if not (
        request.user.is_active
        and request.user.is_staff
        and request.user.groups.filter(name__in=(VIEWERS_GROUP, EDITORS_GROUP)).exists()
    ):
        raise PermissionDenied
    if request.META.get("QUERY_STRING"):
        return HttpResponseBadRequest()
    config = map_configuration()
    if not config:
        return HttpResponse(status=503)
    try:
        centres = get_cooling_centres(request.user)
    except FlaskAPIError:
        centres = []
    document = render_to_string(
        "centre_map_frame.html",
        {
            "configuration": config,
            "bounds": _catalogue_bounds(centres),
            "mode": "basemap",
            "nonce": token_urlsafe(24),
            "parent_origin": request.build_absolute_uri("/").rstrip("/"),
        },
    )
    response = HttpResponse(document)
    # Enforce the opaque origin even if a staff member opens the frame URL directly.
    # The shared nonce/provider policy remains in the document's CSP meta element.
    response.headers["Content-Security-Policy"] = (
        "sandbox allow-scripts; frame-ancestors 'self'"
    )
    response.headers["Referrer-Policy"] = "no-referrer"
    return response
