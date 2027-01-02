# AoiTalk 開発資料索引

このディレクトリは開発者向けのリポジトリ資料専用です。AoiTalkのDocs（データベース上のKnowledgeNode）とは別物であり、ユーザーからDocsへの保存を依頼された場合の代替保存先にはしません。

この索引は、リポジトリ内の文書を **現行運用**, **実装契約**, **設計根拠**, **生成・参照** に分けます。現行の実装・設定・テストと照合するための入口です。

重要: 設計書や調査記録に書かれた「現状」「未実装」「件数」「行番号」は、その文書を書いた時点の記録です。現在の runtime 仕様を確認するときは、現行コード・設定・migration・テストと、下記の現行運用文書を優先してください。

## 1. 現行運用・利用手順

実際のセットアップ、運用、release で参照する文書です。実装変更時に追随させる対象です。

| 文書 | 用途 / 正本として照合する実装 |
| --- | --- |
| [setup_guide.md](setup_guide.md) | Windows/Linux/macOS セットアップ。`setup.bat`, `setup.sh`, `run.bat`, `run.sh`, `pyproject.toml`, `frontend/package.json` |
| [DISCORD_BOT_SETUP.md](DISCORD_BOT_SETUP.md) | Discord。`src/bot/handlers/command_handler.py` と bot/service 設定 |
| [live_voice_backend.md](live_voice_backend.md) | Live Voice。`src/services/live_voice_service.py`, live voice routes/defaults |
| [llama_cpp_muse_glimmer_setup.md](llama_cpp_muse_glimmer_setup.md) | managed llama.cpp / GGUF。model profile registry と local provider 実装 |
| [local_llm_storage_policy.md](local_llm_storage_policy.md) | managed GGUFの保存先、外部root必須guard、hash検証付き移設手順 |
| [irodori_tts.md](irodori_tts.md) | Irodori-TTS runtime/setup。`pyproject.toml`, setup scripts, vendored runtime |
| [irodori_character_voice_integration.md](irodori_character_voice_integration.md) | Irodori character voice assets/API |
| [miotts_tts.md](miotts_tts.md) | MioTTS integration |
| [gemini_tts.md](gemini_tts.md) | Gemini TTS（`gemini-3.8-flash-tts` / `gemini-3.8-flash-lite-tts`）のキャラクター音声・API・外部送信 |
| [yomi_linter.md](yomi_linter.md) | TTS 共通読みリスク検出 |
| [mage_vl.md](mage_vl.md) | Mage-VL / SGLang video route |
| [growi-rag-setup.md](growi-rag-setup.md) | GROWI knowledge source |
| [logging.md](logging.md) | ログ配置・rotation。`src/utils/log_layout.py`, housekeeping |
| [security_hardening.md](security_hardening.md) | field encryption / local security |
| [pricing_catalog.md](pricing_catalog.md) | cost catalog。実単価の正本は `config/pricing_catalog.json` |
| [openapi_typegen.md](openapi_typegen.md) | FastAPI OpenAPI → TypeScript 型生成 |
| [schema_drift_check.md](schema_drift_check.md) | Alembic と Drizzle の schema drift 検知 |
| [mobile_server_power.md](mobile_server_power.md) | モバイルから自宅PCの AoiTalk を起動・停止（自宅LANの電源エージェント / 公開ポータル、停止ホールド） |
| [mobile-auto-update-standard.md](mobile-auto-update-standard.md) | APK / `latest.json` / mobile release |
| [enterprise_project_permissions.md](enterprise_project_permissions.md) | Enterprise project ACL / migration operation |
| [enterprise_secrets.md](enterprise_secrets.md) | Enterprise secret boundary |
| [chatgpt_web_director.md](chatgpt_web_director.md) | ChatGPT Web Director の利用・CLI |
| [chat.md](chat.md) | 仕事のチャット、担当、配達と復旧、今日の仕様 |
| [aoidots-runtime.md](aoidots-runtime.md) | AoiDots の会話と仕事の実行、API、運用 |
| [task_workspace_rebuild.md](task_workspace_rebuild.md) | 現行 task workspace の構成と参照先。歴史的なファイル名は維持 |
| [media_brand_portfolio.md](media_brand_portfolio.md) | MediaOps ブランドポートフォリオ配置表と簡易設定手順。47素材・15アカウント・8下書き・9管理参照 |

## 2. 現行の実装契約 / データ契約

以下は一般ユーザー向け runbook ではなく、特定機能のデータ形・writer・curation の不変条件です。コード変更時に契約として扱います。

- [feature_terminology.md](feature_terminology.md) — AoiDots・チャット・担当・カンバン・タスクなどの用語
- [agent_domain_model.md](agent_domain_model.md) — Agent・版・実行記録と仕事のチャットの対応
- [ai_agent_platform.md](ai_agent_platform.md) — Agent運用・model routing・自動化・外部action境界
- [clip_ingest_contract.md](clip_ingest_contract.md) — ClipIngest plan / provenance / editable typed-content / sync 契約
- [docs_editing_invariants.md](docs_editing_invariants.md) — Docs writer / node 形状の不変条件
- `latest.json.example` — mobile 配布 metadata の例

## 3. 再利用する設計根拠

- [jev_browser_agent.md](jev_browser_agent.md) — 既存Microsoft Edgeのログイン済みタブを操作する拡張機能。Jev/LLM切り替え、インストール、設定、実動作検証

これらは重要な設計根拠ですが、**現在の runtime 仕様そのものではありません**。過去時点の DB 件数、未実装項目、ファイル行数、API の有無を現行仕様として引用しないでください。

- [adr/2026-08-07-scoped-memory-v2.md](adr/2026-08-07-scoped-memory-v2.md) — ADR。採用判断の履歴として保持

設計文書と実装が食い違う場合は、設計文書を推測で現行化せず、現在のコードを確認したうえで「設計記録」と「現行 runbook」を分離してください。

## 4. 参照データ

- `reference/characters/*.csv` — TTS character/speaker 参照データ
- `reference/spotify/seed_genres.json`
- `reference/spotify/seed_genres.md`

参照データは生成元・provider の契約を確認せずに文章都合で書き換えないでください。

## 5. リポジトリ直下の文書

- `README.md` — 日本語の現行概要 / public publish でも利用
- `README.en.md` — 英語の現行概要 / public publish でも利用
- `README.zh-CN.md` — 中国語の現行概要

## 文書更新ルール

1. バージョン、model list、DB table count、migration count、料金、API listのような変動値を複数文書へ複製しない。
2. setup の正本は setup/run scripts、DB schema の正本は Alembic、Python defaults は `src/config_defaults.py`、frontend dependencies/scripts は `frontend/package.json`。
3. Next.js BFF と FastAPI は共存している。片方を「すべての CRUD」「AI 専用」と断定する場合は実コードを確認する。
4. `未実装` と書く前に route/service/test を検索する。
5. 個別Task/Jobの企画・実施計画・進捗・引継ぎ・完了報告・一回限りの調査/検証結果は、AoiTalkアプリ内のProject Docsに保存し、該当Task/Jobが特定できれば関連付ける。engineering/には再利用する現行仕様、実装契約、運用手順、設計根拠、機械可読の契約/fixtureのみを置く。混在資料は分離し、移管元の削除前にDocsの本文を再取得して照合する。既存のGit履歴は書き換えない。
6. 個人 checkout の絶対パスを一般手順へ書かない。`<repo>`、`$REPO_ROOT`、現在の checkout からの相対パスを使う。
