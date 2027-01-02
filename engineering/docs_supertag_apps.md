# Docs のスーパータグ

Web と Android は FastAPI の `GET /api/docs/supertag-apps` を共通の入口に使う。サーバーの固定レジストリにある専用機能は Photo、Music、Contact、家計簿 の4件。追加はクライアント両方の機能、権限、API 契約と一緒にコードで管理する。

## Docs の定義

| `definition_role` | 責務 |
| --- | --- |
| `label` | ユーザー、エージェント、Clip Ingest が作る通常タグ。型付きフィールドと継承を設定できる。 |
| `record_schema` | Day、Task、Meeting、案件情報、Person など既存の内部レコードを構成する。 |
| `app_record` | Photo の Album、Contact の Contact・Account・Interaction、家計簿の `ledger_entry`・`ledger_budget` など専用機能が参照するレコード定義。 |

通常タグの作成や割当は既存の保存ビュー、フィルター、検索、フィールドから利用できる。タグやレコードを追加しても専用アプリは4件のまま。Person のノードと Contact の関係は保存済みの参照に従う。

## 機能と権限

- Photo はログイン済みのアクターでアルバム一覧と写真・動画を直接取得する。Android はローカル Docs の同期前にも開ける。アルバム本文は「Docsページを開く」から表示する。原本、メディアごとの権限、自動取り込みは既存の Album API が扱う。
- Contact は閲覧可能な Contact と、既存の参照フィールドで関連するアカウント・交流履歴を取得する。共有画像の追加・閲覧は既存の Contact Media API が権限を検証する。
- Music の Docs ライブラリは、閲覧可能なノードのタイトルや URL フィールドに記録済みの Spotify 曲・プレイリストを表示する。通常タグや曲名だけのメモは元の Docs で扱う。Spotify 連携を有効にすると明示的な操作で公開カタログを検索できる。再生は各項目の Spotify URL から Spotify プレイヤーで行う。

- 家計簿（`ledger`）は `ledger_entry`（取引）および `ledger_budget`（月別・カテゴリ別予算）の Supertag 付き Docs ノードと型付きフィールドを正本とする。金額は整数円（JPY）で集計し、レシート画像は通常の Docs 添付ファイルとして保存する。WebUI は月次サマリー・カレンダーヒートマップ・明細・予算の4タブを提供し、Android はローカル SQLite と既存同期エンジンでオフライン閲覧・登録・編集・双方向同期に対応する。Daily ページからは当日の取引をクエリ参照で表示する。
- 共通ビュー基盤として、`KnowledgeSavedView` は従来の `list` / `table` / `board` / `calendar` / `cards` に加え `dashboard` / `timeline` / `gallery` に対応し、Supertag ごとのアクセントカラー設定（`config_json.accent_color`）を保持できる。詳細設計は [docs_supertag_views_design.md](docs_supertag_views_design.md) を参照。

## 移行と旧クライアント

`20261206_definition_roles` は既知のレコードの定義に役割を設定し、同期用の更新時刻を進める。既存 UUID、タグ割当、共有 ACL、型付きフィールド、検索用の索引、保存ビュー、アルバム原本の参照は維持される。旧 APK が先にサーバーの移行分を受信していた端末では、初回に定義メタデータを再取得する。

旧クライアントや同期契約向けに `knowledge_supertags` 系のテーブル名と `/supertags` を維持する。これらが扱うデータは Docs のタグ・レコード定義。同期の追加属性 `definition_role` は従来の行・識別子と同じ経路で配信する。
