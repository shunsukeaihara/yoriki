from django.conf import settings
from django.contrib import admin
from django.contrib.staticfiles.urls import staticfiles_urlpatterns
from django.urls import URLPattern, URLResolver, include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from utils.views import PingAPIView

urlpatterns: list[URLPattern | URLResolver] = [
    path(
        "api/",
        include(
            [
                path("ping/", PingAPIView.as_view()),
                path("admin/", admin.site.urls),
                path("accounts/", include("allauth.urls")),
                path("schema/", SpectacularAPIView.as_view(), name="schema"),
                path("schema/swagger-ui/", SpectacularSwaggerView.as_view(url_name="schema")),
                path("", include("user.urls")),
                path("", include("llm.urls")),
                path("", include("stream.urls")),
                path("", include("conversation.urls")),
                path("", include("run.urls")),
                path("", include("runtime.urls")),
                path("", include("artifact.urls")),
                path("", include("skill.urls")),
                path("", include("connector.urls")),
                path("", include("task.urls")),
                path("", include("delivery.urls")),
                path("", include("usage.urls")),
                path("", include("plugin.urls")),
                path("", include("audit.urls")),
            ]
        ),
    ),
]

# 確認用の偽の連携先（devtools/fake_oauth.py）。設定は DEBUG のときだけ真になる
if settings.YORIKI_DEV_FAKE_OAUTH:
    urlpatterns += [path("api/", include("devtools.urls"))]

# 開発時（DEBUG）だけ、Uvicornから静的ファイルを配る。本番はnginxが配る
if settings.DEBUG:
    urlpatterns += staticfiles_urlpatterns()
