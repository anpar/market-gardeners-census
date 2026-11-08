from django.contrib import admin
from django.urls import include, path

from census.dashboard import farm_area_dashboard

urlpatterns = [
    path("", include("census.urls")),
    # Must come before admin.site.urls, which would otherwise catch it
    path("admin/dashboard/", admin.site.admin_view(farm_area_dashboard), name="admin-dashboard"),
    path("admin/", admin.site.urls),
]
