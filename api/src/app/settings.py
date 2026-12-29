"""Yorikiの基本設定。

秘密情報と環境依存の値は、すべて環境変数（`YORIKI_` で始まる）から読む。
ローカル開発ではリポジトリルートの `.envrc`（direnv）、本番では実行環境から渡す（backend-conventions.md §6.1）。
"""

import ipaddress
import json
import os
import sys
from datetime import timedelta
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP
from django.utils.translation import gettext_lazy as _


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_list(name: str, default: str = "") -> list[str]:
    return [v.strip() for v in os.getenv(name, default).split(",") if v.strip()]


BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ["YORIKI_SECRET_KEY"]
DEBUG = _env_bool("YORIKI_DEBUG")
ALLOWED_HOSTS = _env_list("YORIKI_ALLOWED_HOSTS", "localhost,127.0.0.1")
# 画面とAPIは同じオリジンに置く。HTTPSの公開URL（例：https://yoriki.example.co.jp）を指定する
CSRF_TRUSTED_ORIGINS = _env_list("YORIKI_CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "app.apps.YorikiAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "rest_framework",
    "django_filters",
    "drf_spectacular",
    "django_extensions",
    "django_q",
    "auditlog",
    "axes",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",
    "allauth.socialaccount.providers.microsoft",
    "common",
    "user",
    "llm",
    "conversation",
    "run",
    "usage",
    "harness",
    "stream",
    "runtime",
    "artifact",
    "resources",
    "skill",
    "connector",
    "task",
    "delivery",
    "plugin",
    "audit",
    "devtools",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "auditlog.middleware.AuditlogMiddleware",
    # ログインを止めたときの応答を返す。最後に置く（django-axesの指定）
    "axes.middleware.AxesMiddleware",
]

ROOT_URLCONF = "app.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                # Django管理画面がインラインの <style> に付けるnonce（SECURE_CSP）
                "django.template.context_processors.csp",
            ],
        },
    },
]

ASGI_APPLICATION = "app.asgi.application"
WSGI_APPLICATION = "app.wsgi.application"

# Yoriki自身のDB。Uvicorn（ASGI）では同期のviewがスレッドごとに動くので、psycopg 3の接続プールを使う（§6.1）。
# qclusterはworkerをforkで作り、プールが開いた接続をforkした先のプロセスと共有してしまうので、プールを使わない
# （Q2がtaskの前後で古い接続を閉じ、taskごとに接続する）
USE_DATABASE_POOL = "qcluster" not in sys.argv
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.getenv("YORIKI_DATABASE_NAME"),
        "USER": os.getenv("YORIKI_DATABASE_USER"),
        "PASSWORD": os.getenv("YORIKI_DATABASE_PASSWORD"),
        "HOST": os.getenv("YORIKI_DATABASE_HOST"),
        "PORT": os.getenv("YORIKI_DATABASE_PORT", "5432"),
        "CONN_MAX_AGE": 0,  # プールを使うので、Djangoの側では接続を持ち続けない
        "OPTIONS": {
            "pool": {
                "min_size": int(os.getenv("YORIKI_DATABASE_POOL_MIN", "2")),
                "max_size": int(os.getenv("YORIKI_DATABASE_POOL_MAX", "10")),
                "timeout": 10,
            },
        }
        if USE_DATABASE_POOL
        else {},
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_USER_MODEL = "user.User"

# パスワードでのログインは、有効なSSOの設定があれば基盤管理者だけに許可する（§6.2）。
# django-axes のバックエンドを先頭に置き、試行回数の制限で止めたログインは後ろのバックエンドへ進ませない
AUTHENTICATION_BACKENDS = ["axes.backends.AxesStandaloneBackend", "utils.backends.PasswordBackend"]

