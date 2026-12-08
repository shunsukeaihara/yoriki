"""確認用の偽の連携先（devtools/fake_oauth.py）：偽の同意の画面からの接続と、偽のDriveのファイル"""

import html
import io
import re
from urllib.parse import parse_qs, urlparse

import pytest
from django.test import RequestFactory
from rest_framework.test import APIClient

from connector import oauth
from connector.files.base import FilesError, FilesErrorKind, FilesHTTP
from connector.files.google import GoogleDrive
from connector.models import Connector, ConnectorScope, OAuthApp, OAuthService, UserOAuthToken
from devtools import fake_oauth
from user.factories import UserFactory

pytestmark = pytest.mark.django_db

PERSONAL = "/api/app/v1/personal_connectors/"


@pytest.fixture(autouse=True)
def installed(monkeypatch):
    # 起動時の差し替えを、このテストの間だけ行う
    monkeypatch.setattr(oauth.OAuthClient, "transport", None)
    monkeypatch.setattr(oauth.OAuthClient, "authorize_endpoints", {})
    monkeypatch.setattr(FilesHTTP, "transport", None)
    fake_oauth.install()


@pytest.fixture(name="member")
def fixture_member():
    return UserFactory.create(email="taro@example.co.jp")


@pytest.fixture(name="client")
def fixture_client(member) -> APIClient:
    client = APIClient()
    client.force_login(member)
    OAuthApp.objects.create(
        service=OAuthService.GOOGLE,
        client_id="fake",
        client_secret="fake-secret",
        hosted_domain="example.co.jp",
        allowed_email_domains=["example.co.jp"],
        created_by=UserFactory.create(),
    )
    return client


def consent_links(client: APIClient, member) -> dict[str, str]:
    """「接続」から偽の同意の画面を開き、「許可」「拒否」のリンクを返す"""
    response = client.post(f"{PERSONAL}google/connect/")
    assert response.status_code == 200
    url = urlparse(response.json()["authorization_url"])
    assert url.path == fake_oauth.AUTHORIZE_PATH
    request = RequestFactory().get(url.path, {k: v[0] for k, v in parse_qs(url.query).items()})
    request.user = member
    page = fake_oauth.authorize(request)
    assert page.status_code == 200
    body = page.content.decode()
    assert member.email in body
    return {label: html.unescape(href) for href, label in re.findall(r'<a href="([^"]+)">(.+?)</a>', body)}


def test_connects_through_the_fake_consent(client, member):
    allow = consent_links(client, member)["許可"]
    response = client.get(allow)
    assert response.status_code == 302
    assert response["Location"] == "/connectors?connected=google"
    token = UserOAuthToken.objects.get(user=member, service=OAuthService.GOOGLE)
    assert token.account_email == member.email
    assert token.is_usable()
    assert Connector.objects.filter(scope=ConnectorScope.PERSONAL, owner=member, name="Google Drive").exists()
    # 切断（失効の要求も偽のものへ送る）
    assert client.post(f"{PERSONAL}google/disconnect/").status_code == 204
    assert not UserOAuthToken.objects.filter(user=member).exists()


def test_deny_returns_the_reason(client, member):
    response = client.get(consent_links(client, member)["拒否"])
    assert response["Location"] == "/connectors?oauth_error=denied"
    assert not UserOAuthToken.objects.filter(user=member).exists()


def test_consent_page_only_returns_to_the_callback(member):
    request = RequestFactory().get(fake_oauth.AUTHORIZE_PATH, {"redirect_uri": "https://evil.example/", "state": "s"})
    request.user = member
    assert fake_oauth.authorize(request).status_code == 400


def test_forged_code_is_refused(client, member):
    allow = consent_links(client, member)["許可"]
    response = client.get(re.sub(r"code=[^&]+", "code=forged", allow))
    assert response["Location"] == "/connectors?oauth_error=exchange"


def connected_drive(client, member) -> GoogleDrive:
    client.get(consent_links(client, member)["許可"])
    token = UserOAuthToken.objects.get(user=member)
    return GoogleDrive(oauth.access_token(token))


def test_drive_serves_the_fixed_files(client, member):
    drive = connected_drive(client, member)
    found = drive.search("取引先").entries
    assert [e.id for e in found] == [fake_oauth.VENDORS_ID]
    # 本文の語でも見つかる
    assert [e.id for e in drive.search("北の森").entries] == [fake_oauth.VENDORS_ID]
    assert drive.search("ないファイル").entries == []
    top = drive.list().entries
    assert [(e.id, e.is_folder) for e in top] == [(fake_oauth.FOLDER_ID, True)]
    assert [e.id for e in drive.list(fake_oauth.FOLDER_ID).entries] == [fake_oauth.VENDORS_ID]
    out = io.BytesIO()
    downloaded = drive.download(fake_oauth.VENDORS_ID, out)
    assert out.getvalue() == fake_oauth.VENDORS_CSV
    assert downloaded.size == len(fake_oauth.VENDORS_CSV)
    assert downloaded.name == "取引先の一覧（seed_dev）.csv"
    with pytest.raises(FilesError) as exc:
        drive.download("missing", io.BytesIO())
    assert exc.value.kind == FilesErrorKind.NOT_FOUND


def test_drive_refuses_other_tokens():
    with pytest.raises(FilesError) as exc:
        GoogleDrive("real-looking-token").search("取引先")
    assert exc.value.kind == FilesErrorKind.AUTH
