# AoiTalk 新構成の実行境界と切替条件

## 対象

基準は 00_Tool_Template の `400dcde`。PC と遠隔端末の共通入口は Web のまま維持する。新しい操作面は `apps/web` の SolidJS 2・Vite と `apps/mobile` の Kotlin・Compose から、同じ `apps/server` の Rust・Axum・Tokio に接続する。I/O を伴わない処理は `crates/core`、Python 推論プロセスとの境界は `crates/py` が持つ。UI の一覧整形・検索はサーバー側で行う。ブラウザに大規模な計算とデータ転送を追加する場合に Worker と Wasm の費用を再測定する。

API と Web は同じプロセスで起動する。Rust が HTTP、TLS、WebSocket、静的配信、URL のマウント、入力ストリームとクライアント切断を管理する。Python の操作登録表から起動時に作ったルーティング表で対象を選び、実際のアプリケーション操作を PyO3 経由で呼び出す。既存の Python による認証・DB トランザクション・業務処理・AI ライブラリはこのプロセス内で動く。サーバーから旧 Web API への HTTP 転送は行わない。

## 起動と開発

1. [セットアップガイド](setup_guide.md) に沿って環境とネイティブ世代を準備する。設定の確認には Windows の `setup.bat --check` または Linux の `./setup.sh --check` を使う。通常は `run.bat` または `./run.sh` で起動する。
2. 既存環境を更新する場合は [ネイティブ世代の構築と検査](native-runtime.md) と [再起動](restart_operation.md) を使う。85 の Gateway が管理する Personal 配備では、起動時と同じ公開設定を適用してから候補を選ぶ。85 や他アプリを停止しない。
3. 既定では API は 3000、Web は 3002。いずれも同一プロセスで動作する。Web の入口で内部専用 API を公開しない。公開経路は通常 `/at/`、直接起動は `/` にも対応する。単一のブラウザ上で両方を使う場合も Cookie のスコープと対話認証の条件を維持する。
4. `GET /api/v2/health` はネットワーク層の生存確認に使う。切替判定は `GET /api/health` の readiness、`boot_id`、`native_generation`、両リスナーの所有者、認証後の操作で行う。動画配信とリモート Job のローカルブローカーは専用リスナーに分け、通常の画面・ワークスペース経路を登録しない。外部コネクターの MCP HTTP 配信は 80 所有の Python 実行環境を使う。

## 責務と互換性

[移行対象の分類](../contracts/migration/boundaries.json) は機能ごとに移管先、判断、根拠、移行中の依存先を定める。現行の HTTP・WebSocket・Web 画面・Native 契約・MCP の参照は `python -B scripts/check_migration_contract.py --list memory` などで確認する。パス変数名を正規化した一致は重複の調査候補とする。既読、通知、受信箱作成、権限、タイムゾーン、リトライ、応答の差を確認してから統合する。契約を変更した場合は `--candidate` の内容を現行定義と照合して `inventory.json` を更新する。機械照合の対象外は動的な登録・個別ハンドラーの副作用・利用頻度・データ内容。

ログインは `/api/auth/login` でローカルまたは Active Directory を明示し、対話用ブラウザ、モバイルの署名済み接続、API の資格を区別する。サーバーは要求ごとに利用者・所属・セッション版・プロフィール・必要な権限を再確認する。旧 Cookie 名、認証鍵、アプリケーション ID は既存利用者の識別に必要なため保持する。旧サービスの一時的な Cookie 保管とトークンの再発行は廃止した。[Gateway の引継ぎ条件](axum-handoff.md) を参照。

`GET /api/v2/workspace/{kind}` の `q` は最大 200 文字、`limit` は 1～100、既定 50。応答は `items` と `has_more`。各行には `id, title, body, status, source, updated_at, version` を含む。日時のオフセットが省かれた UTC 値は UTC と明記する。取得元の上限に達した場合は、さらに候補がある可能性を表示する。全件を検索したとはみなさない。

| kind | 表示・検索と保存責務 |
| --- | --- |
| memories | 自分の有効な個人記憶。固定、重要度、更新順を維持。検索時は上位 1,000 件。ユーザーと所属が一致しない行、期限切れ、候補、忘却済み、旧版を除外。 |
| conversations | 認可された会話一覧・原文の検索結果。検索結果は最大 50 件。履歴の非表示行を飛ばす取得は最大 4 ページ。要約を原文の代用にしない。 |
| tasks | 既存の compact 応答と繰返しの実効状態を利用。次回待ちを未着手に再分類しない。 |
| projects | 所属が見えるプロジェクトの概要。一覧取得後に絞り込む。 |
| docs | 見出し・親・タグ。本文、添付と権限は Docs の所有サービスに残る。 |
| cards | `GET /api/v2/workspace/cards` は進行中の仕事のチャット全件と終了した直近100件から、仕事の ID・題名・一覧の1行を検索する。仕事の開始・再開・停止は [チャットの API](aoidots-runtime.md) が受け持つ。 |

### 個人記憶の訂正

`PATCH /api/v2/workspace/memories/{id}` は本文 `content` と読取時の `version` だけを受け取る。返却版が null の構造化記憶は専用編集が必要。Rust は所有者、範囲、状態、有効期限と版を検査する。書き込みは既存の ScopedMemoryService だけが行う。

