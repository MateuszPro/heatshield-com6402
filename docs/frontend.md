# Django support request interface

## Local frontend and API integration

The Django pages are served at `/requests/` (list, search and filters) and
`/requests/<id>/` (request details and status update). `/` is the staff
dashboard. Django's `config.api` service uses Python's standard-library
`urllib` to exchange JSON with Flask at `HEATSHIELD_FLASK_API_URL` (default
`http://127.0.0.1:5000`). The shared URL validation requires HTTPS for remote
servers, bypasses proxies for loopback HTTP and rejects redirects.

The support-request frontend uses:

- `GET /api/requests` to list and filter requests.
- `PATCH /api/requests/<id>` to change a request's status.

For a detail page, Django still retrieves the list response and selects the
requested ID. Flask now also provides protected `GET /api/requests/<id>`;
adopting that endpoint in the interface remains a separate change. Agree any
pagination requirement before the dataset grows.

The request list uses a table on larger screens and stacked request cards on
smaller screens. Both layouts show the same status and priority labels.
Keyboard users can use the skip link to reach the main content.

Search and filtering logic remains in Flask. Django sends the supported
`q`, `category`, `status`, `priority` and `area` parameters to Flask and renders
the returned results. The interface search form itself uses POST, keeping
search input out of the browser URL. The search box suggests known town/city
and area values; before forwarding `q`, Django checks the unfiltered records
and forwards only a canonical known location (an exact match or a unique
partial match), even when that location contains digits or also appears in a
resident's name. Area filters are selected from known areas. Arbitrary search
text that does not resolve to a known location is not forwarded to Flask.
Flask searches location fields, not resident names or telephone numbers. Area
filters remain supported as required by US05.
Filter choices are drawn from the unfiltered request list even after another
filter is applied, so areas and location suggestions remain available when a
filtered search returns no results. The detail page's "Back to all requests"
link resets the filters; browser Back returns to the previous page and may ask
to resubmit a filtered form.

## Security and integration limitations

The pages require active Django staff and the `HeatShield Request Viewers` or
`HeatShield Request Editors` group. Django issues short-lived request-scoped
tokens with the authenticated staff ID. Flask verifies `requests:read` for
listing and `requests:write` for updates, including manually submitted forms.
Editors receive both permissions; viewers receive read access only.

Resident information is displayed on both list and detail pages. Keep the
applications bound to loopback for local development, use fictional data only,
and do not treat these development settings as production-ready.

Actual status changes now persist a US06b audit event with the verified staff
identity in the same transaction as the request update. Audit failure rolls
both back; no-op or rejected updates create no success event. Existing booking
restrictions remain enforced by Flask. The statuses `open`, `in_progress`,
`resolved` and `cancelled` remain subject to wider team agreement.

Bootstrap 5.3.3 CSS and JavaScript are loaded from jsDelivr with Subresource
Integrity attributes. Internet access is needed for those assets; the custom
stylesheet provides only small branding and layout adjustments.

For local setup, group provisioning and run commands, see the
[README local setup](../README.md#local-development-setup).
