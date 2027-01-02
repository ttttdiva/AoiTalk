# AoiTalk セットアップガイド

この文書は現在の setup/run scripts を基準にした環境構築手順です。依存バージョンや初期化処理をこの文書だけから手作業で再現せず、まず各 platform の正規スクリプトを使ってください。

## 正本

| 項目 | 正本 |
| --- | --- |
| Python version / dependencies | `pyproject.toml` |
| ネイティブビルド | `rust-toolchain.toml`、`Cargo.lock`、`scripts/build_native_runtime.py` |
| Web とブラウザの依存 | `apps/web/package.json`、`apps/browser/package.json` と各 `pnpm-lock.yaml` |
| 共通の事前検査と世代選択 | `scripts/setup_native.py` |
| Windows setup | `setup.bat`, `scripts/setup_env_db.ps1` |
| Linux/WSL setup | `setup.sh` |
| Windows start | `run.bat` |
| Linux/WSL start | `run.sh` |
| DB schema | `alembic/versions/` |
| DB initialization | `scripts/init_db_schema.py` |
| runtime defaults | `src/config_defaults.py` |
| environment template | `.env.sample` |

## 共通の実行環境

Rust の Axum と Tokio が API と SolidJS の画面を配信し、同じプロセスの Python サービスと PyO3 で接続します。旧 Web の `frontend/.env` に記録された Gateway の登録情報、開発ツールで使う `frontend/node_modules` と生成型はそのまま維持します。通常起動時に Next.js や npm を起動したり、ルートの `.env` を Web ディレクトリへコピーしたりしません。

セットアップの前に下記を同じ実行ユーザーから利用できる状態にしてください。

- Python 3.12 以上と venv、Git、各 OS の Rust リンカーとビルドツール
- `rust-toolchain.toml` で固定した Rust と Cargo
- Node.js 22.12 以上と `apps/web/package.json` の `packageManager` に指定された pnpm 12
- アプリ用の PostgreSQL。設定値や運用方法は配置先に合わせます。

リポジトリ直下の `venv` は未作成の場合に用意します。壊れた環境、別の Python で作られた古い環境、リンク経由の保存先は自動削除しません。`--check` ではツールの版、必要な入力ファイル、既存 venv を確認します。依存の導入、DB 設定、モデルの取得、サービスの起動、世代選択は行いません。

## Windows

### セットアップ

PowerShell でリポジトリルートから実行します。

```powershell
.\setup.bat --check
.\setup.bat
```

