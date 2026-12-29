"""確認用の偽の連携先（devtools/fake_oauth.py）：偽の同意の画面からの接続と、偽のDrive・OneDrive・SharePointのファイル"""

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
from connector.files.microsoft import MicrosoftFiles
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
    for service, account in (
        (OAuthService.GOOGLE, {"hosted_domain": "example.co.jp"}),
        (OAuthService.MICROSOFT, {"tenant_id": "fake-tenant"}),
    ):
        OAuthApp.objects.create(
            service=service,
            client_id="fake",
            client_secret="fake-secret",
            allowed_email_domains=["example.co.jp"],
            created_by=UserFactory.create(),
            **account,
        )
    return client


def consent_links(client: APIClient, member, service: str = OAuthService.GOOGLE) -> dict[str, str]:
    """「接続」から偽の同意の画面を開き、「許可」「拒否」のリンクを返す"""
    response = client.post(f"{PERSONAL}{service}/connect/")
    assert response.status_code == 200
    url = urlparse(response.json()["authorization_url"])
    assert url.path == fake_oauth.AUTHORIZE_PATHS[service]
    request = RequestFactory().get(url.path, {k: v[0] for k, v in parse_qs(url.query).items()})
    request.user = member
    page = fake_oauth.authorize(request, service)
    assert page.status_code == 200
    body = page.content.decode()
    assert member.email in body
    return {label: html.unescape(href) for href, label in re.findall(r'<a href="([^"]+)">(.+?)</a>', body)}


@pytest.mark.parametrize(
    ("service", "name"), [(OAuthService.GOOGLE, "Google Drive"), (OAuthService.MICROSOFT, "OneDrive・SharePoint")]
)
def test_connects_through_the_fake_consent(client, member, service, name):
    allow = consent_links(client, member, service)["許可"]
    response = client.get(allow)
    assert response.status_code == 302
    assert response["Location"] == f"/connectors?connected={service}"
    token = UserOAuthToken.objects.get(user=member, service=service)
    assert token.account_email == member.email
    assert token.is_usable()
    assert Connector.objects.filter(scope=ConnectorScope.PERSONAL, owner=member, name=name).exists()
    # 切断（失効の要求も偽のものへ送る）
    assert client.post(f"{PERSONAL}{service}/disconnect/").status_code == 204
    assert not UserOAuthToken.objects.filter(user=member).exists()


def test_deny_returns_the_reason(client, member):
    response = client.get(consent_links(client, member)["拒否"])
    assert response["Location"] == "/connectors?oauth_error=denied"
    assert not UserOAuthToken.objects.filter(user=member).exists()


def test_consent_page_only_returns_to_the_callback(member):
    request = RequestFactory().get("/", {"redirect_uri": "https://evil.example/", "state": "s"})
    request.user = member
    assert fake_oauth.authorize(request, OAuthService.GOOGLE).status_code == 400


def test_forged_code_is_refused(client, member):
    allow = consent_links(client, member)["許可"]
    response = client.get(re.sub(r"code=[^&]+", "code=forged", allow))
    assert response["Location"] == "/connectors?oauth_error=exchange"


def test_code_of_another_service_is_refused(client, member):
    """Googleの同意で得たcodeは、Microsoftのtokenに替えられない"""
    google = parse_qs(urlparse(consent_links(client, member)["許可"]).query)["code"][0]
    allow = consent_links(client, member, OAuthService.MICROSOFT)["許可"]
    response = client.get(re.sub(r"code=[^&]+", f"code={google}", allow))
    assert response["Location"] == "/connectors?oauth_error=exchange"


def test_microsoft_refresh_replaces_the_refresh_token(client, member):
    client.get(consent_links(client, member, OAuthService.MICROSOFT)["許可"])
    token = UserOAuthToken.objects.get(user=member)
    before = token.refresh_token.reveal()
    UserOAuthToken.objects.update(expires=None)
    token.refresh_from_db()
    assert oauth.access_token(token)
    token.refresh_from_db()
    assert token.is_usable()
    assert token.refresh_token.reveal() != before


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


def connected_microsoft(client, member) -> MicrosoftFiles:
    client.get(consent_links(client, member, OAuthService.MICROSOFT)["許可"])
    return MicrosoftFiles(oauth.access_token(UserOAuthToken.objects.get(user=member)))


def test_microsoft_serves_the_fixed_files(client, member):
    files = connected_microsoft(client, member)
    branches = f"{fake_oauth.LIBRARY_ID}/{fake_oauth.BRANCHES_ID}"
    found = files.search("取引先").entries
    # 台本の [files] は、種類がCSVのものを取得する
    assert [(e.id, e.kind) for e in found] == [(branches, "text/csv")]
    assert [e.id for e in files.search("東町 横浜").entries] == [branches]
    assert files.search("ないファイル").entries == []
    # 起点は、フォローしているサイトと、OneDriveの直下
    site, folder = files.list().entries
    assert (site.kind, folder.name) == ("SharePoint site", "確認用のフォルダ（seed_dev）")
    [memo] = files.list(folder.id).entries
    assert memo.name == "メモ（seed_dev）.txt"
    [library] = files.list(site.id).entries
    assert [e.id for e in files.list(library.id).entries] == [branches]
    # 中身は、tokenを付けずにリダイレクト先から取る
    out = io.BytesIO()
    downloaded = files.download(branches, out)
    assert out.getvalue() == fake_oauth.BRANCHES_CSV
    assert (downloaded.name, downloaded.size) == ("取引先の支店（seed_dev）.csv", len(fake_oauth.BRANCHES_CSV))
    with pytest.raises(FilesError) as exc:
        files.download(f"{fake_oauth.LIBRARY_ID}/missing", io.BytesIO())
    assert exc.value.kind == FilesErrorKind.NOT_FOUND


def test_microsoft_refuses_google_tokens(client, member):
    client.get(consent_links(client, member)["許可"])
    token = oauth.access_token(UserOAuthToken.objects.get(user=member))
    with pytest.raises(FilesError) as exc:
        MicrosoftFiles(token).search("取引先")
    assert exc.value.kind == FilesErrorKind.AUTH
