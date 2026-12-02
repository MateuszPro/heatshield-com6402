import re

from backend.centre_location import canonical_postcode
from django import forms


CATEGORIES = (
    ("cooling_space", "Cooling space"),
    ("welfare_visit", "Welfare visit"),
    ("practical_assistance", "Practical assistance"),
)
STATUSES = (
    ("open", "Open"),
    ("in_progress", "In progress"),
    ("resolved", "Resolved"),
    ("cancelled", "Cancelled"),
)
PRIORITIES = (
    ("low", "Low"),
    ("medium", "Medium"),
    ("high", "High"),
    ("urgent", "Urgent"),
)


class SupportPostcodeField(forms.CharField):
    def __init__(self, **kwargs):
        super().__init__(
            label="Support location postcode", max_length=32, strip=False,
            help_text="HeatShield sends new or unresolved postcodes to Postcodes.io to obtain an approximate position.",
            widget=forms.TextInput(attrs={"autocomplete": "off", "class": "form-control"}),
            **kwargs,
        )

    def to_python(self, value):
        try:
            return canonical_postcode(value)
        except ValueError as error:
            raise forms.ValidationError("Enter a full UK postcode.") from error


def validate_phone_number(value):
    """Allow an optional leading +, spaces, brackets and hyphens."""
    if not re.fullmatch(r"\+?[0-9 ()-]+", value) or not 7 <= sum(
        character.isdigit() for character in value
    ) <= 15:
        raise forms.ValidationError("Enter a valid phone number with 7 to 15 digits.")
    return value


class SupportRequestForm(forms.Form):
    resident_name = forms.CharField(label="Resident name", max_length=100)
    phone_number = forms.CharField(label="Phone number", max_length=100)
    town_city = forms.CharField(label="Support town/city", max_length=100)
    area = forms.CharField(label="Support area", max_length=100)
    category = forms.ChoiceField(
        label="Support category", choices=(("", "Select a category"), *CATEGORIES)
    )
    priority = forms.ChoiceField(
        label="Operational priority", choices=PRIORITIES, initial="medium"
    )
    description = forms.CharField(
        label="Description", required=False, max_length=2000,
        widget=forms.Textarea(attrs={"rows": 4}),
    )

    postcode = SupportPostcodeField(required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )
        self.fields["phone_number"].widget.attrs["type"] = "tel"

    def clean(self):
        cleaned = super().clean()
        if {"latitude", "longitude", "location_source", "lookup_receipt"}.intersection(self.data):
            self.add_error("postcode", "Coordinates can only be supplied by the postcode lookup.")
        return cleaned

    def api_values(self):
        fields = ("resident_name", "phone_number", "town_city", "area", "category", "priority", "description")
        values = {name: self.cleaned_data[name] for name in fields}
        if self.cleaned_data["postcode"]:
            values["postcode"] = self.cleaned_data["postcode"]
        return values

    def clean_phone_number(self):
        return validate_phone_number(self.cleaned_data["phone_number"])

    def mark_invalid_fields(self):
        for name in self.errors:
            if name in self.fields:
                self.fields[name].widget.attrs.update({
                    "aria-invalid": "true",
                    "aria-describedby": f"id_{name}_error",
                })


class RequestEditForm(forms.Form):
    """Edit the resident-visible fields; status and location stay separate."""

    resident_name = forms.CharField(label="Resident name", max_length=100)
    phone_number = forms.CharField(label="Phone number", max_length=100)
    description = forms.CharField(
        label="Description", required=False, max_length=2000,
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    category = forms.ChoiceField(label="Support category", choices=CATEGORIES)
    priority = forms.ChoiceField(label="Operational priority", choices=PRIORITIES)
    expected_request_updated_at = forms.CharField(widget=forms.HiddenInput())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.HiddenInput):
                continue
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select)
                else "form-control"
            )
        self.fields["phone_number"].widget.attrs["type"] = "tel"
        if self.is_bound:
            for name in self.errors:
                if name in self.fields and not isinstance(
                    self.fields[name].widget, forms.HiddenInput
                ):
                    self.fields[name].widget.attrs.update({
                        "aria-invalid": "true",
                        "aria-describedby": f"id_{name}_error",
                    })

    def clean_phone_number(self):
        return validate_phone_number(self.cleaned_data["phone_number"])

    def api_values(self):
        return {
            name: self.cleaned_data[name]
            for name in (
                "resident_name", "phone_number", "description", "category",
                "priority",
            )
        }


