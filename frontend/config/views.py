
from django.http import HttpResponse


def home(request):
    """Display the HeatShield starting page."""
    return HttpResponse(
        "<h1>HeatShield</h1>"
        "<p>Django frontend is running successfully.</p>"
    )
