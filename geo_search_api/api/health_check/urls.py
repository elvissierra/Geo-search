from django.urls import path

from .views import HealthCheckView, HealthCheckClusterView, ReadinessCheckView

urlpatterns = [
    path("", HealthCheckView.as_view()),
    path("cluster", HealthCheckClusterView.as_view()),
    path("ready", ReadinessCheckView.as_view()),
]
