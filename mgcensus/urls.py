from django.contrib import admin
from django.urls import include, path

from census.dashboard import (category_dashboard, coverage_dashboard, dashboard_index, farm_map_dashboard,
                              histogram_dashboard)

urlpatterns = [
    path("", include("census.urls")),
    # Must come before admin.site.urls, which would otherwise catch it
    path("admin/dashboard/", admin.site.admin_view(dashboard_index), name="admin-dashboard"),
    path("admin/dashboard/categories/<slug:metric>/", admin.site.admin_view(category_dashboard),
         name="admin-dashboard-categories"),
    path("admin/dashboard/coverage/", admin.site.admin_view(coverage_dashboard), name="admin-dashboard-coverage"),
    path("admin/dashboard/map/", admin.site.admin_view(farm_map_dashboard), name="admin-dashboard-map"),
    path("admin/dashboard/<slug:metric>/", admin.site.admin_view(histogram_dashboard),
         name="admin-dashboard-histogram"),
    path("admin/", admin.site.urls),
]
