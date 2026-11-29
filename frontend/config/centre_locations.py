"""Present centre locations and build links from finite, authorised centre coordinates."""

from hashlib import sha256
from urllib.parse import urlencode
import re

from backend.centre_location import canonical_postcode, coordinate
from django.conf import settings
from django import forms
from django.core import signing
from django.core.exceptions import ValidationError

PROPOSAL_SALT = "heatshield.centre-location-preview"
CONFIRMATION_SALT = "heatshield.centre-location-consent"


def valid_coordinates(latitude, longitude):
    """Apply the API's WGS84 numeric boundaries before using external links."""
    try:
        coordinate(latitude, "latitude")
        coordinate(longitude, "longitude")
    except ValueError:
        return False
    return True


def valid_location_record(record):
    """Accept the optional public fields, including legacy responses with no location."""
    address, postcode = record.get("address"), record.get("postcode")
    if address is not None:
        if (
            not isinstance(address, str)
            or not 0 < len(address) <= 250
            or address != address.strip()
            or "\x00" in address
        ):
            return False
        try:
            address.encode("utf-8")
        except UnicodeEncodeError:
            return False
    try:
        if canonical_postcode(postcode) != postcode:
            return False
    except ValueError:
        return False
    lat, lon, source = (
        record.get(key) for key in ("latitude", "longitude", "location_source")
    )
    return (lat is None and lon is None and source is None) or (
        valid_coordinates(lat, lon)
        and (source == "manual" or (source == "postcode" and postcode is not None))
    )


def maps_links(latitude, longitude):
    """Use only the destination coordinates in fixed, keyless Google Maps URLs."""
    if not valid_coordinates(latitude, longitude):
        return {}
    pair = f"{latitude},{longitude}"
    return {
        "search_url": "https://www.google.com/maps/search/?"
        + urlencode({"api": 1, "query": pair}),
        "directions_url": "https://www.google.com/maps/dir/?"
        + urlencode({"api": 1, "destination": pair}),
    }


def display_location(centre):
    """Annotate an authorised centre with presentation-only location details."""
    source = centre.get("location_source")
    links = (
        maps_links(centre.get("latitude"), centre.get("longitude"))
        if source in ("manual", "postcode")
        else {}
    )
    return {
        **centre,
        **links,
        "accuracy": {
            "postcode": "Approximate location",
            "manual": "Confirmed location",
        }.get(source),
        "map_status": "Closed"
        if not centre["is_open"]
        else "Full"
        if not centre["available_places"]
        else "Open",
    }


def map_configuration():
    """Enable the isolated map only for explicit and syntactically safe settings."""
    key = settings.HEATSHIELD_GOOGLE_MAPS_API_KEY or ""
    map_id = settings.HEATSHIELD_GOOGLE_MAPS_MAP_ID or ""
    if (
        settings.HEATSHIELD_MAPS_ENABLED
        and isinstance(key, str)
        and isinstance(map_id, str)
        and re.fullmatch(r"[A-Za-z0-9_-]{1,255}", key)
        and (map_id == "DEMO_MAP_ID" or re.fullmatch(r"[A-Fa-f0-9]{1,64}", map_id))
    ):
        return {"key": key, "mapId": map_id}
    return None


def canonical_spacing(value):
    """Canonicalise ASCII case and spaces for form comparison; Flask verifies format."""
    try:
        return canonical_postcode(value)
    except ValueError:
        raise ValidationError("Enter a full UK postcode.") from None


def read_preview(token, staff_id, centre_id, address, postcode):
    """Check the lifetime, staff identity and location context of a displayed preview."""
    try:
        preview = signing.loads(token, salt=PROPOSAL_SALT, max_age=600)
    except signing.BadSignature:
        raise ValidationError(
            "Find the location again or preview your correction.",
            code="discard_preview",
        ) from None
    if (
        preview["staff"],
        preview["centre"],
        preview["address"],
        preview["postcode"],
    ) != (staff_id, centre_id, address, postcode):
        raise ValidationError(
            "The address or postcode has changed. Find the location again or preview your correction.",
            code="discard_preview",
        )
    return preview


def confirm_preview(token):
    """Bind explicit staff consent to this exact signed preview."""
    return signing.dumps(
        sha256(token.encode("utf-8")).hexdigest(), salt=CONFIRMATION_SALT
    )


