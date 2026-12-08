from django.apps import AppConfig
from django.conf import settings


class DevtoolsConfig(AppConfig):
    """開発の確認用の道具（偽のLLM・連携先、確認用のデータ）。Modelを持たない。管理コマンドは DEBUG のときだけ動く"""

    default_auto_field = "django.db.models.BigAutoField"
    name = "devtools"

    def ready(self):
        # 設定は DEBUG のときだけ真になる（app/settings.py）
        if settings.YORIKI_DEV_FAKE_OAUTH:
            from . import fake_oauth  # noqa: PLC0415  Modelの読み込み後でないとimportできない

            fake_oauth.install()
