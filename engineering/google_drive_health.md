# Google Drive（Health Sync）自動取り込み

個人プロファイルの WebUI「設定 → 外部連携 → Google Drive（健康データ）」から接続する。

- OAuth クライアント設定は既存 Google Calendar の設定を既定で再利用する。Calendar のトークンは使わず、Drive 専用の認可・暗号化トークンを保存する。OAuth・一覧取得の共通処理は `src/services/google_drive_oauth.py` にあり、スキャン書類の接続（[個人書類の取り込み](personal_document_archive.md)）とは認可・トークン・対象フォルダを共有しない。
- Google Cloud 側で Drive API を有効化し、OAuth 同意画面に読み取り専用 Drive scope を設定する。ブラウザから利用する AoiTalk と同一 origin・base path の callback URI を登録する。共有 gateway では既存の /at/api/google-calendar/oauth/callback を推奨する。登録済み URI を GOOGLE_DRIVE_REDIRECT_URI で上書きできる。
- 独立した OAuth client を使う場合は GOOGLE_DRIVE_CLIENT_ID、GOOGLE_DRIVE_CLIENT_SECRET、GOOGLE_DRIVE_REDIRECT_URI をすべて設定する。独自 callback path を使う場合は gateway の FastAPI 転送も必要。
- Google の同意画面で Drive 全体の読み取り権限が要求される。AoiTalk は本人が選択した Health Sync フォルダの CSV に取得対象を限定し、書き込み・削除は行わない。選択後に「保存・同期」を押す。以後サーバー稼働中は概ね15分間隔で差分同期する。
- CSV はユーザー・Google account・file id・version ごとに暗号化して保存し、同じ版を再保存しない。接続解除は同期を停止し、別操作で保存済みの履歴を削除できる。Google 側の認可を完全に撤回する場合は Google アカウントの接続済みアプリ管理を利用する。
- ファイル保存件数は測定レコードの数ではない。実 CSV の列名・単位・時刻は未確認で、現在集計できるのは下記の合成仕様だけ（それ以外は未集計ファイルとして数える）。画面表示は未実装。通常チャットの AI 参照経路は `personal_health_summary` ツールとして合成データで検証済み（実 CSV 形式・実 Google 認可・本番反映は未確認）。

## 本人限定の期間集計

`GET /api/personal-health-drive/summary` は本人の Web セッションだけが使える。`period` は day / week / month、
`start` と `end` は日本時間の日付で両端を含み、最大366日、既定は直近30日。週は月曜始まり。
読める列と単位は `src/services/health_sync_csv.py` の `_LAYOUTS`（歩数・睡眠分は日合計、心拍・SpO₂は測定値）。
未知の列・単位を推測しない。

- 同じ記録が日・週・月の出力に重複しても一度だけ数える。
- 日合計が複数の版で食い違う場合、その日が終わる前に書かれた版は集計途中の値として扱う。
  新しい版で置き換え、日が終わった後に書かれた版があればそれを採る。日の終了後の版どうし、同じ更新時刻の版、
  測定値（sample）の食い違いは競合とし、その指標だけを `conflict_metrics` に入れて返さない。
  版の新旧は Drive の `modifiedTime` で判断する（実機の出力で妥当性を要確認）。
- 欠測はゼロにしない。記録した 0 は記録として数える。記録の無い週・月は行が出ないため、
  指標ごとの日数は `coverage`（当日を除く記録日数・欠測日数と、当日の記録の有無）で返す。
- 当日を含む期間は `partial`。日合計の平均には当日の途中値が入るので、除いた値を `completed_mean` に返す。
  `synced_at` は集計元の同期時刻。

既存の暗号化履歴にフォルダ列がないため、直近の完全な同期で確認したファイル ID と版だけを対象にする。
再起動や選択変更の後は完全な同期が終わるまで `partial` を返す。一度に扱えるのは1500ファイル・32 MiB までで、超えると `limit`。

## 本人の個人チャットからの参照

`POST /api/personal-health-drive/chat-summary` は、本人の個人チャット（グループ・Project・App ではなく、
他の利用者や明示的に選んだ Agent がいないもの）の `session_id`、`confirmed`、指標1つを指定して統計だけを返す。
所有者ヘッダー `x-aoitalk-personal-owner` が必要で、解析の前後で条件を再確認する。
応答は利用者のブラウザへ返すだけで、会話への保存や LLM への送信はしない。

通常チャットの AI ツール `personal_health_summary` は、個人プロファイルの本人限定プライベートチャットからのみ
`metric`（1指標）・`period`（day / week / month）・任意の `start` / `end` を受け取り、
`GoogleDriveHealthService.private_chat_summary` を通じて最小限の集計統計だけを返す。
グループ・Project・App・他利用者参加・明示的 Agent・Job ターン・Enterprise プロファイルでは拒否し、
ファイル名・フォルダ ID・アカウント ID・生 CSV 行は返さない。医療判断を前提とした用途には使わない。
## Comprehensive Personal Health System (2026-12)

- **Persisted Wearable Scan (`last_complete_scan`)**: `google_drive_health_connections.last_complete_scan` stores the last complete folder scan (`account_id`, `folder_ids`, `synced_at`, `versions`) in the same transaction as `last_sync_at`. After server restart or transient sync failure, `summary()` serves the last complete scan with `status="stale"` and `synced_at` instead of an empty `partial`, while still invalidating on account or folder change and surfacing unrecognized CSV column names (headers only, never values) in `unknown_columns`.
- **Owner-Private Health Tables**: `personal_health_checkups`, `personal_health_meals`, `personal_health_logs`, `personal_health_plans`, and `personal_health_preferences` encrypt all sensitive JSON payloads at rest with record-specific AAD `(table, column, user_id, row_id)`.
- **Privacy-Guarded Vision**: Checkup OCR (`POST /api/personal-health/checkups/upload`) and optional meal photo estimation (`POST /api/personal-health/meals/upload`) use `run_complimentary_vision_json` in `src/services/clip_ingest/document_vision.py` without entering `direct_outbound_scope()`. Under `local_only` or `protected` privacy modes, zero external vision calls are made and records fall back cleanly to manual entry.
- **Private-Chat AI Tools**: `personal_health_summary`, `personal_health_overview`, and `personal_health_record` enforce owner-only private chat verification (locking the conversation row in the same transaction for writes), `personal_health_preferences` domain permissions, idempotency, and strict non-diagnostic framing. Deletes and AI permission toggles are WebUI-only.
