# AoiTalk

<!-- edition:personal begin evidence -->
[日本語](README.md) | [English](README.en.md) | [简体中文](README.zh-CN.md)
<!-- edition:personal end evidence -->

**音声合成キャラクターと会話しながら、タスク・予定・ナレッジ・ファイルまでまとめて管理できる AI アシスタント。**

AoiTalk は、設定した音声合成キャラクターを AI アシスタントの「顔と声」として使い、テキストや音声での会話から日常・仕事の情報管理までを一つにつなげる AI ワークスペースです。

単に AI の返答を読み上げるだけではありません。会話履歴やプロジェクトの文脈を持ちながら、**タスク管理、予定管理、Docs / Files、ナレッジ検索、Agent、外部ツール実行**を同じ環境で扱えます。

## AoiTalk でできること

### リモートPCのブラウザとWindowsを操作する

操作するWindows PCで `AoiTalk-PC-Bridge.exe` を起動し、AoiTalkの設定「PC接続」で選択します。サーバーとは別PCのログイン済みEdgeやWindowsアプリを操作できる構成です。exe・初回設定・検証範囲は PC Bridgeガイド を参照してください。

<!-- edition:personal begin voice -->
### 音声合成キャラクターと会話する

キャラクターごとに音声を設定し、AI の返答をそのキャラクターの声で読み上げられます。音声入力にも対応しているため、テキストチャットだけでなく「キャラクターと話す」使い方ができます。

特に、AoiTalk は **VOICEROID2** と **Irodori-TTS** の両方に対応しています。

- **VOICEROID2** — VOICEROID2 のキャラクターを AoiTalk の音声として利用可能
- **Irodori-TTS** — AoiTalk に統合されたローカル TTS。既定の v4.1 Small に加え、v4.1 Anime / v3 VoiceDesign などをキャラクターごとに選択可能
- **Gemini TTS** — Gemini 3.8 Flash TTS / Flash-Lite TTS をキャラクターごとのボイス・読み上げスタイルで利用可能（[Gemini TTS ガイド](engineering/gemini_tts.md)）
- **その他の TTS** — VOICEVOX、AivisSpeech、A.I.VOICE、CeVIO、Nijivoice、Azure TTS、gTTS、MioTTS など
- **音声認識** — Whisper、TinyASR、Parakeet、Google Speech、Gemini 系 ASR など

Irodori-TTS の詳細は [Irodori-TTS ガイド](engineering/irodori_tts.md) を参照してください。

<!-- edition:personal end voice -->
### キャラクターにタスクや予定を管理してもらう

会話と同じワークスペースで、やることや予定を継続的に管理できます。

- タスクの作成・更新・完了管理
- 予定・繰り返し・通知
- 作業時間の記録
- レポートや進捗確認
- 会話やプロジェクト文脈と組み合わせた管理

### ナレッジを蓄積・検索する

チャットだけで情報を使い捨てず、Docs、Files、プロジェクト情報などを蓄積し、必要なときに AI から参照できます。

- Docs / project information
- Files の管理・参照
- Office ファイル・PDF の読み取り
- ClipIngest による情報取り込み
- PC 同期フォルダからの Docs アルバム取り込みと WebP 軽量化（[設定と原本の復旧](engineering/docs_album_import.md)）
- Qdrant を使ったナレッジ検索
- 会話履歴の検索

### Agent と外部ツールを使う

AoiTalk は一つのチャット画面だけで完結する構成ではなく、Agent や外部サービスと組み合わせて作業を進められます。

- Execution Team / specialist 実行
- Heartbeat / scheduled execution
- MCP
- Web 検索
- Google Calendar
<!-- edition:personal begin voice -->
- Discord Bot
<!-- edition:personal end voice -->
<!-- edition:personal begin media -->
- Spotify
<!-- edition:personal end media -->
- その他の外部ツール連携

利用できる provider / model / tool は設定と実装によって変わります。実際の設定画面、catalog、`src/config_defaults.py` などを正本として確認してください。

### Web と Native Mobile の両方から使う

- **Web** は `apps/web/` の SolidJS 2 と Vite を使います。PC と遠隔端末は同じ画面を利用します。
- **Android** は `apps/mobile/` の Kotlin と Jetpack Compose を使います。端末内の保存、オフライン操作、再接続時の同期を備えます。

Mobile の現行仕様は [Mobile Product Contract / Conformance](engineering/mobile_product_contract.md) を参照してください。

## 対応 LLM

クラウド API だけでなく、ローカル推論環境も含めて複数の LLM 経路を利用できます。

- OpenAI
- Gemini
- OpenRouter
- Ollama
- SGLang
- OpenAI 互換ローカルサーバー
- その他、設定されている provider / model

## 現在の構成

- **ネットワークと画面配信** は `apps/server` の Rust、Axum、Tokio が担当します。HTTP、WebSocket、静的配信をまとめ、API と Web の両方を一つのプロセスで提供します。
- **アプリケーション** は `main.py` から起動します。`crates/core` の計算処理と `crates/py` の PyO3 拡張、`src/api/operations` の操作登録、`src/services` の業務機能を組み合わせます。
- **データ** は PostgreSQL に保存します。スキーマは `alembic/versions/`、セマンティック検索には Qdrant を使います。
- **ブラウザ操作** は [専用 Chromium と Jev](engineering/managed-browser.md)、音声とボットは `src/audio/`、`src/tts/`、`src/bot/` が担当します。