# --- ログインの試行回数の制限（django-axes。記録はPostgreSQL） ---
# アカウントごとと送信元のIPアドレスごとに別々に数える。組だけで数えると、多数のIPアドレスから
# 同じアカウントのパスワードを推測できるため（design.md §10.0）
AXES_LOCKOUT_PARAMETERS = ["username", "ip_address"]
AXES_FAILURE_LIMIT = 10
# アカウントごとの制限は他人がそのアカウントを止められることにもなるので、止める時間は短くする。
# 解除は `axes_reset_username` 等の管理コマンドで行う
AXES_COOLOFF_TIME = timedelta(minutes=15)
# 止めている間の失敗で止める時間を延ばさない（延ばし続けて、ずっと止められないように）
AXES_RESET_COOL_OFF_ON_FAILURE_DURING_LOCKOUT = False
AXES_RESET_ON_SUCCESS = True
AXES_USERNAME_CALLABLE = "utils.backends.axes_username"
AXES_CLIENT_IP_CALLABLE = "utils.backends.client_ip"
AXES_LOCKOUT_CALLABLE = "utils.backends.lockout_response"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --- セッションとCSRF ---
# 画面とAPIは同じオリジンに置くので、CORSは使わない。CSRFのCookieは画面のJavaScriptが読んでヘッダーに付ける
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
# 開発時（http://localhost）だけSecureを外せるようにする。本番では必ずtrue
SESSION_COOKIE_SECURE = _env_bool("YORIKI_COOKIE_SECURE", default=True)
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
SESSION_COOKIE_AGE = int(os.getenv("YORIKI_SESSION_COOKIE_AGE", str(60 * 60 * 24 * 14)))
# nginx（やCloudflare Tunnel）の後ろでHTTPSを判定する（deployment.md §4）
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# Djangoが返す応答（API、Django管理画面、allauthの画面）のCSP（deployment.md §4.1）。画面（frontend）のCSPは別に付ける。
# 管理画面のスクリプトとスタイルは静的ファイル（/api/static/）で、インラインの <style> だけnonceで許可する。
# form-action の https: は、allauthの画面のフォームからSSOの認証基盤へ移るため。
# 自分でCSPを付けた応答（成果物のダウンロードの sandbox）は上書きしない
SECURE_CSP = {
    "default-src": [CSP.NONE],
    "script-src": [CSP.SELF],
    "style-src": [CSP.SELF, CSP.NONCE],
    "img-src": [CSP.SELF, "data:"],
    "font-src": [CSP.SELF],
    "connect-src": [CSP.SELF],
    "form-action": [CSP.SELF, "https:"],
    "frame-ancestors": [CSP.NONE],
    "base-uri": [CSP.NONE],
}

# --- 国際化 ---
# 翻訳元の言語は日本語（§10）
LANGUAGE_CODE = "ja"
LANGUAGES = [("ja", _("日本語"))]
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = os.getenv("YORIKI_TIME_ZONE", "Asia/Tokyo")
USE_I18N = True
USE_TZ = True

STATIC_URL = "/api/static/"
# 本番はイメージのビルド時に collectstatic し、nginxが /api/static/ を配る（deployment.md §2、§4.1）。
# 開発時（DEBUG）は collectstatic せず、app/urls.py で各アプリから直接配る
STATIC_ROOT = None if DEBUG else os.getenv("YORIKI_STATIC_ROOT", str(BASE_DIR / "static"))
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    # 本番はファイル名に内容のハッシュを付け、nginxで長くキャッシュさせる。
    # 開発時は collectstatic しない（manifest がない）ので、ハッシュを付けない
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage."
        + ("StaticFilesStorage" if DEBUG else "ManifestStaticFilesStorage")
    },
}

# --- DRF ---
REST_FRAMEWORK = {
    "DEFAULT_PAGINATION_CLASS": "utils.pagination.CursorPaginationWithPageSizeQuery",
    "PAGE_SIZE": 20,
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.OrderingFilter",
        "rest_framework.filters.SearchFilter",
    ),
    "DEFAULT_AUTHENTICATION_CLASSES": ("utils.authentication.SessionAuthentication",),
    "DEFAULT_PERMISSION_CLASSES": ("utils.permissions.DenyAll",),  # 指定漏れは誰も通さない
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "utils.handlers.exception_handler",
}

