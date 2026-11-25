import re

from django import forms


CATEGORIES = (
    ("cooling_space", "Cooling space"),
    ("welfare_visit", "Welfare visit"),
    ("practical_assistance", "Practical assistance"),
)
PRIORITIES = (
    ("low", "Low"),
    ("medium", "Medium"),
    ("high", "High"),
    ("urgent", "Urgent"),
)


class SupportRequestForm(forms.Form):
    resident_name = forms.CharField(label="Resident name", max_length=100)
    phone_number = forms.CharField(label="Phone number", max_length=100)
    town_city = forms.CharField(label="Town/city", max_length=100)
    area = forms.CharField(label="Area", max_length=100)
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

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )
        self.fields["phone_number"].widget.attrs["type"] = "tel"

    def clean_phone_number(self):
        value = self.cleaned_data["phone_number"]
        if not re.fullmatch(r"\+?[0-9 ()-]+", value) or not 7 <= sum(
            character.isdigit() for character in value
        ) <= 15:
            raise forms.ValidationError(
                "Enter a valid phone number with 7 to 15 digits."
            )
        return value

    def mark_invalid_fields(self):
        for name in self.errors:
            if name in self.fields:
                self.fields[name].widget.attrs.update({
                    "aria-invalid": "true",
                    "aria-describedby": f"id_{name}_error",
                })


class SuggestionEditForm(forms.Form):
    category = forms.ChoiceField(
        label="Suggested category", choices=(("", "Not assessed"), *CATEGORIES)
    )
    priority = forms.ChoiceField(
        label="Suggested operational priority", choices=(("", "Not assessed"), *PRIORITIES)
    )
    support_option = forms.CharField(label="Suggested support option", max_length=200)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )


class SuggestionApprovalForm(forms.Form):
    centre_id = forms.IntegerField(label="Cooling centre", min_value=1, required=False)
    confirm = forms.BooleanField(
        label="I confirm I have reviewed this suggestion and want to approve it."
    )

    def __init__(self, *args, centres, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["centre_id"].widget = forms.Select(
            attrs={"class": "form-select"},
            choices=[("", "Approve without a booking")] + [
                (centre["id"], f"{centre['name']} - {centre['available_places']} places")
                for centre in centres
            ],
        )


class SuggestionRejectionForm(forms.Form):
    reason = forms.CharField(
        label="Reason for rejection", min_length=1, max_length=500,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3}),
    )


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


class ReassignmentForm(forms.Form):
    booking_id = forms.ChoiceField(
        label="Affected booking",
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
        self.fields["booking_id"].choices = [
            ("", "Select an affected booking"),
            *((str(booking["id"]),
               f"Booking #{booking['id']} - Request #{booking['request_id']} "
               f"at {booking['centre_name']}")
              for booking in bookings),
        ]
        self.fields["new_centre_id"].choices = [
            ("", "Select a destination centre"),
            *((str(centre["id"]),
               f"{centre['name']} - {centre['available_places']} places available")
              for centre in centres),
        ]
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-select"
        if self.is_bound:
            for name in self.errors:
                self.fields[name].widget.attrs.update({
                    "aria-invalid": "true",
                    "aria-describedby": f"id_{name}_error",
                })
