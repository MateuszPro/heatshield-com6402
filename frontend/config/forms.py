from django import forms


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