NO_CHANGE = ""
CLEAR_STAFF_VALUE = "__clear__"


def _label(choices, value):
    return dict(choices).get(value, "Not assessed")


class SuggestionEditForm(forms.Form):
    """Save only the fields staff explicitly change or clear.

    Blank means "leave this field alone"; the clear choice restores the AI
    value by sending JSON null, which is the Flask PATCH contract.
    """

    category = forms.ChoiceField(
        label="Category", required=False,
        choices=((NO_CHANGE, "No change"), (CLEAR_STAFF_VALUE, "Use AI value (clear)"),
                 *CATEGORIES),
    )
    priority = forms.ChoiceField(
        label="Operational priority", required=False,
        choices=((NO_CHANGE, "No change"), (CLEAR_STAFF_VALUE, "Use AI value (clear)"),
                 *PRIORITIES),
    )
    support_option = forms.CharField(
        label="Support option", required=False, max_length=200,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    clear_support_option = forms.BooleanField(
        label="Clear the staff support option and use the AI value", required=False,
    )
    expected_edited_at = forms.CharField(
        required=False,
        widget=forms.HiddenInput(attrs={"id": "id_edit_expected_edited_at"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.HiddenInput):
                continue
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs["class"] = "form-check-input"
            else:
                field.widget.attrs["class"] = (
                    "form-select" if isinstance(field.widget, forms.Select)
                    else "form-control"
                )

    def clean(self):
        cleaned = super().clean()
        changes = {}
        for field in ("category", "priority"):
            value = cleaned.get(field)
            if value == CLEAR_STAFF_VALUE:
                changes[field] = None
            elif value:
                changes[field] = value
        support = (cleaned.get("support_option") or "").strip()
        if cleaned.get("clear_support_option") and support:
            self.add_error(
                "support_option", "Enter text or clear the staff value, not both."
            )
        elif cleaned.get("clear_support_option"):
            changes["support_option"] = None
        elif support:
            changes["support_option"] = support
        if not changes and not self.errors:
            raise forms.ValidationError(
                "Choose at least one field to change or clear."
            )
        cleaned["changes"] = changes
        cleaned["expected_edited_at"] = cleaned.get("expected_edited_at") or None
        return cleaned


class SuggestionApprovalForm(forms.Form):
    """Record explicit confirmation of the values approval will apply."""

    confirm = forms.BooleanField(
        label="I confirm I have reviewed this suggestion and want to approve it."
    )
    safety_confirm = forms.BooleanField(
        label="Confirm the category and priority shown for approval."
    )
    expected_edited_at = forms.CharField(
        required=False,
        widget=forms.HiddenInput(attrs={"id": "id_approve_expected_edited_at"}),
    )

    def __init__(self, *args, category=None, priority=None, flagged=False,
                 has_staff_support_option=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.effective_category = category
        self.effective_priority = priority
        self.flagged = flagged
        self.has_staff_support_option = has_staff_support_option
        self.fields["confirm"].widget.attrs["class"] = "form-check-input"
        self.fields["safety_confirm"].widget.attrs["class"] = "form-check-input"
        self.fields["safety_confirm"].label = (
            "I confirm approval will apply "
            f"{_label(CATEGORIES, category)} and {_label(PRIORITIES, priority)}."
        )

    def clean(self):
        cleaned = super().clean()
        problems = []
        if self.effective_category is None or self.effective_priority is None:
            problems.append("Save an assessed category and priority before approval.")
        if self.flagged and not self.has_staff_support_option:
            problems.append(
                "Enter a staff support option before approving a "
                "suggestion with safety flags."
            )
        if not cleaned.get("confirm"):
            problems.append("Confirm that you want to approve this suggestion.")
        if not cleaned.get("safety_confirm"):
            problems.append("Confirm the category and priority approval will apply.")
        if problems:
            raise forms.ValidationError(problems)
        cleaned["safety_review"] = {
            "category": self.effective_category,
            "priority": self.effective_priority,
        }
        cleaned["expected_edited_at"] = cleaned.get("expected_edited_at") or None
        return cleaned


class SuggestionRejectionForm(forms.Form):
    reason = forms.CharField(
        label="Reason for rejection", min_length=1, max_length=500,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3}),
    )
    expected_edited_at = forms.CharField(
        required=False,
        widget=forms.HiddenInput(attrs={"id": "id_reject_expected_edited_at"}),
    )

    def clean(self):
        cleaned = super().clean()
        cleaned["expected_edited_at"] = cleaned.get("expected_edited_at") or None
        return cleaned


EMERGENCY_OUTCOMES = (
    ("escalated", "Record escalation"),
    ("dismissed", "Dismiss flag"),
)


class EmergencyCloseForm(forms.Form):
    """Record a simulated escalation or dismissal for one flag."""

    flag_id = forms.IntegerField(min_value=1, widget=forms.HiddenInput())
    outcome = forms.ChoiceField(
        label="Decision",
        choices=EMERGENCY_OUTCOMES,
        error_messages={"invalid_choice": "Choose escalation or dismissal."},
    )
    note = forms.CharField(
        label="Staff note",
        max_length=500,
        min_length=1,
        strip=True,
        widget=forms.Textarea(attrs={"rows": 3}),
        error_messages={
            "required": "Enter a staff note.",
            "min_length": "Enter a staff note.",
            "max_length": "The staff note must be 500 characters or fewer.",
        },
    )
    expected_request_updated_at = forms.CharField(widget=forms.HiddenInput())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.HiddenInput):
                continue
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )
        note = self.fields["note"]
        note.widget.attrs.update({
            "aria-describedby": "emergency-note-help",
            "placeholder": "Record what you checked or did outside HeatShield.",
        })
        if self.is_bound:
            for name in self.errors:
                if name in self.fields and not isinstance(
                    self.fields[name].widget, forms.HiddenInput
                ):
                    self.fields[name].widget.attrs.update({
                        "aria-invalid": "true",
                        "aria-describedby": f"id_{name}_error emergency-note-help",
                    })

    def clean_note(self):
        value = self.cleaned_data["note"].strip()
        if not value:
            raise forms.ValidationError("Enter a staff note.")
        return value


