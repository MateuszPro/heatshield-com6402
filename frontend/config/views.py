
# This file provides the Django staff home page.
# Only logged-in and active staff members can access it.
# Unauthorised visitors are redirected to the login page.

from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import render

from .flask_client import FlaskAPIError, get_cooling_centres


@staff_member_required(login_url="login")
def home(request):
    """Display the HeatShield staff home page."""

    return render(request, "home.html")


@staff_member_required(login_url="login")
def cooling_centres(request):
    """Display cooling centres for an authorised staff member."""

    try:
        # Flask authorises the user using their Django group.
        centres = get_cooling_centres(request.user)

    except FlaskAPIError:
        return render(
            request,
            "centres.html",
            {"centres": [], "error": "The cooling centre API is unavailable."},
            status=503,
        )

    return render(request, "centres.html", {"centres": centres})
