from django.conf import settings
from django.contrib import admin
from django.contrib.staticfiles.urls import staticfiles_urlpatterns
from django.urls import URLPattern, URLResolver, include, path
from django.views.decorators.csp import csp_override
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

# Swagger UI。開発時（DEBUG）だけ。本体をCDNから読み、インラインのスクリプトを使うので、CSP（SECURE_CSP）を付けない。
# スキーマ（/api/schema/）はすべての環境で返す（backend-conventions.md §5）
if settings.DEBUG:
    urlpatterns += [
        path("api/schema/swagger-ui/", csp_override({})(SpectacularSwaggerView.as_view(url_name="schema"))),
    ]

# 確認用の道具（devtools/urls.py。スケジュールを今動かす、偽の連携先）。開発時（DEBUG）だけ
if settings.DEBUG:
    urlpatterns += [path("api/", include("devtools.urls"))]

# 開発時（DEBUG）だけ、Uvicornから静的ファイルを配る。本番はnginxが配る
if settings.DEBUG:
    urlpatterns += staticfiles_urlpatterns()
