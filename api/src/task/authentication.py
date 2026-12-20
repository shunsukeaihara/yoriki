"""Webhookの入口の認証（design.md §4.2、authorization.md §5.5）。URLを知っているだけの呼出しは受け付けない"""

from django.contrib.auth.models import AnonymousUser
from django.utils.translation import gettext as _
from drf_spectacular.extensions import OpenApiAuthenticationExtension
from rest_framework import exceptions
from rest_framework.exceptions import NotFound
from rest_framework.permissions import BasePermission
from rest_framework.request import Request

from utils.authentication import HookKeyAuthentication

from .models import MAX_PAYLOAD_BYTES, SCHEDULE_TRIGGER, SIGNATURE_AUTHS, TriggerBinding
from .signature import verify

# 署名で認証したときに読んだ本文を置く場所（受け口のビューが読み直さずに使う）
SIGNED_BODY_ATTR = "_yoriki_signed_body"


class PayloadTooLarge(exceptions.APIException):
    status_code = 413
    default_code = "payload_too_large"


class WebhookKeyAuthentication(HookKeyAuthentication):
    """入口の鍵で認証する。消した入口の鍵と、作り直す前の鍵は使えない（停止中の入口は、受付で断る）"""

    def resolve(self, key_hash: str) -> TriggerBinding | None:
        return (
            TriggerBinding.objects.alive().filter(key_hash=key_hash).select_related("task", "current_revision").first()
        )


class WebhookAuthentication(WebhookKeyAuthentication):
    """受け口の認証。`Authorization` ヘッダーがあれば鍵、なければそのタスクの署名の入口を順に照らす（design.md §4.2）。

    署名は本文の全体で確かめるので、本文をそのタスクの署名の入口の上限のうち最も大きいものまで読み、読んだ本文を
    要求に置く（`SIGNED_BODY_ATTR`）。上限を超える本文は413、どの入口の署名とも合わなければ401にする"""

    def authenticate(self, request: Request):
        if request.headers.get("Authorization"):
            return super().authenticate(request)
        task_uid = (request.parser_context or {}).get("kwargs", {}).get("task")
        if not task_uid:
            return None
        candidates = [
            (binding, binding.current_revision)
            for binding in TriggerBinding.objects.alive()
            .filter(task__uid=task_uid, auth__in=SIGNATURE_AUTHS, current_revision__isnull=False)
            .exclude(extension=SCHEDULE_TRIGGER)
            .select_related("task", "current_revision")
            .order_by("pk")
            if binding.current_revision is not None
        ]
        if not candidates:
            return None
        limit = min(MAX_PAYLOAD_BYTES, max(revision.max_payload_bytes for _binding, revision in candidates))
        body = read_body(request, limit)
        if body is None:
            # ほかの受け口の誤りと同じ形（code・detail）で返す
            raise PayloadTooLarge(
                {
                    "code": "payload_too_large",
                    "detail": _("payloadが大きすぎます（上限 %(limit)s バイト）") % {"limit": limit},
                }
            )
        for binding, revision in candidates:
            if verify(binding, revision, request.headers, body):
                setattr(request._request, SIGNED_BODY_ATTR, body)
                return AnonymousUser(), binding
        raise exceptions.AuthenticationFailed()

    def authenticate_header(self, request: Request) -> str:
        return 'Bearer realm="hooks", Signature realm="hooks"'


class WebhookAuthenticationScheme(OpenApiAuthenticationExtension):
    """OpenAPIのスキーマで、受け口の認証（鍵か署名）を示す"""

    target_class = "task.authentication.WebhookAuthentication"
    name = "hookKeyOrSignature"
    priority = 1  # 鍵の認証の土台（HookKeyScheme。子のクラスにも当たる）より先に使う

    def get_security_definition(self, auto_schema):
        return {
            "type": "http",
            "scheme": "bearer",
            "description": "入口の鍵。署名の入口では Authorization を付けず、署名のヘッダーを付ける（design.md §4.2）",
        }


def read_body(request: Request, limit: int) -> bytes | None:
    """本文を上限まで読む。上限を超えたら None。署名で認証したときは、そのときに読んだ本文を返す。

    request.body は DATA_UPLOAD_MAX_MEMORY_SIZE を超えると断るので、入口の上限まで自分で読む"""
    django_request = request._request
    if (body := getattr(django_request, SIGNED_BODY_ATTR, None)) is not None:
        return None if len(body) > limit else body
    try:
        length = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        length = 0
    if length > limit:
        return None
    body = django_request.read(limit + 1)
    return None if len(body) > limit else body


class WebhookTaskPermission(BasePermission):
    """認証した入口のタスクだけ（入口が起動するタスクは1つ）。別のタスクのURLは、あるかどうかも見せずに404にする"""

    def has_permission(self, request, view) -> bool:
        binding = request.auth
        if not isinstance(binding, TriggerBinding):
            return False
        if binding.task.uid != view.kwargs.get("task"):
            raise NotFound()
        return True