# Yorikiの版。本体のPluginの版にも使う（design.md §3.11.1）
YORIKI_VERSION = "0.1.0"

SPECTACULAR_SETTINGS = {
    "TITLE": "Yoriki API",
    "VERSION": YORIKI_VERSION,
    "COMPONENT_SPLIT_REQUEST": True,
    "SERVE_INCLUDE_SCHEMA": False,
    "SERVE_PERMISSIONS": ["utils.permissions.AppUser"],
    "SCHEMA_PATH_PREFIX": "/api/",
    # SSEのストリーム（Djangoの非同期view）を、text/event-streamの応答としてスキーマに加える（realtime.md §4）
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "stream.schema.add_stream_endpoints",
    ],
    # choicesのenumの名前を固定する（項目名から付けると、別のアプリの kind 等と衝突する）
    "ENUM_NAME_OVERRIDES": {
        "AuditLogActionEnum": "audit.serializers.ACTION_CHOICES",
        "ProviderKindEnum": "llm.models.ProviderKind",
        "BudgetKindEnum": "usage.models.BudgetKind",
        "BudgetAlertKindEnum": "usage.models.BudgetAlertKind",
        "UsageCategoryEnum": "usage.breakdown.CATEGORY_CHOICES",
        "RunStatusEnum": "run.models.RunStatus",
        "RunEndReasonEnum": "run.models.RunEndReason",
        "RunEventKindEnum": "run.models.RunEventKind",
        "RunKindEnum": "run.models.RunKind",
        "RunLaunchEnum": "run.models.RunLaunch",
        "RunTriggerEnum": "run.models.RunTrigger",
        "TriggerExtensionEnum": "task.serializers.TRIGGER_EXTENSION_CHOICES",
        "TriggerAuthEnum": "task.models.TriggerAuth",
        "SignatureEncodingEnum": "task.models.SignatureEncoding",
        "ClarificationKindEnum": "run.models.ClarificationKind",
        "ClarificationStatusEnum": "run.models.ClarificationStatus",
        "InstructionKindEnum": "conversation.models.InstructionKind",
        "InstructionStateEnum": "conversation.models.InstructionState",
        "MessageRoleEnum": "conversation.models.MessageRole",
        # Connectorの範囲（個人・部門・全社・システム）はSkillの範囲と同じ値と名前なので、SkillScopeEnumになる。
        # ConnectorScopeEnumは管理画面で作れる範囲（部門・全社・システム）
        "SkillScopeEnum": "skill.models.SkillScope",
        "ConnectorScopeEnum": "connector.serializers.SHARED_SCOPE_CHOICES",
        "OAuthServiceEnum": "connector.models.OAuthService",
        "OAuthTokenStatusEnum": "connector.models.OAuthTokenStatus",
        "SkillRequirementEnum": "skill.models.SkillRequirement",
        "SkillAssetRoleEnum": "skill.models.SkillAssetRole",
        "SkillChangeKindEnum": "skill.models.SkillChangeKind",
        "EvaluationStatusEnum": "skill.models.EvaluationStatus",
        "EvaluationResultStateEnum": "skill.models.EvaluationResultState",
        "EvaluationVerdictEnum": "skill.models.EvaluationVerdict",
        "AssetFormatEnum": "resources.formats.FORMATS",
        "AssetDiffChangeEnum": "resources.formats.DIFF_CHANGES",
        "CsvEncodingEnum": "resources.formats.CSV_ENCODINGS",
        "CsvDelimiterEnum": "resources.formats.CSV_DELIMITER_CHOICES",
        "CsvColumnTypeEnum": "resources.formats.COLUMN_TYPES",
        "ConnectorOperationEnum": "connector.models.Operation",
        "ToolStatusEnum": "run.models.ToolStatus",
        "TaskInputTypeEnum": "task.models.TaskInputType",
        "TaskRevisionFieldEnum": "task.serializers.REVISION_FIELD_CHOICES",
        "NotifyEventEnum": "delivery.models.NotifyEvent",
        "NotifyContentEnum": "delivery.models.NotifyContent",
        "DeliveryStatusEnum": "delivery.models.DeliveryStatus",
        "AttemptOutcomeEnum": "delivery.models.AttemptOutcome",
    },
}