class BookingForm(forms.Form):
    request_id = forms.IntegerField(label="Support request")
    centre_id = forms.IntegerField(label="Cooling centre")

    def __init__(self, *args, centres, requests=None, **kwargs):
        super().__init__(*args, **kwargs)
        if requests is not None:
            self.fields["request_id"].widget = forms.Select(choices=[
                ("", "Select a support request"),
                *((record["id"], f"Request #{record['id']} - {record['town_city']}")
                  for record in requests),
            ])
        self.fields["centre_id"].widget = forms.Select(choices=[
            ("", "Select a cooling centre"),
            *((centre["id"], f"{centre['name']} - {centre['available_places']} places")
              for centre in centres),
        ])
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )
        if self.is_bound:
            for name in self.errors:
                self.fields[name].widget.attrs.update({
                    "aria-invalid": "true",
                    "aria-describedby": f"id_{name}_error",
                })


class CloseCentreForm(forms.Form):
    centre_id = forms.IntegerField(
        min_value=1,
        widget=forms.HiddenInput(),
    )
    confirm_closure = forms.BooleanField(
        required=True,
        error_messages={"required": "Confirm the centre closure before continuing."},
    )


class _AffectedBookingSelect(forms.Select):
    def create_option(self, name, value, *args, **kwargs):
        option = super().create_option(name, value, *args, **kwargs)
        if value:
            option["attrs"]["data-current-centre"] = self.current_centres[value]
        return option


