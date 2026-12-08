"""確認用の道具の画面。app/urls.py が、使う設定のときだけ `api/` の下に入れる"""

from django.urls import path

from . import fake_oauth

urlpatterns = [
    # 偽の同意の画面（fake_oauth.AUTHORIZE_PATH と同じパス）
    path("dev/fake_oauth/authorize/", fake_oauth.authorize, name="dev_fake_oauth_authorize"),
]
