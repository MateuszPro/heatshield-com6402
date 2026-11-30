
# This file defines the Django application URLs.
# Staff can log in and log out using Django's authentication.
# Only active staff members are allowed to use the login page.
# Django Admin is used to manage staff accounts.

from django.contrib import admin
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path

from .ai_review import suggestion_action
from .audit import audit_detail, audit_list
from .bookings import booking_detail, booking_list
from .centre_maps import allocation_basemap
from .closure_impact import closure_impact
from .duplicate_review import duplicate_review_action
from .report_export import export_report
from .request_management import request_delete, request_edit
from .views import centre_map, cooling_centres, home, request_create, request_detail, request_list, centre_form, centre_action


urlpatterns = [
    path("admin/", admin.site.urls),

    path(
        "login/",
        LoginView.as_view(
            template_name="registration/login.html",
            authentication_form=AdminAuthenticationForm,
            next_page="home",
        ),
        name="login",
    ),

    path(
        "logout/",
        LogoutView.as_view(next_page="login"),
        name="logout",
    ),

    path("", home, name="home"),
    path("reports/export/", export_report, name="report-export"),
    path("audit/", audit_list, name="audit-list"),
    path("audit/<str:event_id>/", audit_detail, name="audit-detail"),
    path("requests/", request_list, name="request-list"),
    path("requests/new/", request_create, name="request-create"),
    path("requests/<int:request_id>/", request_detail, name="request-detail"),
    path("requests/<int:request_id>/edit/", request_edit, name="request-edit"),
    path("requests/<int:request_id>/delete/", request_delete, name="request-delete"),
    path("requests/<int:request_id>/location/", request_detail, {"location_action": True}, name="request-location-action"),
    path("requests/<int:request_id>/ai/", suggestion_action, name="suggestion-action"),
    path("bookings/", booking_list, name="booking-list"),
    path("bookings/<int:booking_id>/", booking_detail, name="booking-detail"),
    path("requests/<int:request_id>/duplicate-reviews/", duplicate_review_action, name="duplicate-review-action"),
    path("centres/", cooling_centres, name="centres"),
    path("centres/map/", centre_map, name="centre-map"),
    path("maps/allocation-basemap/", allocation_basemap, name="allocation-basemap"),
    path("centres/<int:centre_id>/closure-impact/", closure_impact, name="closure-impact"),
    path("centres/new/", centre_form, name="centre-create"),
    path("centres/<int:centre_id>/edit/", centre_form, name="centre-edit"),
    path("centres/<int:centre_id>/reopen/", centre_action, {"operation": "reopen"}, name="centre-reopen"),
    path("centres/<int:centre_id>/archive/", centre_action, {"operation": "archive"}, name="centre-archive"),
]
