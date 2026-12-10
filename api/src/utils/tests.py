import logging

import pytest
from django.apps import apps
from django.contrib.auth.models import AnonymousUser, Group, Permission
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse
from django.middleware.csp import ContentSecurityPolicyMiddleware, get_nonce
from django.template import engines
from django.test import RequestFactory
from django.urls import URLResolver, get_resolver
from rest_framework import serializers
from rest_framework.permissions import AllowAny
from rest_framework.routers import APIRootView
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView

from llm.factories import LLMConnectionFactory
from user.factories import SSOProviderFactory, UserFactory

from .backends import PasswordBackend
from .crypto import encrypt_secret
from .fields import ENCRYPTED_SECRET_FIELDS
from .lock import lock
from .logs import MaskFileTokens
from .permissions import AppUser, DenyAll, require_permission


@pytest.mark.django_db
def test_ping(api_client):
    res = api_client.get("/api/ping/")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def _allowed(permission, user) -> bool:
    request = RequestFactory().get("/")
    request.user = user
    return permission().has_permission(request, None)


class TestPermissions:
    @pytest.mark.django_db
    @pytest.mark.parametrize(
        ("user_kwargs", "expected"),
        [
            # AppUser, DenyAll
            ({}, (True, False)),
            ({"is_superuser": True}, (True, False)),
            ({"is_active": False}, (False, False)),
        ],
    )
    def test_app_user_and_deny_all(self, user_kwargs, expected):
        user = UserFactory.create(**user_kwargs)
        assert (_allowed(AppUser, user), _allowed(DenyAll, user)) == expected

    @pytest.mark.parametrize("permission", [AppUser, DenyAll, require_permission("user.view_user")])
    def test_anonymous_is_denied(self, permission):
        assert _allowed(permission, AnonymousUser()) is False

    @pytest.mark.django_db
    def test_require_permission_by_user_permission(self, app_user):
        permission = require_permission("user.view_user")
        assert _allowed(permission, app_user) is False
        app_user.user_permissions.add(Permission.objects.get(codename="view_user"))
        app_user = type(app_user).objects.get(pk=app_user.pk)  # permissionのキャッシュを捨てる
        assert _allowed(permission, app_user) is True

    @pytest.mark.django_db
    def test_require_permission_by_group(self, app_user):
        # Groupに付けたpermissionでも許可される
        group = Group.objects.create(name="テスト用のGroup")
        group.permissions.add(Permission.objects.get(codename="view_user"))
        app_user.groups.add(group)
        assert _allowed(require_permission("user.view_user"), app_user) is True

    @pytest.mark.django_db
    def test_platform_admin_has_every_permission(self, platform_admin):
        assert _allowed(require_permission("user.view_user"), platform_admin) is True

    def test_every_view_declares_permission_classes(self):
        """既定（DenyAll）のままのViewがない。書き忘れたViewは誰も使えないので、ここで見つける。
        ルーターが作るAPIの一覧のページ（APIRootView）は使わないので、閉じたままにする"""
        missing = [
            pattern.lookup_str
            for pattern in _url_patterns(get_resolver().url_patterns)
            if (cls := getattr(pattern.callback, "cls", None)) is not None
            and issubclass(cls, APIView)
            and not issubclass(cls, APIRootView)
            and DenyAll in cls.permission_classes
        ]
        assert missing == []


def _url_patterns(patterns):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from _url_patterns(pattern.url_patterns)
        else:
            yield pattern


class TestPasswordBackend:
    @pytest.mark.django_db
    def test_sso_limits_password_login_to_platform_admin(self):
        users = (UserFactory.create(username="admin", is_superuser=True), UserFactory.create(username="taro"))
        for user in users:
            user.set_password("pass-for-test")
            user.save()
        backend = PasswordBackend()
        # ユーザー名（Django管理画面）とメールアドレス（Yorikiのログイン画面）のどちらでもよい
        assert backend.authenticate(None, username="taro", password="pass-for-test") == users[1]
        assert backend.authenticate(None, username="TARO@example.co.jp", password="pass-for-test") == users[1]
        assert backend.authenticate(None, username="taro", password="wrong") is None

        SSOProviderFactory.create()
        assert backend.authenticate(None, username="admin", password="pass-for-test") == users[0]
        assert backend.authenticate(None, username="taro", password="pass-for-test") is None

    @pytest.mark.django_db
    def test_ambiguous_email_is_rejected(self):
        for name in ("a", "b"):
            user = UserFactory.create(username=name, email="same@example.co.jp")
            user.set_password("pass-for-test")
            user.save()
        assert PasswordBackend().authenticate(None, username="same@example.co.jp", password="pass-for-test") is None


class TestAdminSite:
    @pytest.mark.django_db
    def test_only_platform_admin(self, api_client, app_user, platform_admin):
        for user, status in ((app_user, 302), (platform_admin, 200)):
            api_client.force_login(user)
            assert api_client.get("/api/admin/").status_code == status


