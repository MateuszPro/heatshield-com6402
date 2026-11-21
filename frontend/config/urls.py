
from django.contrib import admin
from django.urls import path

from .views import home, request_detail, request_list


urlpatterns = [
    path("admin/", admin.site.urls),
    path("", home, name="home"),
    path("requests/", request_list, name="request-list"),
    path("requests/<int:request_id>/", request_detail, name="request-detail"),
]
