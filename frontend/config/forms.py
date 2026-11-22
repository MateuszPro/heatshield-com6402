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
