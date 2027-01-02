# Docs・Supertag ビュー基盤拡張 & 家計簿専用アプリ 設計書

## 1. 設計方針

- **正本の一元化**: 家計簿の取引・予算データはすべて既存の `knowledge_nodes` + `knowledge_supertags` + `knowledge_fields` + `knowledge_field_values` + `knowledge_attachments` に保存する。独立した家計簿テーブルや重複DBは作らない。
- **通常ノードの簡潔さを維持**: Supertag を持たない通常 Docs ノードは従来のシンプルなアウトライナーメモ帳のまま変更しない。
- **再利用可能なビュー基盤**: 集計・可視化部品（KPIカード、カテゴリ集計、折れ線・棒・円グラフ、カレンダーヒートマップ、タイムライン、画像ギャラリー、フィルタ一覧、アクセントカラー設定）を共通化し、家計簿だけでなく任意の Supertag の保存ビュー（`KnowledgeSavedView`）から利用できる構成にする。
- **整数円計算**: 日本円（JPY）を基本とし、金額の保持・集計・予算差額はすべて整数（Python `int` / TypeScript 整数円）で行い、浮動小数点誤差を構造的に排除する。
- **オフライン・双方向同期**: Android は既存のローカル SQLite と同期エンジン（`mobile/src/repositories/docs.ts` / `mobile/src/sync/engine.ts` / `src/api/docs_sync.py`）を通じて取引・予算をローカル読み書き・キュー同期する。
- **Daily との参照連携**: Daily ページでは `day_date` に一致する取引レコードをクエリ参照で表示し、取引データを Daily 本文へ重複保存しない。

## 2. Supertag スキーマ定義

既存の `DEFAULT_DOCS_SUPERTAGS`（`src/services/docs_workspace.py` および `frontend/src/lib/docs-model.ts`）に以下の `app_record` 定義を追加する。

### 2-1. `家計簿` (`system_key="ledger_entry"`, `definition_role="app_record"`)

- `title`: 取引内容（例: `昼食（ラーメン）`）
- `description`: 補足メモ
- 添付ファイル (`knowledge_attachments`): レシート・関連画像
- 型付きフィールド:
  | フィールド名 | `system_key` | `field_type` | 備考 |
  | --- | --- | --- | --- |
  | 取引日 | `ledger_date` | `date` | 必須・ピン留め（`YYYY-MM-DD`） |
  | 金額 | `ledger_amount` | `number` | 必須・ピン留め（整数円） |
  | 区分 | `ledger_kind` | `options` | `支出` / `収入`（既定: `支出`）・ピン留め |
  | カテゴリ | `ledger_category` | `options` | `食費`, `日用品`, `交通費`, `住居・光熱`, `通信`, `趣味・娯楽`, `交際費`, `医療・健康`, `衣服・美容`, `教育・書籍`, `旅行・イベント`, `給与・収入`, `その他`・ピン留め |
  | 店舗・購入先 | `ledger_merchant` | `text` | 任意 |
  | 支払い方法 | `ledger_payment_method` | `options` | `現金`, `クレジットカード`, `電子マネー`, `QR決済`, `口座振替`, `その他` |
  | 関連ノード | `ledger_related_node` | `reference` | イベント・アルバム・案件等の関連 Docs ノード |
  | 重複防止キー | `ledger_dedupe_key` | `text` | エージェント・再送信・同期時の二重登録防止キー |

### 2-2. `家計簿予算` (`system_key="ledger_budget"`, `definition_role="app_record"`)

- `title`: 例 `2026-12 趣味・娯楽 予算`
- 型付きフィールド:
  | フィールド名 | `system_key` | `field_type` | 備考 |
  | --- | --- | --- | --- |
  | 対象月 | `ledger_budget_month` | `text` | `YYYY-MM` または `default`（既定月間予算） |
  | カテゴリ | `ledger_budget_category` | `options` | `全体` + 取引カテゴリ一覧 |
  | 予算額 | `ledger_budget_amount` | `number` | 必須（整数円） |

## 3. 共通ビュー基盤 (`KnowledgeSavedView` + `supertag-views`)

