
# This file allows Django to communicate with the Flask API.
# It uses the currently authenticated Django staff member.
# Django generates a JWT before sending the request.
# Flask verifies the token and returns cooling centre data.
# API errors are handled without exposing sensitive details.

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings

from .api_tokens import issue_booking_token


class FlaskAPIError(Exception):
    """Represent a problem communicating with Flask."""


def get_cooling_centres(user):
    """Retrieve cooling centres using the Django staff identity."""

    # Generate a token from the authenticated staff account.
    token = issue_booking_token(user)

    # Use the server address from Django's configuration.
    base_url = settings.HEATSHIELD_FLASK_API_URL.rstrip("/")

    api_request = Request(
        f"{base_url}/api/centres",
        headers={"Authorization": f"Bearer {token}"},
    )

    try:
        # Send the request directly from Django to Flask.
        with urlopen(api_request, timeout=5) as response:
            centres = json.load(response)

    except (HTTPError, URLError, TimeoutError, ValueError) as error:
        raise FlaskAPIError(
            "Cooling centre information is currently unavailable."
        ) from error

    if not isinstance(centres, list):
        raise FlaskAPIError("Unexpected response from the Flask API.")

    return centres
