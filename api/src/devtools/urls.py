"""確認用の道具の画面とAPI。app/urls.py が DEBUG のときだけ `api/` の下に入れる"""

from django.conf import settings
from django.urls import path

from . import schedule

urlpatterns = [
    # スケジュールを今動かす（docs/development.md §6.4）
    path("dev/schedules/<str:uid>/fire/", schedule.fire, name="dev_schedule_fire"),
]

# 偽の同意の画面（fake_oauth.AUTHORIZE_PATHS と同じパス）。設定は DEBUG のときだけ真になる
if settings.YORIKI_DEV_FAKE_OAUTH:
    from . import fake_oauth

    urlpatterns += [
        path("dev/fake_oauth/<str:service>/authorize/", fake_oauth.authorize, name="dev_fake_oauth_authorize")
    ]