1. Python、Rust、Node.js、pnpm とビルド入力を確認します。
2. `scripts/setup_env_db.ps1` で `.env` と PostgreSQL を準備します。新規の PostgreSQL 導入やサービス操作に管理者権限が必要な場合は、管理者のコンソールから実行してください。外部管理の DB でロールやサービスを変更しない場合は、接続設定を確認してから `$env:AOITALK_SKIP_DB_SETUP = "true"` を指定します。この指定でも後続のスキーマ移行は実施します。
3. 正規 venv に Python の依存、NVIDIA 環境では指定された CUDA 版 PyTorch を導入します。GPU とドライバーは導入前後で確認します。
4. `.[audio,windows,test,irodori,yomi-linter]` と Irodori 用 DACVAE、EmbeddingGemma 2 の専用 worker 環境を用意します。モデル本体は取得しません。
5. [共通のビルドと世代切替](#共通のビルドと世代切替) を実行します。

NVIDIA Windows の PyTorch 正常系は CUDA 12.8 (`cu128`) です。CUDA 対応 PyTorch を導入しても、Whisper の既定 device は CPU、`fp16` は false のままです。EmbeddingGemma 2 は専用venvの常駐workerを使用し、`device: auto` はCUDA/BF16またはCPU/FP32を選びます。別モデルへのfallbackはありません。専用workerは公式cu128またはCPU wheelを導入します。Rerankerのdevice設定は独立しています。llama.cpp/llama-server の GPU offload は PyTorch と独立しています。詳細は 検索基盤と移行手順 を参照してください。

Irodori の依存理由と個別 smoke は [irodori_tts.md](irodori_tts.md) を参照してください。

### 起動

```powershell
.\run.bat
```

このリポジトリに紐付いた Windows Supervisor があれば所定の管理経路を使います。通常起動は既に用意した venv と検証済みの実行世代を使います。停止や再起動の判断は既存の監督プロセスが行います。

| 入口 | 既定ポート | 設定 |
| --- | --- | --- |
| API | 3000 | `AOITALK_WEB_PORT` |
| Web | 3002 | `AOITALK_NEXT_PORT` |
| Caddy | 6002 | `AOITALK_CADDY_PORT` |

Web ポートの既存設定名は連携先との互換性のため維持します。公開時は Gateway と同じ設定を使用してください。

## Linux / WSL

`setup.sh` は Debian / Ubuntu 系 Linux と WSL を主対象とします。

### セットアップ

共通要件に加え、PostgreSQL のクライアントとサーバーを準備してください。既存の `venv`、`PYTHON` で指定したコマンド、`python3.12`、`python3`、uv が管理する導入済みの Python 3.12 の順に利用可能な環境を確認します。セットアップは OS のパッケージや起動サービスの設定を変更しません。

```bash
chmod +x setup.sh run.sh
./setup.sh --check
./setup.sh
```

`.env` がなければ `.env.sample` から作成し、認証・内部 API 用の秘密値と初回管理者のパスワードを生成します。起動済みのローカル PostgreSQL を管理できる環境では、従来どおりロールとデータベースも準備します。

### 音声依存

Linux setup の既定は `.[test]` で、重量級 audio stack を入れません。必要な場合だけ:

```bash
AOITALK_INSTALL_AUDIO_DEPS=true ./setup.sh
```

このとき `.[audio,test,irodori,yomi-linter]` と Irodori runtime dependencies を導入します。

### 外部 DB

外部 PostgreSQL を既に管理している場合は `.env` の接続先を設定します。setup に role/database 作成をさせない構成では:

```bash
AOITALK_SKIP_DB_SETUP=true ./setup.sh
```

`AOITALK_SKIP_DB_SETUP` は DB が不要になる指定ではありません。アプリが使う PostgreSQL は別途到達可能である必要があります。

### pgvector

現行 schema は PostgreSQL の pgvector 拡張を必須にしません。ベクトル検索は Qdrant を使う経路が正規です。古い手順にある `CREATE EXTENSION vector` をセットアップ必須条件として追加しないでください。

### 起動

```bash
./run.sh
```

既定は loopback bind / Caddy disabled / browser auto-open disabled です。外部公開時は TLS proxy を明示します。

```bash
./run.sh --public --with-caddy
```

`--public` を Caddy なしで直接公開する構成は `run.sh` が拒否します。

## macOS

一部の依存は macOS に対応しています。Linux 用の DB 管理手順は利用できないため、ホスト側で Python 仮想環境、Python の依存、PostgreSQL、`.env` と共通のビルドツールを用意してください。実行世代は対象マシンでビルドし、起動とプラットフォーム固有の機能は個別に検証してください。

## `.env` と初回ログイン

`.env.sample` を設定キーの一覧の正本とします。README やこの文書に provider key 一覧を複製しません。

セットアップが生成・確認する重要な secret には `NEXTAUTH_SECRET`, `AOITALK_WEB_AUTH_SECRET`, `AOITALK_JWT_SECRET`, `INTERNAL_API_KEY`, `AOITALK_CADDY_GATE_KEY` などがあります。

初回管理者 password はローカル `.env` の `AOITALK_BOOTSTRAP_ADMIN_PASSWORD` を確認します。固定 password を Git 管理文書へ書かないでください。

## DB migration

通常セットアップでは `scripts/init_db_schema.py` を使います。schema の正本は Alembic です。

個別 migration を確認する場合:

```powershell
venv\Scripts\python.exe -m alembic current
venv\Scripts\python.exe -m alembic heads
```

新しい schema を設計するときは Drizzle だけを変更して終わらせず、Alembic と `frontend/src/db/schema.ts` の必要な同期を行います。詳細は [schema_drift_check.md](schema_drift_check.md)。

## 共通のビルドと世代切替

Windows と Linux のセットアップは、導入済みのリポジトリ専用 Python で `scripts/setup_native.py prepare` を呼び出します。

1. ルートの `.env` と起動環境から、公開表示に必要な値とプロファイルを選びます。プロセス側の指定が優先です。Windows Supervisor 登録済みの環境では `scripts/start_aoitalk_native.ps1 -PublicSettings` 経由で Gateway の公開値を照合します。
2. `apps/web` と `apps/browser` にそれぞれ lock 固定で依存を導入します。後者では postinstall を無効化し、Playwright の該当バージョンに対応する Chromium を明示的に用意します。[専用ブラウザの実行契約](managed-browser.md) のライブラリ API と実行ファイルを検査します。
3. 同じ Python の ABI に対応するネイティブ拡張と SolidJS のクライアントを一つの候補にまとめます。入力指紋、ABI、表示設定と配信ファイルが一致する候補だけを採用できます。
4. 選択をロックして候補を検証した後に `scripts/init_db_schema.py` を実行します。Alembic の head と初期データの準備が成功したら再検証し、次回起動用の `cache/native-runtime/current.json` を切り替えます。失敗時は新世代を選択しません。すでに実行済みの DB 変更はポインター切替の対象外です。

通常起動は `main.py` の世代検証を通します。起動に失敗しても自動で依存を更新したり、未検証の候補へフォールバックしたりしません。既存サーバーの更新・復旧では [実行世代のビルドと復旧](native-runtime.md) に従い、稼働中 Job とスキーマ互換を確認してください。

## Qdrant

Qdrant は RAG / semantic search で使用します。アプリの全機能に対する PostgreSQL 代替ではありません。Qdrant が必要な機能を使う場合だけ、設定された host/port または deployment の service を準備してください。

## トラブルシューティング

### Python gate で止まる

Python の版と対象 checkout を確認し、古い venv に依存する稼働中のプロセスを保護してください。既存 venv を残したままセットアップを繰り返しても、Python 本体の版は置き換わりません。

### Web が起動しない

`--check` でツールを確認し、対象環境の venv から `python -B scripts/build_native_runtime.py verify` を実行します。公開設定または ABI が違う場合は、起動時と同じプロファイルと Python を使って候補を作り直してください。Windows Supervisor の場合は [実行世代の手順](native-runtime.md) で指定した Gateway の公開設定を使います。

### PostgreSQL に接続できない

`.env` の `POSTGRES_*` / `DATABASE_URL` と実 service を確認します。DB schema を手書き SQL で部分作成して migration を迂回しないでください。

### llama.cpp / GGUF

[llama_cpp_muse_glimmer_setup.md](llama_cpp_muse_glimmer_setup.md) を参照してください。managed profile では executable build、model path、served alias が readiness 条件です。

### ログ

ログ配置は [logging.md](logging.md) が正本です。