文書一覧と「現行仕様 / 設計記録」の区別は [engineering/README.md](engineering/README.md) を参照してください。

<!-- edition:personal begin integrations -->
## 41 の責任範囲

このリポジトリ（41_AoiTalk）は音声対話、タスク・予定管理、Docs/Files/ナレッジ検索、Agent、PC Bridge、
Web/Native Mobile クライアント本体を内部所有します。次の機能は41に存在せず、独立アプリが正本です。
AoiTalk の Apps 画面からは各アプリへの外部リンクだけを提供します。

| 機能 | 正本アプリ |
| --- | --- |
| Hugging Face ブラウザ/同期 | `60_huggingface-sync` |
| Hydrus ブラウザ | `57_Hydrus_App` |
| Story/Novel Studio・TRPG | `86_Novel-Graph-Studio` |
| 公開Gateway/Caddy/Cloudflare/検索ゲート | [`85_CaddyGateway`](https://github.com/ttttdiva/85_CaddyGateway) |

ローカルLLMのHugging Face Hub取得・cache・URL ingestによるモデルページ取り込みは41に残ります。41の
PostgreSQLにある `story_*` / `trpg_*` テーブルは削除せず、`86_Novel-Graph-Studio` の取り込み元として
保持するだけで、41 runtime からは使用しません。

<!-- edition:personal end integrations -->
## セットアップ

### Windows

[セットアップガイド](engineering/setup_guide.md) に従い、Python 3.12 以上、固定版 Rust、Node.js 22.12 以上、pnpm 12、Git、PostgreSQL を準備します。

```powershell
.\setup.bat --check
.\setup.bat
.\run.bat
```

設定済みの環境では [ビルドと世代切替](engineering/native-runtime.md) から更新できます。

### Linux / WSL

Debian / Ubuntu 系 Linux と WSL では `setup.sh` / `run.sh` を使用します。

```bash
chmod +x setup.sh run.sh
./setup.sh
./run.sh
```

現行 `setup.sh` は Python 3.12 以上、固定版 Rust、Node.js 22.12 以上と pnpm 12を要求します。
<!-- edition:personal begin voice -->
既定では重量級の音声依存を入れません。音声・Irodori-TTS も同時に入れる場合は次のように実行します。
<!-- edition:personal end voice -->

<!-- edition:personal begin voice -->
```bash
AOITALK_INSTALL_AUDIO_DEPS=true ./setup.sh
```

<!-- edition:personal end voice -->
外部 DB を使う場合などの詳細は [セットアップガイド](engineering/setup_guide.md) を参照してください。

### macOS

Python パッケージ自体は macOS を考慮していますが、`setup.sh` には Debian / Ubuntu 系のパッケージ管理を前提にした箇所があります。macOS では Python 3.12+、Rust、Node、pnpm、PostgreSQL、venv、フロントエンド依存を個別に用意し、`scripts/init_db_schema.py` と production build を実行してください。詳細は [セットアップガイド](engineering/setup_guide.md) を参照してください。

## 起動時の既定ポート

| 用途 | 既定 |
| --- | --- |
| Axum API | `3000` |
| Axum Web | `3002` |
| 共通Gateway（別リポジトリ） | `6002` |

<!-- edition:personal begin integrations -->
個人環境の共通Caddy、Cloudflare Worker、技術サイト、検索ゲートは [`85_CaddyGateway`](https://github.com/ttttdiva/85_CaddyGateway) が管理します。
<!-- edition:personal end integrations -->
Windows `run.bat` は AoiTalk の API と Web を起動し、既定の公開prefixは `/at` です。
Enterprise/Dockerの独立配布だけは、このリポジトリの `caddy/Caddyfile.enterprise` を引き続き使用します。詳細は [公開Gateway境界](engineering/public_gateway.md) を参照してください。

## 設定・DB

- `.env` の雛形: `.env.sample`
- Python 依存: `pyproject.toml`
- Web 依存は `apps/web/package.json`、ブラウザ操作用の依存は `apps/browser/package.json`
- DB migration: `alembic/versions/`
- DB 初期化入口: `scripts/init_db_schema.py`
- Python defaults: `src/config_defaults.py`

固定 password を README に記載しないでください。初回管理者 password はローカル `.env` の `AOITALK_BOOTSTRAP_ADMIN_PASSWORD` を確認します。

## 開発・検証

[新構成の起動と移行契約](engineering/workspace-migration.md) に、Rust・SolidJS・Android の起動方法、サービス間の分担、ローカル検証と復旧条件をまとめています。

リポジトリ内の作業規約は `AGENTS.md` が正本です。通常の変更は変更範囲に応じたローカルのターゲット検証を行い、`main` push 後にリモートSHAを確認します。GitHub Actions / CI の完了は待たず、成功を完了条件にしません。WebUI のユーザー挙動を変える場合は AI WebUI QA の独立実ブラウザ確認が追加で必要です。

<!-- edition:personal begin personal -->
## 配布

この開発リポジトリと公開版リポジトリは分離されています。公開版の同期先は `ttttdiva/AoiTalk` で、`scripts/publish_public.ps1` が公開用 tree を生成します。

- Mobile 自動更新 / APK: [engineering/mobile-auto-update-standard.md](engineering/mobile-auto-update-standard.md)
- Enterprise handoff: `README.enterprise.md`

<!-- edition:personal end personal -->
## License

MIT

- [機能名称と責務の正本](engineering/feature_terminology.md)
