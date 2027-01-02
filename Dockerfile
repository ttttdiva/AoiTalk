# syntax=docker/dockerfile:1.7
# ============================================================================
# AoiTalk Dockerfile for Linux/WSL2/Enterprise
# マルチステージビルドによる最適化されたDockerイメージ
# pyproject.toml ベースで core 依存のみインストール（任意の extras は不要）
# ============================================================================

# =============================================================================
# Build bases are mirrored by the Enterprise offline producer.
# =============================================================================
FROM scratch AS npm-cache
FROM scratch AS offline-inputs
FROM node@sha256:de170b39439eb0e5a3444ad7d60b015614a381e10fecae2e30ec9e735122f38d AS enterprise-node-base

# Stage 1: Python and system build requirements
FROM python@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2 AS enterprise-python-base

FROM enterprise-python-base AS builder

ARG AOITALK_OFFLINE_BUILD=0

COPY --chmod=0755 docker/ensure-https-apt-sources.sh /usr/local/sbin/ensure-https-apt-sources
COPY --chmod=0755 docker/install-enterprise-system-deps.sh /usr/local/sbin/install-enterprise-system-deps

# ビルド用システム依存関係
RUN /usr/local/sbin/ensure-https-apt-sources
RUN --mount=type=bind,from=offline-inputs,target=/tmp/enterprise-offline,ro \
    if [ "$AOITALK_OFFLINE_BUILD" = "1" ]; then \
        test -d /tmp/enterprise-offline/apt/archives && \
        test -d /tmp/enterprise-offline/apt/lists && \
        cp -a /tmp/enterprise-offline/apt/lists/. /var/lib/apt/lists/ && \
        cp -a /tmp/enterprise-offline/apt/archives/. /var/cache/apt/archives/ && \
        /usr/local/sbin/install-enterprise-system-deps /tmp/enterprise-offline builder; \
    else \
        apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
            build-essential cmake libssl-dev libffi-dev libpq-dev \
            portaudio19-dev libsndfile1-dev git; \
    fi && rm -rf /var/lib/apt/lists/*

WORKDIR /build

# pyproject.toml ベースで依存関係とアプリケーションの wheel をビルド
# Docker環境では core 依存のみ（任意の extras は含めない）
COPY pyproject.toml README.enterprise.md ./
RUN cp README.enterprise.md README.md
COPY src/ src/
RUN --mount=type=bind,from=offline-inputs,target=/tmp/enterprise-offline,ro \
    if [ "$AOITALK_OFFLINE_BUILD" = "1" ]; then \
        test -d /tmp/enterprise-offline/python-wheels && \
        test -f /tmp/enterprise-offline/python/build-requirements.lock && \
        pip install --no-cache-dir --no-index --require-hashes \
            --find-links=/tmp/enterprise-offline/python-wheels \
            -r /tmp/enterprise-offline/python/build-requirements.lock && \
        pip wheel --no-cache-dir --no-index --no-build-isolation \
            --find-links=/tmp/enterprise-offline/python-wheels --wheel-dir /wheels \
            --no-deps . && \
        pip wheel --no-cache-dir --no-index --no-build-isolation --require-hashes \
            --find-links=/tmp/enterprise-offline/python-wheels --wheel-dir /wheels \
            -r /tmp/enterprise-offline/python/runtime-requirements.lock; \
    else \
        pip wheel --no-cache-dir --wheel-dir /wheels .; \
    fi

# =============================================================================
# Stage 2: Linux/amd64 Rust and Solid from the authenticated source locks.
# The build credential is checked in its own step, never passed to compilers.
# =============================================================================
FROM builder AS frontend-builder
ARG AOITALK_OFFLINE_BUILD=0
ARG NPM_INSTALL_MODE=online
COPY --from=enterprise-node-base /usr/local/bin/node /usr/local/bin/node
COPY Cargo.toml Cargo.lock rust-toolchain.toml main.py ./
COPY crates/ ./crates/
COPY apps/server/ ./apps/server/
# A Cargo workspace member: Cargo loads it to build aoitalk-py (not built here).
COPY apps/supervisor/ ./apps/supervisor/
COPY apps/web/ ./apps/web/
COPY apps/browser/ ./apps/browser/
COPY resources/chat-background/ ./resources/chat-background/
# apps/web imports these from outside its own folder; vite fails without them.
COPY shared/ ./shared/
COPY contracts/romaji.json ./contracts/
COPY frontend/src/lib/api-types.gen.ts ./frontend/src/lib/
COPY deploy/enterprise/native_inputs.py deploy/enterprise/native_image.py ./deploy/enterprise/
RUN --mount=type=secret,id=nextauth_secret,required=true test -s /run/secrets/nextauth_secret
RUN --mount=type=bind,from=npm-cache,target=/tmp/npm-cache-input,ro \
    --mount=type=bind,from=offline-inputs,target=/tmp/enterprise-offline,ro \
    set -eu; \
    case "$AOITALK_OFFLINE_BUILD:$NPM_INSTALL_MODE" in \
        0:online) set -- ;; \
        0:offline) set -- --npm-cache /tmp/npm-cache-input ;; \
        1:offline) set -- --offline /tmp/enterprise-offline ;; \
        *) echo 'Unsupported native dependency mode' >&2; exit 1 ;; \
    esac; \
    python -B deploy/enterprise/native_inputs.py prepare --root /native-inputs --source /build "$@"
RUN --network=none python -B deploy/enterprise/native_inputs.py build \
    --root /native-inputs --source /build --release /opt/aoitalk-native

# =============================================================================
# Stage 3: Runtime - 実行環境
# =============================================================================
FROM enterprise-python-base AS runtime

ARG AOITALK_OFFLINE_BUILD=0

COPY --chmod=0755 docker/ensure-https-apt-sources.sh /usr/local/sbin/ensure-https-apt-sources
COPY --chmod=0755 docker/install-enterprise-system-deps.sh /usr/local/sbin/install-enterprise-system-deps

# Node.js は専用ブラウザ等の実行器に限定する
RUN /usr/local/sbin/ensure-https-apt-sources
RUN --mount=type=bind,from=offline-inputs,target=/tmp/enterprise-offline,ro \
    if [ "$AOITALK_OFFLINE_BUILD" = "1" ]; then \
        test -d /tmp/enterprise-offline/apt/archives && \
        test -d /tmp/enterprise-offline/apt/lists && \
        cp -a /tmp/enterprise-offline/apt/lists/. /var/lib/apt/lists/ && \
        cp -a /tmp/enterprise-offline/apt/archives/. /var/cache/apt/archives/ && \
        /usr/local/sbin/install-enterprise-system-deps /tmp/enterprise-offline runtime; \
    else \
        apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
            libportaudio2 libportaudiocpp0 ffmpeg sox libsox-fmt-all \
            libsndfile1 libpq5 postgresql-client fonts-noto-cjk \
            fonts-noto-cjk-extra locales tzdata curl ca-certificates gosu; \
    fi && rm -rf /var/lib/apt/lists/*

# Node.js 22 インストール（専用ブラウザ用）
ARG NODESOURCE_SETUP_URL=https://deb.nodesource.com/setup_22.x
ARG NODESOURCE_SETUP_SHA256=575583bbac2fccc0b5edd0dbc03e222d9f9dc8d724da996d22754d6411104fd1
RUN --mount=type=bind,from=offline-inputs,target=/tmp/enterprise-offline,ro \
    if [ "$AOITALK_OFFLINE_BUILD" = "1" ]; then \
        test -f /tmp/enterprise-offline/nodesource/setup_22.x && \
        cp /tmp/enterprise-offline/nodesource/setup_22.x /tmp/nodesource_setup.sh && \
        echo "$NODESOURCE_SETUP_SHA256  /tmp/nodesource_setup.sh" | sha256sum -c - && \
        test -f /tmp/enterprise-offline/nodesource/sources.list && \
        install -m 0644 /tmp/enterprise-offline/nodesource/sources.list /etc/apt/sources.list.d/nodesource.list && \
        test -f /tmp/enterprise-offline/nodesource/nodesource.gpg && \
        install -m 0644 /tmp/enterprise-offline/nodesource/nodesource.gpg /usr/share/keyrings/nodesource.gpg && \
        /usr/local/sbin/ensure-https-apt-sources && \
        cp -a /tmp/enterprise-offline/apt/lists/. /var/lib/apt/lists/ && \
        cp -a /tmp/enterprise-offline/apt/archives/. /var/cache/apt/archives/ && \
        /usr/local/sbin/install-enterprise-system-deps /tmp/enterprise-offline nodejs; \
    else \
        /usr/local/sbin/ensure-https-apt-sources && \
        curl --proto '=https' --tlsv1.2 --fail --silent --show-error --location "$NODESOURCE_SETUP_URL" -o /tmp/nodesource_setup.sh && \
        echo "$NODESOURCE_SETUP_SHA256  /tmp/nodesource_setup.sh" | sha256sum -c - && \
        bash /tmp/nodesource_setup.sh && \
        rm -f /tmp/nodesource_setup.sh && \
        /usr/local/sbin/ensure-https-apt-sources && \
        DEBIAN_FRONTEND=noninteractive apt-get install -y nodejs; \
    fi && \
    node -e 'const [major, minor, patch] = process.versions.node.split(".").map(Number); if (major !== 22 || minor < 23 || (minor === 23 && patch < 4)) { console.error("Node.js " + process.versions.node + " is below patched v22.23.4"); process.exit(1); }' && \
    rm -f /tmp/nodesource_setup.sh && rm -rf /var/lib/apt/lists/*

# 日本語ロケール設定
RUN sed -i '/ja_JP.UTF-8/s/^# //g' /etc/locale.gen && \
    locale-gen ja_JP.UTF-8
ENV LANG=ja_JP.UTF-8 \
    LANGUAGE=ja_JP:ja \
    LC_ALL=ja_JP.UTF-8

# 非rootユーザー作成
RUN useradd -m -s /bin/bash -u 1000 aoitalk && \
    mkdir -p /app && \
    chown aoitalk:aoitalk /app

WORKDIR /app

# Wheelからパッケージインストール（依存関係も含める）
# The final pip check makes a missing runtime-lock dependency fail closed in
# both restricted and normal builds.
COPY --from=builder /wheels /wheels
RUN --mount=type=bind,from=offline-inputs,target=/tmp/enterprise-offline,ro \
    if [ "$AOITALK_OFFLINE_BUILD" = "1" ]; then \
        test -f /tmp/enterprise-offline/python/runtime-requirements.lock && \
        pip install --no-cache-dir --no-index --require-hashes \
            --find-links=/wheels -r /tmp/enterprise-offline/python/runtime-requirements.lock && \
        pip install --no-cache-dir --no-index --no-deps --find-links=/wheels aoitalk; \
    else \
        pip install --no-cache-dir --no-index --find-links=/wheels aoitalk; \
    fi && \
    pip check && \
    rm -rf /wheels

# The container user cannot modify the application, native host or client assets.
COPY --chown=root:root . .
COPY --from=frontend-builder --chown=root:root /opt/aoitalk-native/ /opt/aoitalk-native/
COPY --from=frontend-builder --chown=root:root /build/apps/browser/node_modules/ /app/apps/browser/node_modules/
COPY --chmod=0555 docker/entrypoint.enterprise.sh /usr/local/bin/aoitalk-entrypoint
COPY --chmod=0555 deploy/enterprise/native_image.py /usr/local/lib/verify-native-image.py
RUN chmod -R a-w /opt/aoitalk-native && chown root:root /app

# 必要なディレクトリ作成
RUN mkdir -p /app/logs /app/cache /app/workspaces /app/temp /app/data /app/.runtime && \
    chown -R aoitalk:aoitalk /app/logs /app/cache /app/workspaces /app/temp /app/data /app/.runtime

# 環境変数設定
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    AIVTUBER_ENV=enterprise \
    AOITALK_PROFILE=enterprise \
    AOITALK_DOCKER=1 \
    AOITALK_REQUIRE_DATABASE=true \
    AOITALK_REQUIRE_AUTH_SECRET=true \
    AOITALK_SKIP_CADDY=true \
    AOITALK_HEADLESS=true \
    AOITALK_WEB_HOST=0.0.0.0 \
    AOITALK_NEXT_HOST=0.0.0.0 \
    AOITALK_FRONTEND_HOST=0.0.0.0 \
    AOITALK_WEB_AUTO_OPEN=false \
    AOITALK_WEB_PORT=3000 \
    AOITALK_NATIVE_LIBRARY=/opt/aoitalk-native/libaoitalk_native.so \
    AOITALK_NATIVE_STATIC_DIR=/opt/aoitalk-native/client \
    AOITALK_NATIVE_WEB_ADDR=0.0.0.0:3002 \
    AOITALK_PUBLIC_BASE_PATH=/

# Secret files are mounted with Docker-managed permissions.  The entrypoint
# reads them before dropping to the non-root application user.
USER root

# ポート公開（3000: Axum API, 3002: Solid Web）
EXPOSE 3000 3002

# ヘルスチェック
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD curl -f http://localhost:3000/health && curl -f http://localhost:3002/login || exit 1

# エントリーポイント
ENTRYPOINT ["/usr/local/bin/aoitalk-entrypoint"]
