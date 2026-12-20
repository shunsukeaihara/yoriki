"""Webhookの入口の後回しにしていたもの（design.md §4.2・§9.3、authorization.md §5.5）：署名での認証、重複のキーの期限、
入口ごとの1時間あたりの受付回数の上限、入口の名前の重複、警告のある入口の絞り込み"""

import base64
import hashlib
import hmac
import json
import time
from datetime import timedelta

import pytest
from django.utils import timezone

from run.models import Run
from task.dispatch import receive_webhook
from task.models import DEDUP_KEY_TTL, TriggerAuth, TriggerBinding, TriggerReceipt
from task.signature import check_secret, new_secret
from task.tests.test_webhook import (  # noqa: F401  fixtureも使う
    BINDING_LIST,
    _bindings,
    _create_binding,
    _hook,
    _payload,
    _send,
    fixture_manager,
    fixture_task,
    fixture_webhook,
)
from task.webhook import PayloadError
from user.factories import UserFactory, grant

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("default_runtime")]

SECRET = "github-secret-0123456789"


def _hmac_hex(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _standard_headers(secret: str, body: bytes, *, message_id="msg_1", timestamp: int | None = None) -> dict:
    timestamp = int(time.time()) if timestamp is None else timestamp
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signature = base64.b64encode(hmac.new(key, f"{message_id}.{timestamp}.".encode() + body, hashlib.sha256).digest())
    return {
        "HTTP_WEBHOOK_ID": message_id,
        "HTTP_WEBHOOK_TIMESTAMP": str(timestamp),
        "HTTP_WEBHOOK_SIGNATURE": f"v1,{signature.decode()}",
    }


def _post(api_client, task, body: bytes, **headers):
    return api_client.post(_hook(task), body, content_type="application/json", **headers)


def _signed(api_client, task, body: bytes, secret: str = SECRET):
    return _post(api_client, task, body, HTTP_X_HUB_SIGNATURE_256=f"sha256={_hmac_hex(secret, body)}")


def _github(api_client, manager, task, **data):
    settings = {
        "name": "GitHub",
        "auth": TriggerAuth.HMAC,
        "secret": SECRET,
        "signature_header": "X-Hub-Signature-256",
        "signature_prefix": "sha256=",
        "event_id_path": "$.event.id",
        "inputs": [{"name": "vendor", "path": "$.data.vendor_name"}],
        **data,
    }
    res = _create_binding(api_client, manager, task, **settings)
    assert res.status_code == 201, res.json()
    api_client.logout()
    return TriggerBinding.objects.get(uid=res.json()["id"]), res.json()


# --- 署名 ---


def test_body_signature_authenticates_without_a_key(api_client, manager, task, webhook):
    binding, created = _github(api_client, manager, task)
    # 秘密を貼ったときは、応答で返さない。保存した秘密はAPIに出さない
    assert created["key"] is None
    assert created["auth"] == TriggerAuth.HMAC
    assert "secret" not in created and "signing_secret" not in created
    assert binding.key_hash is None
    assert binding.signing_secret.reveal() == SECRET

    body = json.dumps(_payload()).encode()
    signed = {"HTTP_X_HUB_SIGNATURE_256": f"sha256={_hmac_hex(SECRET, body)}"}
    res = _post(api_client, task, body, **signed)
    assert res.status_code == 202, res.json()
    run = Run.objects.get(uid=res.json()["run_id"])
    assert run.trigger_receipt.binding == binding
    # 同じ要求の再送は前のRunを返す（重複のキーはイベントID）
    assert _post(api_client, task, body, **signed).status_code == 200

    # 署名が違う・ない・前に付く文字が違う・本文が違う要求は401
    other = json.dumps(_payload("evt-2")).encode()
    assert _post(api_client, task, other, **signed).status_code == 401
    assert _post(api_client, task, other).status_code == 401
    assert _post(api_client, task, other, HTTP_X_HUB_SIGNATURE_256=_hmac_hex(SECRET, other)).status_code == 401
    wrong = {"HTTP_X_HUB_SIGNATURE_256": f"sha256={_hmac_hex('another-secret-0123', other)}"}
    assert _post(api_client, task, other, **wrong).status_code == 401
    # 前に付く文字は大文字・小文字を区別しない
    upper = {"HTTP_X_HUB_SIGNATURE_256": f"SHA256={_hmac_hex(SECRET, other)}"}
    assert _post(api_client, task, other, **upper).status_code == 202
    # 同じタスクの鍵の入口は、今までどおり鍵で受け付ける
    _key_binding, key = webhook
    assert _send(api_client, task, key, _payload("evt-3")).status_code == 202


def test_body_signature_in_base64_and_settings_need_a_header(api_client, manager, task):
    res = _create_binding(api_client, manager, task, name="署名", auth=TriggerAuth.HMAC, secret=SECRET)
    assert res.status_code == 400
    assert "signature_header" in res.json()
    res = _create_binding(
        api_client, manager, task, name="署名", auth=TriggerAuth.HMAC, secret=SECRET, signature_header="X-Bad Header"
    )
    assert res.status_code == 400
    # 短い秘密は貼れない
    res = _create_binding(
        api_client, manager, task, name="署名", auth=TriggerAuth.HMAC, secret="short", signature_header="X-Sig"
    )
    assert res.status_code == 400
    assert "secret" in res.json()

    binding, _created = _github(api_client, manager, task, signature_encoding="base64", name="Shopify")
    body = json.dumps(_payload()).encode()
    digest = base64.b64encode(hmac.new(SECRET.encode(), body, hashlib.sha256).digest()).decode()
    assert _post(api_client, task, body, HTTP_X_HUB_SIGNATURE_256=f"sha256={digest}").status_code == 202
    # 書き方を変えると、次の要求から使う（版を作る）
    api_client.force_login(manager)
    url = f"{_bindings(task)}{binding.uid}/"
    res = api_client.patch(url, {"version": 1, "signature_encoding": "hex", "signature_prefix": ""}, format="json")
    assert res.status_code == 200, res.json()
    assert (res.json()["version"], res.json()["signature_header"]) == (2, "X-Hub-Signature-256")
    # 認証の方法は変えられない
    assert api_client.patch(url, {"version": 2, "auth": TriggerAuth.KEY}, format="json").json()["auth"] == "hmac"
    api_client.logout()
    other = json.dumps(_payload("evt-2")).encode()
    assert _post(api_client, task, other, HTTP_X_HUB_SIGNATURE_256=_hmac_hex(SECRET, other)).status_code == 202


def test_standard_webhooks_checks_the_time_and_dedups_by_webhook_id(api_client, manager, task):
    res = _create_binding(api_client, manager, task, name="Svix", auth=TriggerAuth.STANDARD_WEBHOOKS)
    assert res.status_code == 201, res.json()
    secret = res.json()["key"]  # Yorikiが作った秘密は一度だけ返す
    assert secret.startswith("whsec_")
    api_client.logout()

    body = json.dumps({"type": "invoice.created", "inputs": {"vendor": "ACME"}}).encode()
    first = _post(api_client, task, body, **_standard_headers(secret, body))
    assert first.status_code == 202, first.json()
    # 同じ webhook-id の再送は前のRunを返す
    resent = _post(api_client, task, body, **_standard_headers(secret, body))
    assert (resent.status_code, resent.json()["run_id"]) == (200, first.json()["run_id"])
    assert TriggerReceipt.objects.get().dedup_key == "idempotency:msg_1"
    # 時刻が5分を超えてずれていると断る
    old = _standard_headers(secret, body, message_id="msg_2", timestamp=int(time.time()) - 6 * 60)
    assert _post(api_client, task, body, **old).status_code == 401
    # 署名が複数あれば、どれかが合えばよい
    headers = _standard_headers(secret, body, message_id="msg_3")
    headers["HTTP_WEBHOOK_SIGNATURE"] = f"v1,AAAA {headers['HTTP_WEBHOOK_SIGNATURE']}"
    assert _post(api_client, task, body, **headers).status_code == 202
    # 鍵の入口ではないので、状態を確かめる口は使えない
    assert api_client.get(f"{_hook(task)}runs/{first.json()['run_id']}/").status_code == 401


def test_rotating_a_secret_stops_the_old_one(api_client, manager, task):
    binding, _created = _github(api_client, manager, task)
    body = json.dumps(_payload()).encode()
    api_client.force_login(manager)
    url = f"{_bindings(task)}{binding.uid}/rotate_key/"
    # 貼る秘密は確かめる
    assert api_client.post(url, {"secret": "short"}, format="json").status_code == 400
    res = api_client.post(url, {}, format="json")
    assert res.status_code == 200
    generated = res.json()["key"]
    assert generated and generated != SECRET
    api_client.logout()
    assert _signed(api_client, task, body).status_code == 401
    assert _signed(api_client, task, body, generated).status_code == 202
    # 送り元が作った秘密も貼れる（応答では返さない）
    api_client.force_login(manager)
    pasted = "pasted-secret-0123456789"
    res = api_client.post(url, {"secret": pasted}, format="json")
    assert (res.status_code, res.json()["key"]) == (200, None)
    binding.refresh_from_db()
    assert binding.signing_secret.reveal() == pasted
    assert binding.key_created_by == manager


def test_a_secret_rotated_after_authentication_cannot_start_a_run(api_client, manager, task):
    binding, _created = _github(api_client, manager, task)
    authenticated = TriggerBinding.objects.get(pk=binding.pk)
    binding.rotate_key(actor=manager)
    with pytest.raises(PayloadError) as exc:
        receive_webhook(
            authenticated, body=json.dumps(_payload()).encode(), content_type="application/json", idempotency_key=None
        )
    assert exc.value.status == 401
    assert not Run.objects.exists()


def test_a_signed_body_over_the_limit_is_refused(api_client, manager, task):
    _github(api_client, manager, task, max_payload_bytes=2048)
    body = json.dumps({"data": "x" * 4096}).encode()
    res = _signed(api_client, task, body)
    assert (res.status_code, res.json()["code"]) == (413, "payload_too_large")


def test_secret_helpers():
    assert check_secret(TriggerAuth.STANDARD_WEBHOOKS, new_secret(TriggerAuth.STANDARD_WEBHOOKS)) is None
    assert check_secret(TriggerAuth.STANDARD_WEBHOOKS, "whsec_not base64!") is not None
    assert check_secret(TriggerAuth.HMAC, new_secret(TriggerAuth.HMAC)) is None
    assert check_secret(TriggerAuth.HMAC, "x" * 501) is not None


# --- 重複のキーの期限 ---


def test_a_dedup_key_expires_after_30_days(api_client, task, webhook):
    _binding, key = webhook
    first = _send(api_client, task, key, _payload("evt-1"))
    assert first.status_code == 202
    # 期限の中は、同じイベントIDで違う内容を断る
    assert _send(api_client, task, key, _payload("evt-1", vendor="別の取引先")).status_code == 409
    # 30日を過ぎたら、同じイベントIDでも新しい要求として受け付ける（同じ内容でも）
    TriggerReceipt.objects.update(created=timezone.now() - DEDUP_KEY_TTL - timedelta(minutes=1))
    again = _send(api_client, task, key, _payload("evt-1"))
    assert again.status_code == 202
    assert again.json()["run_id"] != first.json()["run_id"]
    old, new = TriggerReceipt.objects.order_by("pk")
    # 前の受付の記録とキーは残し、判定には使わない
    assert (old.dedup_key, old.dedup_expired) == (new.dedup_key, True) == ("event:evt-1", True)
    assert new.dedup_expired is False
    # 新しい受付で判定する
    assert _send(api_client, task, key, _payload("evt-1")).status_code == 200


# --- 入口ごとの受付回数の上限 ---


def test_hourly_receipts_limit_per_trigger(api_client, manager, task, webhook):
    binding, key = webhook
    api_client.force_login(manager)
    url = f"{_bindings(task)}{binding.uid}/"
    assert api_client.patch(url, {"version": 1, "hourly_receipts_limit": 0}, format="json").status_code == 400
    res = api_client.patch(url, {"version": 1, "hourly_receipts_limit": 1}, format="json")
    assert res.status_code == 200
    # 版の外に持つ（版は増えない）
    assert (res.json()["version"], res.json()["hourly_receipts_limit"]) == (1, 1)
    api_client.logout()

    assert _send(api_client, task, key, _payload("evt-1")).status_code == 202
    over = _send(api_client, task, key, _payload("evt-2"))
    assert (over.status_code, over.json()["code"]) == (429, "trigger_rate_limit")
    # 再送には前のRunを返す（数えない）
    assert _send(api_client, task, key, _payload("evt-1")).status_code == 200
    assert TriggerReceipt.objects.count() == 1
    # 試すときも断ると示す
    api_client.force_login(manager)
    preview = api_client.post(f"{url}preview/", {"sample": json.dumps(_payload("evt-3"))}, format="json").json()
    assert preview["outcome"] == "refused"
    assert preview["run_problems"] == ["この入口の1時間あたりの受付回数の上限に達しています"]
    # 1時間を過ぎたら受け付ける。空にすると無制限
    TriggerReceipt.objects.update(created=timezone.now() - timedelta(hours=1, minutes=1))
    api_client.logout()
    assert _send(api_client, task, key, _payload("evt-2")).status_code == 202
    TriggerBinding.objects.filter(pk=binding.pk).update(hourly_receipts_limit=None)
    assert _send(api_client, task, key, _payload("evt-3")).status_code == 202


# --- 入口の名前・警告の絞り込み ---


def test_trigger_names_do_not_repeat_within_a_task(api_client, manager, task, webhook):
    binding, _key = webhook
    res = _create_binding(api_client, manager, task)  # 同じ「経費SaaS」
    assert res.status_code == 400
    assert "name" in res.json()
    other = _create_binding(api_client, manager, task, name="別の送り元")
    assert other.status_code == 201
    url = f"{_bindings(task)}{other.json()['id']}/"
    assert api_client.patch(url, {"version": 1, "name": binding.name}, format="json").status_code == 400
    # 消した入口の名前は使える
    assert api_client.delete(f"{_bindings(task)}{binding.uid}/").status_code == 204
    assert api_client.patch(url, {"version": 1, "name": binding.name}, format="json").status_code == 200


def test_the_list_filters_triggers_that_need_attention(api_client, manager, task, webhook):
    binding, _key = webhook
    signed, _created = _github(api_client, manager, task)
    TriggerBinding.objects.filter(pk=signed.pk).update(key_created_by=UserFactory.create())
    api_client.force_login(grant(UserFactory.create(), "task.view_triggerbinding"))
    rows = api_client.get(BINDING_LIST, {"key_needs_rotation": "true"}).json()["results"]
    assert [(row["id"], row["auth"]) for row in rows] == [(signed.uid, "hmac")]
    rows = api_client.get(BINDING_LIST, {"key_needs_rotation": "false"}).json()["results"]
    assert [row["id"] for row in rows] == [binding.uid]
    assert len(api_client.get(BINDING_LIST).json()["results"]) == 2


def test_signature_edge_cases(api_client, manager, task):
    # Authorization は署名のヘッダーにできない（その要求は鍵で認証する）
    res = _create_binding(
        api_client, manager, task, name="署名", auth=TriggerAuth.HMAC, secret=SECRET, signature_header="authorization"
    )
    assert (res.status_code, list(res.json())) == (400, ["signature_header"])
    # 貼った秘密は前後の空白も含めてそのまま使う
    spaced = f" {SECRET} "
    binding, _created = _github(api_client, manager, task, secret=spaced)
    assert binding.signing_secret.reveal() == spaced
    body = json.dumps(_payload()).encode()
    assert _signed(api_client, task, body).status_code == 401
    assert _signed(api_client, task, body, spaced).status_code == 202


def test_a_long_timestamp_is_refused_without_an_error(api_client, manager, task):
    res = _create_binding(api_client, manager, task, name="Svix", auth=TriggerAuth.STANDARD_WEBHOOKS)
    secret = res.json()["key"]
    api_client.logout()
    body = b"{}"
    headers = _standard_headers(secret, body)
    headers["HTTP_WEBHOOK_TIMESTAMP"] = "9" * 5000
    assert _post(api_client, task, body, **headers).status_code == 401


def test_a_signature_checked_with_an_old_revision_cannot_start_a_run(api_client, manager, task):
    binding, _created = _github(api_client, manager, task)
    authenticated = TriggerBinding.objects.select_related("current_revision").get(pk=binding.pk)
    # 照らした後に署名の形を変えた（新しい版）
    api_client.force_login(manager)
    res = api_client.patch(f"{_bindings(task)}{binding.uid}/", {"version": 1, "signature_prefix": ""}, format="json")
    assert res.json()["version"] == 2
    with pytest.raises(PayloadError) as exc:
        receive_webhook(
            authenticated, body=json.dumps(_payload()).encode(), content_type="application/json", idempotency_key=None
        )
    assert exc.value.status == 401
    assert not Run.objects.exists()