# --- Django Q2 ---
# クラスタは1つで、エージェントの実行（Run）も配信・Outbox・清掃も受け持つ。増やすときはqclusterの数で調整する
# （backend-conventions.md §8.4、deployment.md §3.2）。Runは確認待ちまで長く動くので、timeoutは長くする
Q_CLUSTER_WORKERS = int(os.getenv("YORIKI_Q_WORKERS", "4"))
# taskの実行の上限（秒）。超えたらQ2がWorkerを止める（配信の送り直しも、この時間を過ぎた送信は止まったものとみなす）
Q_CLUSTER_TIMEOUT = 3600
Q_CLUSTER = {
    "name": "default",
    "orm": "default",
    "workers": Q_CLUSTER_WORKERS,
    "timeout": Q_CLUSTER_TIMEOUT,
    "retry": 3660,
    "max_attempts": 1,
}
# 1つのqclusterで同時に動かすAttempt（親とサブエージェント）の数。workerを1つは配信等の軽い処理のために残す
YORIKI_RUNS_PER_QCLUSTER = int(os.getenv("YORIKI_RUNS_PER_QCLUSTER", str(max(1, Q_CLUSTER_WORKERS - 1))))
# 1つのRunで同時に動かすサブエージェントの数（harness.md §4.4）
YORIKI_SUBAGENTS_PER_RUN = int(os.getenv("YORIKI_SUBAGENTS_PER_RUN", "4"))

# --- 社内SSO（django-allauth） ---
# パスワード・メールでのアカウント作成とログインは使わず、SSOだけにする（§6.2）
SOCIALACCOUNT_ONLY = True
ACCOUNT_EMAIL_VERIFICATION = "none"
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*"]
ACCOUNT_ADAPTER = "user.adapters.AccountAdapter"
SOCIALACCOUNT_ADAPTER = "user.adapters.SocialAccountAdapter"
SOCIALACCOUNT_AUTO_SIGNUP = True
SOCIALACCOUNT_STORE_TOKENS = False
# ログインの開始はPOSTだけにする（画面からCSRFトークン付きのフォームで送る）
SOCIALACCOUNT_LOGIN_ON_GET = False
LOGIN_URL = "/login"
LOGIN_REDIRECT_URL = "/"

# 認証基盤の設定（client ID・secret・テナント・ドメイン）は、基盤管理者が管理画面で登録する（user.models.SSOProvider）。
# allauthへは user.adapters.SocialAccountAdapter.list_apps() で渡すので、ここには認証基盤ごとの固定の設定だけを置く
SOCIALACCOUNT_PROVIDERS: dict[str, dict] = {
    "microsoft": {"SCOPE": ["User.Read"]},
    # Googleのhdは認証画面への指定（SSOProvider.app_settings()）だけなので、
    # 戻ったIDトークンのhdも user.adapters で確認する
    "google": {"SCOPE": ["openid", "profile", "email"]},
}

# --- Secretの暗号化（utils/crypto.py、utils.fields.EncryptedSecretField） ---
# LLMのAPI key、Connectorのパスワード等を暗号化してDBに保存する鍵（Fernet。カンマ区切り）。
# 先頭の鍵で暗号化し、すべての鍵で復号する。鍵を替えるときは新しい鍵を先頭に足し、
# `rotate_secret_encryption` で暗号化し直してから古い鍵を外す（deployment.md §5）
YORIKI_SECRET_ENCRYPTION_KEYS = _env_list("YORIKI_SECRET_ENCRYPTION_KEYS")

