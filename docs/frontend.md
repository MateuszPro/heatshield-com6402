# Django support request interface

## Local frontend and API integration

The Django pages are served at `/requests/` (list, search and filters) and
`/requests/<id>/` (request details and status update). `/` redirects to the
request list. Django's `config.api` service uses Python's standard-library
`urllib` to exchange JSON over HTTP with Flask at
`HEATSHIELD_API_URL` (default `http://127.0.0.1:5000`). The service rejects
non-loopback API URLs.

The frontend uses only:

- `GET /api/requests` to list and filter requests.
- `PATCH /api/requests/<id>` to change a request's status.

The Flask API has no `GET /api/requests/<id>` endpoint. For a detail page,
Django retrieves the list response and selects the requested ID. This is
suitable for the current small project dataset; pagination or a dedicated
detail endpoint should be agreed before the dataset grows.

The request list uses a table on larger screens and stacked request cards on
smaller screens. Both layouts show the same status and priority labels.
Keyboard users can use the skip link to reach the main content.

Search and filtering logic remains in Flask. Django sends the supported
`q`, `category`, `status`, `priority` and `area` parameters to Flask and renders
the returned results. The interface search form itself uses POST, keeping
search input out of the browser URL. The search box suggests known town/city
and area values; before forwarding `q`, Django checks the unfiltered records
and forwards only a canonical known location (an exact match or a unique
partial match). It rejects terms matching a resident name or containing
digits. Area filters are selected from known areas. Arbitrary search text is
not forwarded to Flask, so resident names and telephone numbers are not
included in API query strings. Area filters remain supported as required by
US05.
Filter choices are drawn from the unfiltered request list even after another
filter is applied, so areas and location suggestions remain available when a
filtered search returns no results. The detail page's "Back to all requests"
link resets the filters; browser Back returns to the previous page and may ask
to resubmit a filtered form.

## Security and integration limitations

The staff interface and Flask request endpoints are **unauthenticated**.
Resident information is displayed on both list and detail pages. Keep the
applications bound to loopback for local development, use fictional data only,
and do not deploy or expose them publicly until the shared US06a staff
authentication is implemented and agreed.

Staff-attributed status-change audit logging is also outstanding under US06b.
The interface does not claim that status changes have an authenticated staff
identity or an audit trail. The underlying statuses `open`, `in_progress`,
`resolved` and `cancelled` remain provisional until team agreement.

Bootstrap 5.3.3 CSS and JavaScript are loaded from jsDelivr with Subresource
Integrity attributes. Internet access is needed for those assets; the custom
stylesheet provides only small branding and layout adjustments.

For PowerShell run commands and fictional local demonstration records, see the
[README local interface instructions](../README.md#run-the-support-request-interface-locally).
