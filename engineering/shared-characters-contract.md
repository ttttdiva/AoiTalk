# 共有キャラクター契約 shared-characters/v1

41は共有profileの正本で、73・86は認証済みの41から取得した版を各アプリで明示的に採用する。正本のPostgreSQLテーブルは本番DBに作成済みで、FastAPIルーターは `/api/shared-characters` にマウント済み。41の会話キャラクターも版をsnapshotとしてリンクできる。既存データの移行と73・86の接続は別工程である。

## 所有と認証

profileの `owner="41"` は発行元アプリを表す。正本の所有権は認証済み41ユーザーの `owner_user_id` で分離する。consumerは41ユーザーの長期APIトークンを `Authorization: Bearer aoitpat_...` で送る。`GET /context` の `owner_user_id` と、成功応答の `X-Shared-Character-Owner-Id` を照合し、接続先base URLとownerの組で保存を分離する。成功応答は `Cache-Control: no-store` を返す。主体を解決できない場合は401、認証DB障害は503となる。

## profileと版

共有対象は名前、別名、基本設定、人格、口調、会話例、外見、代表assetのmetadataである。会話履歴、記憶、モデル、権限、音声、画像生成設定は含めない。`general` と `u1` は別IDで、`base_shared_id` は任意の関連である。

revisionは不変であり、新版登録には `expected_revision` による競合検出と `operation_key` による冪等性を使う。checksumは `SHA-256("shared-characters/v1\n" + canonical JSON)` で、canonical JSONの仕様と検証は `src/shared_characters/contract.py`、言語中立schemaは `contracts/shared-characters/v1.json` を正本とする。取得したrevisionは採用前にchecksumを再計算する。撤回しても既存revisionと採用済みsnapshotは削除しない。

## HTTP API

| 操作 | endpoint |
| --- | --- |
| 接続主体 | `GET /api/shared-characters/context` |
| 一覧・登録 | `GET/POST /api/shared-characters/profiles` |
| head | `GET /api/shared-characters/profiles/{shared_id}` |
| 指定版 | `GET /api/shared-characters/revisions/{revision_id}` |
| 版番号で指定した版 | `GET /api/shared-characters/profiles/{shared_id}/revisions/{revision}`（旧版の指定取得。応答は指定版と同じ） |
| 更新確認 | `POST /api/shared-characters/check-update` |
| 撤回 | `POST /api/shared-characters/profiles/{shared_id}/withdraw` |

HTTPのrevision envelopeは `revision_id`, `shared_id`, `revision`, `previous_revision_id`, `canonical_checksum`, `profile`, `created_at` を含み、canonical documentそのものではない。ドメインエラーは `error` と `contract_version` を返し、認証エラーとFastAPI入力検証エラーは標準形式を返す。

## 41の会話キャラクター

`characters` はグローバルな会話設定であり、共有正本は利用者ごとに分離される。リンク・版適用は操作利用者の共有storeから版を取得しchecksumを検証し、ownerを含むsnapshotを保存する。会話は保存済みsnapshotの名前、説明、人格、口調、会話例を使い、headの変更には自動追従しない。更新確認で差分を確認してから明示的に適用する。共有profileの撤回や接続不能でも保存済みsnapshotは残る。音声、モデル、system promptなどの会話固有設定と既存IDは維持する。

リンク・版適用のたびに、会話キャラの行の `description` / `personality_summary` / `example_messages` 列も適用版の内容へ揃える（行に口調の列は無く、口調はsnapshotからだけ読む）。リンク中は設定画面（Web・Mobile）が適用中の版の説明・性格・口調・会話例を読み取り専用で示し、変更は共有キャラクター画面で新しい版を登録して適用する。リンク中の更新要求は、これらの列を適用版へ戻す。リンク解除では同期済みの値を残し、解除後にローカルで編集できる。

会話キャラ（`characters`）の行は全ユーザー共通で、共有正本はリンクを作った利用者（snapshotの `owner_user_id`）の分だけが操作できる。別のユーザーが設定画面を開いたときは、行に保存済みの適用版（snapshot）の内容を読み取り専用で確認できる。`GET /api/characters/manage/{id}/shared-link/check-update` は、snapshotを検証して `managed_by_other_user: true`・`has_update: null`・`withdrawn: null`・`differences: {}` と適用版のprofileを返し、他人の正本へは問い合わせない（管理している利用者には従来の更新有無・差分と `managed_by_other_user: false` を返す）。一覧・詳細の `shared_link` にも同じ `managed_by_other_user` を載せる。版の適用・リンク解除・新規リンク・新版の登録は、管理している利用者以外には HTTP 403 と日本語の案内（「この共有キャラクターは別のユーザーが管理しています。…」）で拒否し、Web・Mobileとも該当の操作を無効にして同じ案内を示す。

## consumerの採用

73・86は取得した版をchecksum検証し、自アプリのトランザクションで明示採用する。接続先と認証scopeを採用snapshotに紐付け、41未接続でも採用済みデータを利用する。画像recipeや作品別設定は各consumerに残す。checksumは内容の整合性であり、認証の代わりではない。未検証の旧cacheやraw importを検証済み版へ昇格しない。

正本保存は `shared_character_identities`、`shared_character_revisions`、`shared_character_operations` を使い、owner単位の排他と不変revisionを保証する。合成試験用のJSON/in-memory storeを本番fallbackには使わない。