# --- Sandbox（design.md §7、sandbox/CONTRACT.md） ---
# Runtime Profileに登録できるイメージのレジストリ（カンマ区切り。既定はDocker Hub）。登録のときの確認で接続するのは、
# これと、その認証先・配信先だけにする（内部のネットワークへの要求に使わせない。design.md §7.3）
YORIKI_SANDBOX_REGISTRIES = _env_list("YORIKI_SANDBOX_REGISTRIES", "docker.io")
# HTTPSでなくHTTPで読むレジストリ（`localhost:5001` 等）。手元に立てたレジストリでRuntime Profileを試すときだけ使う
YORIKI_SANDBOX_INSECURE_REGISTRIES = _env_list("YORIKI_SANDBOX_INSECURE_REGISTRIES")
# Workerの作業領域（ジョブの出力、Sandboxに見せる添付）。qclusterのコンテナとホストで同じパスにする
# （deployment.md §3.1）
YORIKI_WORKSPACES_DIR = os.getenv("YORIKI_WORKSPACES_DIR", "/var/lib/yoriki/workspaces")
# Sandboxのコンテナの実行環境（Dockerに登録した名前）。既定はgVisor（design.md §7.2の5、deployment.md §7.1）。
# 空にするとDockerの既定（runc）で動かす
YORIKI_SANDBOX_RUNTIME = os.getenv("YORIKI_SANDBOX_RUNTIME", "runsc")
# install_python_packages がwheelを取得するindex（simpleのURL）。社内のミラーに変えられる（design.md §7.6）
YORIKI_PYTHON_PACKAGE_INDEX_URL = os.getenv("YORIKI_PYTHON_PACKAGE_INDEX_URL", "https://pypi.org/simple")
# 手元でビルドしたSandboxイメージ（`yoriki-sandbox-docs:dev`）に差し替える。開発時（DEBUG）だけ使い、本番では無視する
YORIKI_SANDBOX_IMAGE_OVERRIDE = os.getenv("YORIKI_SANDBOX_IMAGE_OVERRIDE", "") if DEBUG else ""
# 個人Connectorの連携先（Google・Microsoft）を偽のものにする（devtools/fake_oauth.py。E2E）。開発時（DEBUG）だけ使う
YORIKI_DEV_FAKE_OAUTH = _env_bool("YORIKI_DEV_FAKE_OAUTH") if DEBUG else False

# --- ファイルの保存先（artifact/storage.py、design.md §7.8） ---
# 添付・成果物・Workspaceのsnapshotを置く。`local`（サーバーのディスク）か `s3`。Workerを別のサーバーに置くときは
# S3にする（Localは別のサーバーから読めない。deployment.md §6）
YORIKI_STORAGE_BACKEND = os.getenv("YORIKI_STORAGE_BACKEND", "local")
# 保存先のID。保存したものの記録に残るので、物理的な保存先（rootやbucket）を変えるときは別のIDにする（design.md §7.10）
_storage_id = os.getenv("YORIKI_STORAGE_ID", f"{YORIKI_STORAGE_BACKEND}-main")
_storage_backends = {
    "local": {
        "BACKEND": "artifact.storage.LocalStorage",
        "OPTIONS": {
            "root": os.getenv("YORIKI_STORAGE_LOCAL_ROOT", "/var/lib/yoriki/objects"),
            # nginxの内部location（`/_protected/`）。設定すると、ダウンロードをnginxに返させる（deployment.md §4.1）
            "accel_redirect": os.getenv("YORIKI_STORAGE_ACCEL_REDIRECT", ""),
        },
    },
    "s3": {
        "BACKEND": "artifact.storage.S3Storage",
        # 資格情報はIAM roleか、boto3の標準の環境変数（AWS_ACCESS_KEY_ID等）で渡す
        "OPTIONS": {
            "bucket": os.getenv("YORIKI_STORAGE_S3_BUCKET", ""),
            "prefix": os.getenv("YORIKI_STORAGE_S3_PREFIX", ""),
            "region": os.getenv("YORIKI_STORAGE_S3_REGION", ""),
            "endpoint_url": os.getenv("YORIKI_STORAGE_S3_ENDPOINT_URL", ""),
        },
    },
}
if YORIKI_STORAGE_BACKEND not in _storage_backends:
    raise ImproperlyConfigured(f"YORIKI_STORAGE_BACKEND must be one of {list(_storage_backends)}")