1. 同じプロセス内の保存操作に対して `{"personal_correction":{"content":"…","version":1}}` を送る。上位に版を置かないため、未対応の保存操作は 428 で拒否する。平文の旧形式へ再送しない。
2. 保存側は行ロック中に権限、本人、範囲、有効性、版、機密判定、構造化情報を再検査する。拒否時は現在の有効版を変更しない。成功時は旧版、手動訂正の出典、監査記録を保持する。
3. Axum は置換先 ID、親 ID、所有者、本文と版の増分を確認する。応答不明時は現在の版を再取得する。訂正を機械的に再送しない。端末の暗号化保管は本人・接続先・署名鍵ごとに分離し、オフラインで保留できる訂正は 1 件とする。

[形式仕様](../specs/README.md) と `python/tests/test_workspace_http.py` を併用する。既存クライアントの通常 PATCH 契約は維持する。忘却や設定の変更は専用の認可された操作から行う。

### ユーザー情報とAIの共同編集

Web のアカウントから「ユーザー情報」、Android の設定から「ユーザー情報」を開く。基本情報の正本は本人の `scope_type=user`、`memory_type=fact` の既存記憶にある `structured_data.personal_fact`。分類と項目名の組が項目を識別し、内容と任意の確認日を持つ。通常の「個人の記憶」では構造化項目の本文を直接書き換えない。資料・長文は Docs に置き、個人の値を別のノードに同期しない。

- 本人向け一覧は `GET /api/memories?scope=user&personal_facts_only=true`。履歴は `include_history=true`、ページは `offset` と `limit` で選ぶ。旧サーバーの混在応答を避けるため、専用応答の `has_more`、所有者、範囲を照合する。
- 新規は `POST /api/memories` に `create_only=true`、操作ID、構造化項目を渡す。編集は `PATCH /api/memories/{id}` に読取版と構造化項目を渡す。古い確認日や既存項目を上書きする新規操作は競合として扱う。手動変更には手動の出典を残す。本人の照合に失敗した場合と Enterprise では専用の取得・更新を拒否する。
- 本人の会話では登録済みの `memory_search`、`memory_get` で現在版を調べ、`memory_upsert` に `personal_fact_json` と現在の本人発言の正確な引用 `personal_fact_quote` を渡す。`expected_revision` は新規なら 0、更新なら取得した版。旧版からの書き込みは自動でやり直さない。忘却後の再作成・復元でも既存履歴にある版番号を再利用しない。
- 期限・在庫は追記型台帳、家計は元資料・明細・本人確認済みの集計対象、職歴は選択資料とプロフィール版を正本にする。名称は台帳の暗号化対象に含め、旧記録の識別子も維持する。記帳候補の受理や本人確認は従来の専用操作を使う。Web の旧 `personal-ledger`、`personal-finance`、`personal-career` と Android の記憶・家計リンクは引き続き利用できる。

### 保存先を分ける基準

- 本人の長期記憶は本人の発言と訂正を根拠にする。短期要約、原文検索、選択観測は元の会話に紐付け、別の長期記憶に複製しない。
- Project・Task の指示は各スコープに残し、決定の本文は Docs の同一ノードで更新する。監査・診断の記録は Job と監査ストアが持つ。
- Job 終了後の AgentMemory は同じ Agent が後で使う学習。本人の司書に記憶操作の許可がある場合、同じ成果整理で根拠付きの学びを提案し、Docs や記憶と重なる行は除く。対象の Job と担当者、権限、成果の版を再検査し、別の要約モデルを並行して呼ばない。専用の要約設定だけを使う利用者の既存経路も維持する。モデル待機中に DB 接続を保持しない。AoiDots の停止要求と実行再開位置は Job の正本に残す。
- [キャラクターの主観](character-engine.md) は話者・会話・分岐・在席・版で独立させる。通常の記憶を自動で流用しない。
- [専用 Chromium](managed-browser.md) を本人別のプロフィールで使う。操作判断は上流の Jev が行う。既存の Edge を選ぶのは利用者がブラウザ、PC またはタブを明示した場合に限る。

## 検証と切替

- ローカルの標準入口は `pwsh -NoProfile -File scripts/check.ps1`。契約には `-Scope Contracts`、Rust と PyO3 には `-Scope Rust`、Web には `-Scope Solid`、Android には `-Scope Android`、専用ブラウザには `-Scope ManagedBrowser`、業務操作には `-Scope Backend -TestPath <対象>` を使う。実際のログイン、端末内データ保持、権限失効、外部サービス境界の確認を別に行う。
- PostgreSQL は列の追加を中心に同じデータと ID を引き継ぐ。事前に [隔離復旧手順](workspace-restore.md) でスナップショットと復元先を比較する。添付原本と暗号鍵の確認を独立して行い、元からの欠損は記録を保持して新しい欠損と区別する。
- 保守予約で受付を止め、稼働中の Job、未確認の外部処理、停止要求、操作 ID、Automation の次回実行を保全する。正常停止後にのみ技術スタックの新しい世代を選択する。起動後に通常画面と API、80、85、モバイル、MCP の経路を確認する。旧配信物の復旧時も、成功した DB 書込みは取り消さない。
- Android の配布は [署名と更新](mobile-auto-update-standard.md) に従う。同じアプリ ID の正式 APK に、署名検証と旧版を上書きする端末試験が必要となる。診断用に別 ID の debug APK も使える。