- `KnowledgeSavedView.layout` に既存の `list` / `table` / `board` / `calendar` / `cards` に加え、`dashboard` / `timeline` / `gallery` を追加する。
- `KnowledgeSupertag.config_json` に `accent_color` / `theme_preset` を保持でき、WebUI / Mobile の双方で Supertag ごとのアクセントカラーを切り替えられるようにする。
- 共通部品（`frontend/src/components/docs/supertag-views/`）:
  - `aggregation.ts`: 汎用レコード集計・期間比較・日別ヒートマップ算出（整数演算対応）
  - `widgets.tsx`: 数値カード、カテゴリ別集計、折れ線グラフ、棒グラフ、円グラフ、カレンダーヒートマップ、タイムライン、画像ギャラリー、フィルタ済み一覧、アクセントカラーピッカー
  - `generic-supertag-dashboard.tsx`: 任意の Supertag の型付きフィールドからダッシュボードを自動構成するビュー

## 4. API・契約・エージェント連携

### 4-1. FastAPI (`src/api/supertag_apps_routes.py`)
- `GET /api/docs/supertag-apps` のカタログに `{"id": "ledger", "name": "家計簿"}` を追加。
- `GET /api/docs/supertag-apps/ledger/summary`
- `GET /api/docs/supertag-apps/ledger/dashboard`（ダッシュボード一括取得：明細・定期支出・集約元ソース・予算）
- `POST /api/docs/supertag-apps/ledger/sync`（購入記録・領収書からの明細集約。`source:<原本ID>` で重複防止、原本非破壊）
- `POST /api/docs/supertag-apps/ledger/recurring`（定期支出の追加）
- `PATCH /api/docs/supertag-apps/ledger/recurring/{node_id}`（定期支出の更新）
- `PUT /api/docs/supertag-apps/ledger/preferences`（家計簿表示設定の更新）
- `GET /api/docs/supertag-apps/ledger/entries`
- `POST /api/docs/supertag-apps/ledger/entries`
- `PATCH /api/docs/supertag-apps/ledger/entries/{node_id}`
- `DELETE /api/docs/supertag-apps/ledger/entries/{node_id}`
- `GET /api/docs/supertag-apps/ledger/budgets`
- `PUT /api/docs/supertag-apps/ledger/budgets`
- `GET /api/docs/supertag-apps/ledger/daily/{day_date}`
- `POST /api/docs/supertag-apps/ledger/entries/{node_id}/receipts`
- `GET /api/docs/supertag-apps/ledger/attachments/{attachment_id}`

すべてのエンドポイントは既存の Docs ACL（`can_read_node` / `can_write_node` / `docs_readable_node_predicate`）を適用し、`scripts/generate_openapi.py` 経由で Web / Mobile の生成型を同期する。

### 4-2. エージェントツール (`src/tools/docs_direct.py`)
- キーワードや正規表現による固定的な意図分類は追加せず、LLM の意味理解に委ねる。
- `docs_ledger_record`: 支出・収入の登録および訂正（`dedupe_key` による二重登録防止、レシート画像ファイル添付対応）。
- `docs_ledger_query`: 月別・期間別・カテゴリ別・関連ノード（イベント等）別の集計、明細検索、前月比較、予算対比。
- `docs_ledger_set_budget`: 月別・カテゴリ別（または全体）予算の設定・更新。

## 5. WebUI / Android / Daily 連携

- **WebUI**: `docs-supertag-ledger.tsx`（サマリー / カレンダー / 明細 / 予算の4タブ構成、月切替、追加・編集・削除ダイアログ、レシート閲覧、Docsページ遷移、アクセントカラー設定）。Daily ページに `docs-daily-ledger-card.tsx` を参照表示。
- **Android**: `mobile/src/lib/ledger-local.ts` でローカル SQLite から直接集計・検索し、`docsRepo` 経由のローカル書き込み＋既存同期エンジンでオフライン登録・編集・削除と双方向同期を実現。`supertag-ledger-app.tsx` を `SupertagAppsBrowser` に統合し、オフラインでも利用可能にする。Daily 画面にも参照カードを表示。

## 6. 取引の安全な更新と同期

- 家計簿の取引・予算ノードの作成、更新、アーカイブは DocsGraphService を経由する。削除・添付は家計簿取引タグを検証する。
- 同じチャットメッセージと同一引数の登録、Webの同一入力フォームの再送は重複防止キーで処理する。訂正時の未指定項目は保持する。集計は返却明細の上限と分離する。
- Androidでは既存のDocs添付表示と認証済みレシートアップロードを使う。レシートの追加には接続と明細の同期が必要。アクセントカラーは既存Supertag設定へ保存し、同期完了時に家計簿・Dailyを再読込する。
