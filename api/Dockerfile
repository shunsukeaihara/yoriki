# syntax=docker/dockerfile:1
# yoriki-api：api / qcluster / migrate で共用する（docs/deployment.md §2）。画面（frontend/ を nuxt generate した
# 静的なファイル）も入れ、static サービスがnginxの読む共有ボリュームへコピーする。
# frontend/ は名前付きのビルドコンテキスト `frontend` で渡す（Composeは additional_contexts。docker build なら
# `--build-context frontend=frontend`）。
# ベースイメージは mise.toml の版（Python 3.13、Node 26）に合わせ、digestで固定する
FROM node:26-slim@sha256:0d1e33586362bb9e608c4e751e7a9e7edb55c9ac11461ed5666af696cc461dd4 AS frontend-builder
# Node 25以降はcorepackが同梱されないので、pnpmは mise.toml と同じ版をnpmで入れる
RUN npm install -g pnpm@12.13.0
WORKDIR /build
COPY --from=frontend package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN --mount=type=cache,target=/root/.local/share/pnpm/store pnpm fetch
COPY --from=frontend . .
RUN --mount=type=cache,target=/root/.local/share/pnpm/store pnpm install --frozen-lockfile --offline \
    && pnpm build

FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90 AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH

FROM base AS builder
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
# uvの版は mise.toml に合わせる
RUN pip install --no-cache-dir uv==0.13.1
WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project

FROM base
# SQL ServerのConnector（pyodbc）が使うMicrosoft ODBC Driver 18。Microsoftのライセンスのためリポジトリには含めず、
# ビルド時にMicrosoftのリポジトリから取得する。ACCEPT_EULA=Y により、ビルドする人がライセンスに同意する
# （https://aka.ms/odbc18eula。design.md §4.9.2）。このイメージは配布しない（deployment.md §2）
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && . /etc/os-release \
    && python -c "import urllib.request as r; r.urlretrieve('https://packages.microsoft.com/config/debian/${VERSION_ID}/packages-microsoft-prod.deb', '/tmp/ms.deb')" \
    && dpkg -i /tmp/ms.deb && rm /tmp/ms.deb \
    && apt-get update \
    && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 unixodbc libgssapi-krb5-2
RUN useradd --system --uid 10001 --user-group --home-dir /app --no-create-home yoriki
COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
COPY src/ ./
# 静的ファイルはビルド時に集める。秘密情報は入れない（ダミーの値で設定を読み込むだけ）
RUN YORIKI_SECRET_KEY=collectstatic-only python manage.py collectstatic --noinput -v0
# 画面の静的なファイル（nginxが / で返す。deployment.md §4.1）
COPY --from=frontend-builder /build/.output/public /app/frontend
USER yoriki
EXPOSE 8000
CMD ["uvicorn", "app.asgi:application", "--host", "0.0.0.0", "--port", "8000"]