def preview_is_confirmed(token, confirmation):
    try:
        digest = signing.loads(confirmation, salt=CONFIRMATION_SALT, max_age=600)
    except signing.BadSignature:
        return False
    return digest == sha256(token.encode("utf-8")).hexdigest()


class CentreLocationForm(forms.Form):
    """Represent a lookup proposal independently of the centre metadata form."""

    address = forms.CharField(label="Street address", max_length=250, required=False)
    postcode = forms.CharField(label="Full UK postcode", max_length=32, required=False)
    location_mode = forms.ChoiceField(
        widget=forms.HiddenInput,
        label="Location action",
        required=False,
        choices=(
            ("keep", "Save address and postcode only; keep an unchanged location"),
            ("proposal", "Use the postcode lookup"),
            ("manual", "Set or correct coordinates manually"),
            ("clear", "Clear the saved coordinates"),
        ),
        initial="keep",
    )
    # Native number constraints would block submission even for keep/clear.
    # Django validates the numeric range when these controls are in use.
    latitude = forms.FloatField(
        required=False,
        min_value=-90,
        max_value=90,
        widget=forms.TextInput(attrs={"inputmode": "decimal"}),
    )
    longitude = forms.FloatField(
        required=False,
        min_value=-180,
        max_value=180,
        widget=forms.TextInput(attrs={"inputmode": "decimal"}),
    )
    location_confirmed = forms.BooleanField(
        label="I confirm this location is correct", required=False
    )
    proposal = forms.CharField(
        required=False, max_length=4096, widget=forms.HiddenInput
    )

    removal = forms.CharField(required=False, max_length=4096, widget=forms.HiddenInput)
    confirmed_preview = forms.CharField(
        required=False, max_length=1024, widget=forms.HiddenInput
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.is_bound:
            mode = self.data.get(self.add_prefix("location_mode")) or "keep"
            unused = {
                "keep": (
                    "latitude",
                    "longitude",
                    "location_confirmed",
                    "proposal",
                    "confirmed_preview",
                    "removal",
                ),
                "clear": (
                    "latitude",
                    "longitude",
                    "location_confirmed",
                    "proposal",
                    "confirmed_preview",
                ),
                "manual": ("proposal", "confirmed_preview", "removal"),
                "proposal": ("removal",),
            }.get(mode, ())
            if unused:
                # Work on the form's own copy; the signed edit baseline stays intact.
                self.data = self.data.copy()
                for name in unused:
                    self.data.pop(self.add_prefix(name), None)
        for field in ("address", "postcode", "latitude", "longitude"):
            self.fields[field].widget.attrs["class"] = "form-control"

    def clean_address(self):
        value = self.cleaned_data["address"]
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValidationError("Enter valid Unicode text.") from None
        return value or None

    def clean_postcode(self):
        return canonical_spacing(self.cleaned_data["postcode"])

    def changes(self, baseline, staff_id, centre_id):
        """Build a partial API mutation using the staff member's original context."""
        data = self.cleaned_data
        changes = {
            key: data[key]
            for key in ("address", "postcode")
            if key in self.data and data[key] != (baseline or {}).get(key)
        }
        mode = data["location_mode"] or "keep"
        if mode == "keep":
            return changes
        if mode == "clear":
            return {
                **changes,
                "latitude": None,
                "longitude": None,
                "location_source": None,
            }
        if not data["location_confirmed"]:
            raise ValidationError(
                "Confirm the proposed or manually entered coordinates before saving."
            )
        lat, lon = data["latitude"], data["longitude"]
        if not valid_coordinates(lat, lon):
            raise ValidationError("Enter both latitude and longitude.")
        source = "manual"
        if mode == "proposal":
            preview = read_preview(
                data["proposal"], staff_id, centre_id, data["address"], data["postcode"]
            )
            if preview.get("location_source") == "postcode" and (lat, lon) == (
                preview["latitude"],
                preview["longitude"],
            ):
                source = "postcode"
                changes["lookup_receipt"] = preview["lookup_receipt"]
        if baseline is not None:
            changes["expected_location"] = {
                key: baseline[key] for key in ("address", "postcode")
            }
        return {
            **changes,
            "latitude": lat,
            "longitude": lon,
            "location_source": source,
            "location_confirmed": True,
        }
