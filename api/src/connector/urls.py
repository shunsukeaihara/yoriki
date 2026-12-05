from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import (
    AppConnectorViewSet,
    ConnectorVersionViewSet,
    ConnectorViewSet,
    DatabaseConnectionViewSet,
    OAuthAppViewSet,
    PersonalConnectorViewSet,
    oauth_callback,
)

router = DefaultRouter()

router.register("v1/database_connections", DatabaseConnectionViewSet, basename="database_connection_viewset")
router.register("v1/connectors", ConnectorViewSet, basename="connector_viewset")
router.register(
    "v1/connectors/(?P<connector>[^/]+)/versions", ConnectorVersionViewSet, basename="connector_version_viewset"
)

router.register("v1/oauth_apps", OAuthAppViewSet, basename="oauth_app_viewset")

router.register("app/v1/connectors", AppConnectorViewSet, basename="app_connector_viewset")
router.register("app/v1/personal_connectors", PersonalConnectorViewSet, basename="app_personal_connector_viewset")

urlpatterns = [
    # プロバイダの同意の画面から戻る口（画面の遷移なのでAPIの版を付けない。design.md §4.9.7）
    path("connector/oauth/callback/", oauth_callback, name="connector_oauth_callback"),
    *router.urls,
]
