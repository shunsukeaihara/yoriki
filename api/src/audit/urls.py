from rest_framework.routers import DefaultRouter

from .views import AuditLogViewSet

router = DefaultRouter()

router.register("v1/audit_logs", AuditLogViewSet, basename="audit_log_viewset")

urlpatterns = router.urls