class ReassignmentForm(forms.Form):
    same_centre_error = "Choose a different destination. This booking is already at that centre."
    booking_id = forms.ChoiceField(
        label="Affected booking",
        widget=_AffectedBookingSelect,
        error_messages={"invalid_choice": "Choose an affected booking."},
    )
    new_centre_id = forms.ChoiceField(
        label="Available destination centre",
        error_messages={
            "invalid_choice": (
                "This centre may be closed, full or no longer available. "
                "Refresh to see the current destinations."
            )
        },
    )

    def __init__(self, *args, bookings, centres, **kwargs):
        super().__init__(*args, **kwargs)
        current_centres = {str(booking["id"]): str(booking["centre_id"]) for booking in bookings}
        self.fields["booking_id"].widget.current_centres = current_centres
        self.fields["booking_id"].choices = [
            ("", "Select an affected booking"),
            *((str(booking["id"]),
               f"Booking #{booking['id']} - Request #{booking['request_id']} "
               f"at {booking['centre_name']}")
              for booking in bookings),
        ]
        self.destination_options = [
            (str(centre["id"]), f"{centre['name']} - {centre['available_places']} places available")
            for centre in centres
        ]
        current_centre = current_centres.get(str(self["booking_id"].value()))
        self.has_booking = current_centre is not None
        alternatives = [
            (value, label) for value, label in self.destination_options
            if self.has_booking and value != current_centre
        ]
        self.has_destinations = bool(alternatives)
        destination = self.fields["new_centre_id"]
        destination.choices = [
            ("", "Select a destination centre"),
            *alternatives,
        ]
        if not self.has_destinations:
            destination.widget.attrs["disabled"] = True
        if self.is_bound and self.has_booking and self["new_centre_id"].value() == current_centre:
            destination.error_messages["invalid_choice"] = self.same_centre_error
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-select"
        if self.is_bound:
            for name in self.errors:
                self.fields[name].widget.attrs.update({
                    "aria-invalid": "true",
                    "aria-describedby": f"id_{name}_error",
                })

    def clean(self):
        values = super().clean()
        if hasattr(self.data, "getlist"):
            for name in self.fields:
                if len(self.data.getlist(name)) > 1:
                    self.add_error(name, "Submit one selection for this field.")
        return values


class CentreForm(forms.Form):
    """One form for centre creation/editing; the API remains authoritative."""

    name = forms.CharField(label="Centre name", max_length=100)
    area = forms.CharField(label="Area", max_length=100, required=False)
    capacity = forms.IntegerField(min_value=0, max_value=9223372036854775807)
    opens_at = forms.TimeField(
        label="Opening time", required=False, input_formats=["%H:%M"],
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time", "step": "60"}),
    )
    closes_at = forms.TimeField(
        label="Closing time", required=False, input_formats=["%H:%M"],
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time", "step": "60"}),
    )
    baseline = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"
        if self.is_bound:
            for name in self.errors:
                if name in self.fields:
                    self.fields[name].widget.attrs.update({
                        "aria-invalid": "true", "aria-describedby": f"id_{name}_error",
                    })

    def clean(self):
        values = super().clean()
        for name in ("name", "area"):
            if name in values:
                try:
                    values[name].encode("utf-8")
                except UnicodeEncodeError:
                    self.add_error(name, "Enter valid Unicode text.")
        if bool(values.get("opens_at")) != bool(values.get("closes_at")):
            missing = "closes_at" if values.get("opens_at") else "opens_at"
            self.add_error(missing, "Provide both opening and closing times, or leave both blank.")
        return values

    def api_values(self):
        """Build the existing canonical string/null public API representation."""
        opens, closes = self.cleaned_data["opens_at"], self.cleaned_data["closes_at"]
        return {
            "name": self.cleaned_data["name"],
            "capacity": self.cleaned_data["capacity"],
            "area": self.cleaned_data["area"] or None,
            "opening_hours": f"{opens:%H:%M}-{closes:%H:%M}" if opens is not None else None,
        }


class CentreConfirmationForm(forms.Form):
    confirm = forms.BooleanField(
        label="I confirm this action", required=True,
        error_messages={"required": "Confirm this centre action before continuing."},
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
