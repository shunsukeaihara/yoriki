"""Webhookの入口の署名（design.md §4.2）。`Authorization` ヘッダーを付けられない送り元のために、鍵の代わりに本文の
HMAC-SHA256で認証する。形は2つ。

- 本文の署名（`hmac`）：本文の署名を、入口の版で決めたヘッダーに入れる（GitHub・Shopify等）。書き方（hex・base64）と
  前に付く文字（例 `sha256=`）も入口の版で決める。時刻は確かめない（再送は重複のキーで防ぐ）
- Standard Webhooks（`standard_webhooks`）：`<webhook-id>.<webhook-timestamp>.<本文>` の署名を `webhook-signature`
  に `v1,<base64>` で入れる（空白で区切って複数あれば、どれかが合えばよい）。時刻が前後5分を超えたら断る。秘密は
  `whsec_` とbase64の形
"""

import base64
import binascii
import hashlib
import hmac
import secrets
import time
from collections.abc import Mapping

from django.utils.translation import gettext as _

from .models import SignatureEncoding, TriggerAuth, TriggerBinding, TriggerBindingRevision

# Standard Webhooksの時刻の許容（秒）
TIMESTAMP_TOLERANCE = 5 * 60
STANDARD_SECRET_PREFIX = "whsec_"
# 貼り付ける秘密の長さ（本文の署名。送り元が決めた文字をそのまま鍵にする）
MIN_SECRET_LENGTH = 16
MAX_SECRET_LENGTH = 500
# 照らすヘッダーの値の長さの上限（長すぎるものは比べずに断る）
MAX_HEADER_LENGTH = 2000
MAX_TIMESTAMP_DIGITS = 20


def new_secret(auth: str) -> str:
    """署名の秘密を作る"""
    if auth == TriggerAuth.STANDARD_WEBHOOKS:
        return STANDARD_SECRET_PREFIX + base64.b64encode(secrets.token_bytes(32)).decode()
    return secrets.token_urlsafe(32)


def check_secret(auth: str, secret: str) -> str | None:
    """貼り付けた秘密の誤り（なければ None）"""
    if len(secret) > MAX_SECRET_LENGTH:
        return _("秘密が長すぎます（%(limit)s文字まで）") % {"limit": MAX_SECRET_LENGTH}
    if auth == TriggerAuth.STANDARD_WEBHOOKS:
        if _standard_key(secret) is None:
            return _("Standard Webhooksの秘密は、whsec_ で始まるbase64の形で入力してください")
        return None
    if len(secret) < MIN_SECRET_LENGTH:
        return _("秘密は%(limit)s文字以上にしてください") % {"limit": MIN_SECRET_LENGTH}
    return None


def _standard_key(secret: str) -> bytes | None:
    text = secret.removeprefix(STANDARD_SECRET_PREFIX)
    try:
        key = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None
    return key or None


def verify(
    binding: TriggerBinding,
    revision: TriggerBindingRevision,
    headers: Mapping[str, str],
    body: bytes,
    now: float | None = None,
) -> bool:
    """要求の署名が入口の秘密と合うか。`headers` は名前の大文字・小文字を区別しないもの（Djangoの request.headers）"""
    secret = binding.signing_secret.reveal()
    if not secret:
        return False
    if binding.auth == TriggerAuth.STANDARD_WEBHOOKS:
        return _verify_standard(secret, headers, body, time.time() if now is None else now)
    if binding.auth == TriggerAuth.HMAC:
        return _verify_hmac(secret, revision, headers, body)
    return False


def _verify_hmac(secret: str, revision: TriggerBindingRevision, headers: Mapping[str, str], body: bytes) -> bool:
    if not revision.signature_header:
        return False
    value = (headers.get(revision.signature_header) or "").strip()
    if not value or len(value) > MAX_HEADER_LENGTH:
        return False
    if revision.signature_prefix:
        # 前に付く文字は大文字・小文字を区別しない（`sha256=` と `SHA256=` を同じに読む）
        if not value.lower().startswith(revision.signature_prefix.lower()):
            return False
        value = value[len(revision.signature_prefix) :]
    try:
        if revision.signature_encoding == SignatureEncoding.BASE64:
            received = base64.b64decode(value, validate=True)
        else:
            received = bytes.fromhex(value)
    except (binascii.Error, ValueError):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    return hmac.compare_digest(expected, received)


def _verify_standard(secret: str, headers: Mapping[str, str], body: bytes, now: float) -> bool:
    key = _standard_key(secret)
    message_id = headers.get("webhook-id") or ""
    timestamp = headers.get("webhook-timestamp") or ""
    signatures = headers.get("webhook-signature") or ""
    if key is None or not message_id or not (timestamp.isascii() and timestamp.isdigit()) or not signatures:
        return False
    # 時刻は秒の整数（長すぎる数字は整数にしない）
    if max(len(message_id), len(signatures)) > MAX_HEADER_LENGTH or len(timestamp) > MAX_TIMESTAMP_DIGITS:
        return False
    if abs(now - int(timestamp)) > TIMESTAMP_TOLERANCE:
        return False
    signed = f"{message_id}.{timestamp}.".encode() + body
    expected = hmac.new(key, signed, hashlib.sha256).digest()
    for item in signatures.split():
        version, _sep, value = item.partition(",")
        if version != "v1":
            continue
        try:
            received = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            continue
        if hmac.compare_digest(expected, received):
            return True
    return False