class TestContentSecurityPolicy:
    """Djangoが返す応答のCSP（settings.SECURE_CSP。deployment.md §4.1）"""

    @staticmethod
    def _directives(response) -> dict[str, str]:
        policy = response["Content-Security-Policy"]
        return dict(part.strip().split(" ", 1) for part in policy.split(";"))

    @pytest.mark.django_db
    def test_api_and_admin_get_strict_policy(self, api_client, platform_admin):
        api_client.force_login(platform_admin)
        for url in ("/api/ping/", "/api/admin/", "/api/admin/llm/llmconnection/"):
            res = api_client.get(url)
            assert res.status_code == 200, url
            directives = self._directives(res)
            assert directives["default-src"] == "'none'"
            assert directives["script-src"] == "'self'"
            assert directives["frame-ancestors"] == "'none'"
            assert "unsafe-inline" not in res["Content-Security-Policy"]

    def test_inline_style_in_template_is_allowed_by_nonce(self):
        """管理画面のテンプレートの <style {% csp_nonce_attr %}> と、ヘッダーのnonceが一致する"""
        request = RequestFactory().get("/")
        template = engines["django"].from_string("{% load static %}<style {% csp_nonce_attr %}>a{}</style>")

        middleware = ContentSecurityPolicyMiddleware(lambda request: HttpResponse())
        middleware.process_request(request)
        response = middleware.process_response(request, HttpResponse(template.render(request=request)))
        nonce = get_nonce(request)
        assert f'nonce="{nonce}"' in response.content.decode()
        assert self._directives(response)["style-src"] == f"'self' 'nonce-{nonce}'"

    @pytest.mark.django_db
    def test_swagger_ui_only_when_debug(self, api_client, app_user):
        """Swagger UIは開発時だけ（テストはDEBUG=False）。スキーマはログインした利用者に返す"""
        api_client.force_login(app_user)
        assert api_client.get("/api/schema/swagger-ui/").status_code == 404
        assert api_client.get("/api/schema/").status_code == 200


@pytest.mark.django_db
def test_lock_can_be_acquired_twice_in_sequence():
    for _ in range(2):
        with lock("test-lock", timeout=1):
            pass


class TestSecretField:
    """EncryptedSecretField と SecretValue（llm.models.LLMConnection の api_key で確かめる）"""

    @pytest.mark.django_db
    def test_assignment_encrypts_and_never_shows_plaintext(self):
        connection = LLMConnectionFactory.build(api_key="sk-0123456789abcd")
        assert "sk-0123" not in connection.api_key.ciphertext
        assert str(connection.api_key) == "****abcd"
        assert "sk-0123" not in repr(connection.api_key)
        assert connection.api_key.reveal() == "sk-0123456789abcd"
        connection.api_key = ""
        assert not connection.api_key
        assert str(connection.api_key) == ""

    def test_invalid_key_is_improperly_configured(self, settings):
        settings.YORIKI_SECRET_ENCRYPTION_KEYS = ["not-a-fernet-key"]
        with pytest.raises(ImproperlyConfigured):
            encrypt_secret("x")


@pytest.mark.django_db
def test_encrypted_secret_fields_are_current_models():
    # マイグレーションを当てた後でも、鍵の入れ替えの対象は今のモデルだけ（過去の形のモデルを含めない）
    assert ENCRYPTED_SECRET_FIELDS
    for model, _name in ENCRYPTED_SECRET_FIELDS:
        assert apps.get_model(model._meta.label) is model


def test_file_tokens_are_masked_in_access_logs():
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4", "GET", "/api/files/abcDEF_-1/?x=1", "1.1", 200),
        None,
    )
    MaskFileTokens().filter(record)
    assert record.getMessage() == '1.2.3.4 - "GET /api/files/***/?x=1 HTTP/1.1" 200'


class TestExceptionHandler:
    @staticmethod
    def _response(errors):
        class View(APIView):
            authentication_classes = ()
            permission_classes = (AllowAny,)

            def post(self, request):
                raise serializers.ValidationError(errors)

        return View.as_view()(APIRequestFactory().post("/"))

    def test_messages_outside_validate_are_wrapped_in_lists(self):
        # validate() の外（save()・ビュー）で出した文字列のエラーも、画面が受ける配列にする
        res = self._response({"task": "通知先が必要です", "non_field_errors": "停止できません"})
        assert res.status_code == 400
        assert res.data == {"task": ["通知先が必要です"], "non_field_errors": ["停止できません"]}

    def test_lists_and_nested_errors_are_kept(self):
        errors = {"name": ["必須です"], "items": {"0": {"key": ["不正です"]}}}
        assert self._response(errors).data == errors

    def test_list_errors_are_kept(self):
        assert self._response(["受け付けません"]).data == ["受け付けません"]
