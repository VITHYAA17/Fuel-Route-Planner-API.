from django.contrib import admin
from django.urls import path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView, SpectacularRedocView

from routing.views import health_check, route_plan, fuel_stations

urlpatterns = [
    path('admin/', admin.site.urls),

    # Versioned API
    path('api/v1/route/optimize/', route_plan, name='route-plan'),
    path('api/v1/fuel-stations/', fuel_stations, name='fuel-stations'),
    path('api/v1/health/', health_check, name='health-check'),

    # Legacy unversioned (kept for backwards compatibility)
    path('api/route-plan/', route_plan, name='route-plan-legacy'),
    path('api/health/', health_check, name='health-check-legacy'),

    # OpenAPI / Swagger
    path('api/schema/', SpectacularAPIView.as_view(), name='schema'),
    path('api/docs/', SpectacularSwaggerView.as_view(url_name='schema'), name='swagger-ui'),
    path('api/redoc/', SpectacularRedocView.as_view(url_name='schema'), name='redoc'),
]