_storage_configs: dict[str, dict] = {_storage_id: _storage_backends[YORIKI_STORAGE_BACKEND]}
# 以前の保存先（読むだけ）。既定を変えても、そこに保存したファイルとsnapshotは記録した保存先から読む
# （design.md §7.10）。JSONで保存先のIDごとに書く。
# 例：{"local-main": {"backend": "local", "root": "/var/lib/yoriki/objects"}}
for _previous_id, _previous in json.loads(os.getenv("YORIKI_STORAGE_PREVIOUS", "{}")).items():
    _kind = _previous.pop("backend", "")
    if _kind not in _storage_backends or _previous_id == _storage_id:
        raise ImproperlyConfigured(f"YORIKI_STORAGE_PREVIOUS: invalid backend {_previous_id!r}")
    _storage_configs[_previous_id] = {"BACKEND": _storage_backends[_kind]["BACKEND"], "OPTIONS": _previous}
YORIKI_STORAGE = {"DEFAULT": _storage_id, "BACKENDS": _storage_configs}
# 添付の大きさの上限（MB）。nginxの `client_max_body_size` と、前段（Cloudflareは100MB）の上限より小さくする
YORIKI_UPLOAD_MAX_MB = int(os.getenv("YORIKI_UPLOAD_MAX_MB", "50"))
# 1つのメッセージに付けられる添付の数
YORIKI_ATTACHMENTS_PER_MESSAGE = int(os.getenv("YORIKI_ATTACHMENTS_PER_MESSAGE", "20"))

# --- 結果の配信（design.md §4.4） ---
# 出口（Webhook・Zapier）の送り先に許す社内のネットワーク（CIDR。カンマ区切り）。既定では、名前を引いた先が
# プライベート・ループバック・リンクローカル等のアドレスなら送らない（SSRF対策）。社内のシステムへ送る導入先だけが
# 指定する
YORIKI_DELIVERY_ALLOWED_NETWORKS = _env_list("YORIKI_DELIVERY_ALLOWED_NETWORKS")
try:
    _delivery_networks = [ipaddress.ip_network(n, strict=False) for n in YORIKI_DELIVERY_ALLOWED_NETWORKS]
except ValueError as _exc:
    raise ImproperlyConfigured(f"YORIKI_DELIVERY_ALLOWED_NETWORKS: {_exc}") from _exc

# 外（Zapier等）から見たYorikiのURL（例：https://yoriki.example.co.jp）。出口へ渡すファイルの取得用のURL
# （`/api/files/<token>/`）を作るのに使う。未設定なら、ファイルを渡す配信は失敗にする（design.md §4.4）
YORIKI_PUBLIC_URL = os.getenv("YORIKI_PUBLIC_URL", "").strip().rstrip("/")
if YORIKI_PUBLIC_URL and not YORIKI_PUBLIC_URL.startswith(("https://", "http://" if DEBUG else "https://")):
    raise ImproperlyConfigured("YORIKI_PUBLIC_URL must start with https://")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    # 出口へ渡すファイルのURLのtokenを伏せる（django.request は404等のたびにパスを出す。utils/logs.py）
    "filters": {"mask_file_tokens": {"()": "utils.logs.MaskFileTokens"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "filters": ["mask_file_tokens"]}},
    "root": {"handlers": ["console"], "level": os.getenv("YORIKI_LOG_LEVEL", "INFO")},
    # httpxは要求のURLを丸ごとINFOで出す。出口の送り先のURL（ZapierのCatch Hook等）はそれだけで送れる資格情報なので、
    # YORIKI_LOG_LEVEL によらずWARNINGより下を出さない（design.md §4.4）
    "loggers": {
        "httpx": {"level": "WARNING"},
        "httpcore": {"level": "WARNING"},
        # Djangoが既定で付ける出力先（DEBUGのときのconsole等）を通っても伏せるよう、記録を作るloggerにも付ける
        "django.request": {"filters": ["mask_file_tokens"]},
    },
}
