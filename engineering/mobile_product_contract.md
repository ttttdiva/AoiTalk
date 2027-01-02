# Mobile Product Contract / Conformance Gate

Native Mobileの画面、機能、権限、受入条件は `contracts/product-contract.json` を正本とします。
v2 は Android の Kotlin・Jetpack Compose 実装を照合し、旧 Expo 版の契約も移行基準として保持します。
構造は `contracts/product-contract.schema.json`、共有 API の操作と通信型は
`contracts/openapi/fastapi.json` で定義します。

## 責務分離

```text
Axum・PyO3・Python 業務操作の共有契約
       │ scripts/generate_openapi.py --canonical-only
       ▼
contracts/openapi/fastapi.json       (共有 OpenAPI 正本・生成物)
       ├─ frontend/openapi.json       (既存 Web 互換生成物)
       ├─ frontend/src/lib/api-types.gen.ts
       └─ mobile/src/types/api-types.gen.ts (旧 Expo 向け生成物)

contracts/product-contract.json      (画面、機能、受入条件とAndroid実装の対応)
       └─ scripts/validate_mobile_product_contract.py
```

OpenAPI の型は手書き DTO を正本にしません。`mobile/src/types/api.ts` などの
既存のドメイン型は段階的に generated type を利用しますが、API の wire contract
を新たに手動複製してはいけません。生成ファイルは直接編集せず、backend の
response/request model を変更して再生成します。

## Product Contract の内容

各 capability は次を必ず持ちます。

- `id`, `domain`, `criticality`（`p0` / `p1` / `p2`）
- `operations[].operation_id`（OpenAPI の `operationId`。raw URL/routeは禁止）
- `mobile.routes`, `mobile.entry_points`, `mobile.implementation`
- `roles`, `permissions`, `scope`（Project/Space/ACL の可視性）
- `offline`, `persistence`, `mutation`
- 実行可能な前提・操作・結果を表す `acceptance`

移行元には 55 画面、31 入口、33 機能、155 個の異なる operationId、66 件の受入条件があります。
Android の新機能は同じ画面 ID から開く詳細・設定操作を含みます。画面数と機能数は別に集計します。
検証器は移行元と追加分を合わせた機能数・画面数・操作数・受入条件数を表示します。

## Android 実装の対応と更新方法

`android` は上記契約の ID から実際の Kotlin ソースへたどるための対応表です。

| 項目 | 検証対象 |
| --- | --- |
| `destinations` | `AppShell.kt` の Navigation 3 分岐キーと呼び出す Compose 関数。宣言のない分岐や未使用の宛先を検出 |
| `routes` | 既存の画面 ID ごとの実装。詳細・設定画面は親のナビゲーション内で切り替える構成も許容 |
| `entry_points` | タブ、ドロワー、親画面、認証、Gateway コールバックなどの入口 |
| `capabilities` | 各機能の実装箇所。キューの再開、スコープ照合、Docs のダイジェスト検証なども確認 |
| `operations` | 既存の operationId ごとの呼出箇所。別操作に統合した場合は `via` と `reason` を必須化 |

`site` は `apps/mobile/app/src/main/java/com/aoitalk/mobile/` 配下の相対パスと
宣言名を `#` で区切った参照です。`requires` は当該宣言内に残す呼出式や検証条件の断片で、
空白を正規化し、コメントと隣接する別の関数は除外します。`{api}` は実際の operationId から
解決した URL の固定部分を表し、動的な ID は含みません。実装のリネームや分割時は呼出元も
確かめて参照を更新してください。テストを通す目的で操作や証拠を削除してはいけません。

Android は本人確認を `workspace_identity_api_v2_session_get`、記憶の一覧と訂正を
`read_workspace_page` と `correct_personal_memory`、Docs の階層取得を
`browse_docs_api_docs_browse_get` に接続します。会話作成は端末側の固定 ID を使い、
Task の作成・更新・削除・復元は操作 ID を使った PUT と結果照会へ統合します。
旧 operationId と代替先をともに OpenAPI で検証し、読取と更新の境界を維持します。

端末に残る下書きや未送信操作は利用者と接続先で分離します。Files はプロジェクトと編集前の
本文、Memory は送信を試みた記録、Docs は権限の世代・件数・ダイジェストとカーソルを
確認します。旧版からの未送信データには、別途、同じ所有者と保存先の確認が必要です。
静的な実装照合だけで既存端末のデータ移行、再送安全性、認証済み操作を確認済みとは扱いません。

Apps runtime はこの registry の P0 capability です。Mobile は認証済みの共通 API を
直接利用し、Release-bound UI、Action run、status/log/file を同じ Project scope で扱います。
宣言と実行履歴は読み取り用にcacheできますが、Action mutation はオンライン時だけ許可し、
不確実なPOSTを汎用 sync outbox へ追加しません。

Hugging Face ブラウザ/同期、Hydrus ブラウザ、Story/Novel Studio、TRPG は Native Mobile の
capability ではありません。正本はそれぞれ独立アプリ `60_huggingface-sync`、
`57_Hydrus_App`、`86_Novel-Graph-Studio` です。

## Compose の実装と受入条件

移行元の `mobile.implementation` は `mobile/src/` にある当時の入口を残します。新しい機能では
`apps/mobile/app/src/main/java/com/aoitalk/mobile/` 以下の対応する Kotlin ファイルを指定します。
同じファイルの宣言と検査条件を `android.capabilities` に登録し、画面の呼出元も確認します。
同名の関数が一つのファイルに複数あるときは所有クラスを指定して範囲を限定します。

新しい Kotlin 実装の受入条件には `android_test` を付けます。値は
`apps/mobile/app/src/test/java/com/aoitalk/mobile/` を起点とする
`ファイル.kt#テスト関数` です。静的検証では実在する JUnit の `@Test` メソッドを照合し、
実行結果は Gradle の対象試験と別に確認します。既存の受入条件に Android 用の検査を追加する場合も
同じ形式を使えます。

| 操作 | 保存と権限 | 確認する境界 |
| --- | --- | --- |
| 初期パスワード変更・認証更新 | 本人、認証元、接続先、認証版を再検査 | 初期変更中は通常画面を開かず、通信断で二重に変更しない。切断後に以前の認証を復活させない |
| 旧版の記録 | 署名、本人、サーバーを照合し、旧 SQLite を読取専用で開く | 設定の「同期と端末データ」から開いた時に再認可する。隔離済みの題名や本文を表示しない |
| 旧版のローカル作成 | Project と Task の原本、本人、操作 ID、未送信状態を照合 | 既存サーバー記録を端末固有の原稿へ格上げしない。同期の証跡や所属が不明なものは保護する |
| クリップ取り込み | 本人、保存先、ハッシュ、添付、操作キーを照合 | 結果が不明なら同じキーで照会する。再送は未送信の確認と利用者の操作が必要 |
| 会話の主観記憶 | 本人、会話、話者、分岐、権限、観察した発言の版に限定 | 不在時の発言や忘却した原本を再表示せず、古い更新は拒否。状態を端末へ永続化しない |
| アバター・音声 | 署名されたアプリ内の再生系と検査済み素材を使用。参照音声の登録は同意を確認 | 候補の取込と使用版の切替を分ける。音声設定は他者の資産を送らず、中止時に同じ試聴を特定 |
| 手動の自動化 | 本人、接続先、自動化ごとに未確定の受付番号だけを暗号保存 | 通信断後は同じ番号で受付を確認する。無条件で別の処理を起動しない |
| 通知・初回ガイド・カレンダー | 端末の通知許可、本人の設定、接続先を検査 | OS に本文を渡さない。通知やリンクの移動と文字入力をガイドが遮らない。外部の戻り値は画面選択だけに使う |
| プロジェクト本文・Docs 属性 | 本文は元バイト列の ETag、属性は表示した版または未設定の条件を付ける | 同時編集時に編集内容を保持し、版の検査を外した PUT や再アップロードをしない |

配布時は署名の連続性と既存端末データを [更新手順](mobile-auto-update-standard.md) で確認します。
保護対象は通知・権限・旧資格の失効と、未送信の会話、下書き、Project、Task、クリップ取り込みです。
画面やテスト関数の検出結果だけで、署名の移行やエミュレーターでの受入を判定しません。

## 用途別モデル

`settings.model_selection.manage` はオンラインの管理者本人だけが操作できます。一般利用者は専用の候補を取得せず、管理者のセッション版や端末の本人が変わった場合にも操作を中止します。ローカルに保存するのは応答を失ったときに再照合するための記録だけです。設定変更のオフライン再送は行いません。[サーバー側の選択条件と競合処理](model_roles_and_agents_design.md)も確認してください。

## Settings: Embedding マスタースイッチ

`settings.embedding.read`（p1）は AI モデル設定（`tabs.settings.ai_model`）で、認証済みの全ロールにサーバーの永続値
`search.embedding_enabled` を表示します。オンライン専用でキャッシュ・変更はなく、未取得や取得失敗を ON と推測しません。
非管理者はスイッチが無効で理由を表示し、runtime 取得・解放・PATCH は一切行いません。

`settings.embedding.manage`（p1、admin のみ）は同じ画面で、検証済みの boolean 永続応答だけを反映する単一の保存、
失敗時の実値再読込、降格・unmount・遅延応答の破棄を保証します。OFF は保存後に新しく観測した runtime 状態から
排出中・解放待ち・解放済みを表示し、観測に失敗した場合は解放済みと表示しません。手動解放は維持し、ON は次の推論で遅延ロードします。
オフラインキューは使いません。

Android の JVM テスト、契約検証、認証済みエミュレーター QA は分けて記録してください。

## Settings: 共有キャラクター

`settings.shared_characters`（p1）は、会話キャラクターやエージェントとは別の、
認証ユーザーが所有する共有プロフィールを管理します。設定の「共有キャラクター」で
一覧、作成、編集、revision の比較と撤回を扱い、会話キャラクター設定からリンク、
解除、差分確認と明示的な版の適用を行います。保存は revision の比較と操作キーを
使い、競合や所有者不一致を表示します。

共有プロフィールとリンク操作は Axum のオンライン専用機能です。端末の SQLite に
プロフィールを複製せず、変更を同期 outbox に入れません。通信できない場合は取得失敗を
表示し、空の一覧や保存成功として扱わず、再接続後にサーバーから再取得します。
会話キャラクターに適用済みのスナップショットはサーバー側に保持され、共有プロフィールの
撤回やオフライン状態だけで削除されません。リンク中の会話キャラクターは、設定の
「キャラクター」で適用中の版の説明・性格・口調・会話例を読み取り専用で示し、
変更は共有キャラクター画面で新しい版を登録して適用します。

## Settings: ユーザー情報の書類

`docs.personal_documents`（p1）は設定の「ユーザー情報」の「書類」タブで、本人のスキャン書類を扱います。
API は `/api/personal-documents/*` で、要求には `X-AoiTalk-Personal-Owner` を付けます。

- 期限と再確認の提案は、書類に記載の期限（`printed_deadline`）と AoiTalk の再確認の提案
  （`suggested_recheck`）を分け、根拠・頁・記載日を表示します。タスクは利用者が「タスクに登録」
  （日付変更可）を選んだときだけ作り、自動では登録しません。
- 「書類を追加」で選んだ写真・PDF は、表示順の 1 通の書類として、Docs のクリップ取込
  （アップロード → 取込 Job、操作 ID と受付照合）で `drive/settings` の `archive_node_id` へ送ります。
  専用の取込処理は持ちません。受付が確認できない場合は同じ操作 ID で照合・再送します。
- Drive の取込状況と受付記録を表示し、失敗・変更/削除・対象外の記録は明示操作で取り込みます。
  全ページの保全と文字の読取は別々に表示します。Google の接続・フォルダ選択・ゴミ箱設定は
  Web の設定だけで行います。
- オンライン専用です。書類の情報は画面の表示中だけ保持し、端末の SQLite やキャッシュに保存しません。
  端末に残るのはクリップ取込の受付照合チケットだけです。アプリ内のカメラ撮影はなく、
  端末で撮影した写真をファイル選択から追加します。

## Navigation invariant

Android の下部タブは **今日・チャット・タスク・Docs・ファイル・Apps** の順です。
「今日」に返事がいる件数を表示します。端末内のみの場合は Apps を省きます。
個人版で `autonomous_agent_runtime` が有効な時だけ、仕事のチャットとカンバンを表示します。
それ以外の「今日」は予定と期限です。予定はタスク上部からも開けます。

- `aoitalk://today` は今日、`aoitalk://chat/<id>` は普段の会話です。
- `aoitalk://work/<id>?message_id=<発言ID>` は仕事のチャットを開きます。発言は省略できます。
  旧 `operations/kanban/<id>` と保存済みの `kanban/<id>` は同じ経路に移し、カードIDの解決をサーバーに任せます。
- 仕事の担当・自動化・共有リソースは「設定」→「AoiDots」から開きます。
  共有リソースの使用者や履歴からは、該当する仕事のチャットへ移ります。
  「Apps」には「案件探し」と「自動化」があり、「運用」からも Apps と「AoiDots」を開けます。
- 旧 Expo の画面ファイルは `navigation.routes[].path` と一対一です。Android 固有の画面だけは
  対応する `android.routes` の Kotlin 実装ファイルを path に指定し、実際の呼び出しと照合します。
  各画面に少なくとも一つの入口を定義します。

## API transport invariant

P0 機能の HTTP 呼出しは共通 API の `axum` または再同期用の `sync` を指定し、対応する
operationId と HTTP メソッドを照合します。`next_bff` は P0 の誤登録として検出します。
`contracts/openapi/fastapi.json` は移行前から継続利用する契約ファイル名です。実行時に旧 HTTP
サービスへ転送しません。公開スキーマに含めないサーバー識別チャレンジは Kotlin の nonce、
署名、接続先、保存済み公開鍵の照合箇所と、サーバーの識別専用試験で確認します。

## Native Docs と Files の検索・日付

- Docs の検索は最新の入力に対応する結果を表示し、検索中は読み込みを示す。接続先や利用者が変わった場合は検索入力と結果をクリアする。サーバー検索に失敗した場合は端末キャッシュで検索する。
- Docs の保存済み検索を端末で評価するとき、フィールド名やシステムキーは可視フィールドの ID に解決する。カードの照合はその ID を使う。
- Docs の「今日のページを開く」は、押した時点の日本標準時の日付をサーバー取得と端末キャッシュ参照に共通で使う。
- Files のファイル名検索は、現在の一覧を絞り込む。検索結果が空の場合と一覧自体が空の場合を表示で区別し、キーボード表示中も検索結果の行をタップできる。

## Native Files の文書編集

文書を開いた画面には保存ボタンも下書きの状態もありません。入力が 0.6 秒止まるたびに端末の暗号化領域へ控え、閉じる・戻る・画面の切替・アプリの切替で送信します。実装は `FileOutbox.kt`（保存と送信）、`FileEditor.kt`（共通のバーと入力欄）、`Files.kt` / `LocalFiles.kt`（画面）です。

- 変更していないファイルは書き込みません。元の内容に戻した編集も送りません。
- 送信には編集の元にしたバイト列の ETag を必ず付けます。応答を失った送信を繰り返しても、ほかの変更を上書きしません。
- 接続がないときや送信前にアプリが終了したときは、次に起動または接続したときに送ります。一覧では「未送信」と表示します。
- ほかでも変わっていたときは送らず、「両方残す」（別名の写しを作る）か「上書き」を選べます。上書きは確認してから行います。
- 読めない形式や途中までしか取得できない本文は読み取り専用で開き、保存の対象にしません。取得に失敗したときは編集画面を開きません。
- 正常に保存できたときは何も表示しません。オフライン、競合、保存の失敗だけを示します。
- 入力欄は自動入力（Autofill）の対象から外しています。本文全体が別プロセスへ渡され、大きいファイルで異常終了するためです。

## Native Files の画像・動画表示

サーバーの Files で画像（jpg / jpeg / png / webp / gif / bmp）か動画（mp4 / webm / mov / mkv / m4v / 3gp）を開くと、端末へ保存せずアプリ内で表示・再生します。選択モード中のタップは従来どおり選択の切替で、開きません。実装は `FileMedia.kt`（種別判定・範囲読み込み・ズーム計算）、`FileMediaViewer.kt`（画面）、`AuthenticatedClient.kt` の `viewBytes` / `viewRange` です。

- 取得経路と権限は明示保存と同じです。`/api/explorer/download` か `/api/projects/{id}/files/download` に同じ `path` を渡し、認証・経路検証・ACL はサーバーの判定をそのまま使います。新しい API や保存場所はありません。権限の世代が変わると表示を破棄して取得し直し、拒否は 401 / 403 / 404 のまま扱います。
- 画像は 48 MiB まで取得して `ImageDecoder` で EXIF の向きを反映し、長辺 3072 px 以内に縮小して表示します。ピンチ、ダブルタップ、パンができます。上限を超える画像は取得を打ち切り、端末に保存して開くよう案内します。
- 動画は `MediaPlayer` と範囲読み込みの `MediaDataSource` で再生します。`Range` と `If-Range`（強い ETag）で必要な区間だけを取得し、全体はダウンロードしません。次の区間は再生中に先読みします。ファイルが差し替わった、または Range 非対応の応答は古いバイト列と混ぜず、端末に保存して開くよう案内します。メモリ上のキャッシュだけを使い、ディスクへ書きません。
- 再生・一時停止、シーク、10 秒の送り戻し、全画面表示を備えます。バックグラウンドへ移ると一時停止し、画面回転では位置を引き継ぎます。閉じる・戻るで取得を中止してプレーヤーを解放します。
- 「端末に保存」は上部のアイコン、「名前を変更」と「削除」はその隣のメニューにあります。ファイル名をタップしても名前を変更できます。

サーバーの Range 応答は `tests/test_file_explorer_routes.py` と `tests/test_project_file_download_stream.py` で固定します。JVM テストは `FileMediaTest`、実画面は [Android 実UI QA](android_emulator_qa.md) の手順で確認します。

## 生成・検証

リポジトリルートで実行します。

```powershell
# API サーバーを起動せず共有 OpenAPI 正本だけを更新
venv\Scripts\python.exe scripts\generate_openapi.py --canonical-only

# Web 互換 artifact も更新する場合（既存 frontend typegen の入力）
venv\Scripts\python.exe scripts\generate_openapi.py

# 旧 Expo 互換型（frontend の openapi-typescript を共有実行環境として利用）
cd mobile
npm run api:typegen
cd ..

# Android と Expo の対応、OpenAPI、権限と永続化の契約
pwsh -NoProfile -File scripts/check.ps1 -Scope Contracts
pwsh -NoProfile -File scripts/check.ps1 -Scope Backend -TestPath tests/test_mobile_product_contract.py
pwsh -NoProfile -File scripts/check.ps1 -Scope Android
```

検証器はサーバーを起動せず、検出した差異を ID 順に表示します。
`--skip-route-files` は入力構造の確認用で、結果表示は `STRUCTURE ONLY` です。
通常のローカル検証では物理ソースの照合を含めます。`STATIC PASS` は実装箇所の照合結果です。
Kotlin の型や制御フロー全体、タップ可能性、実際のサーバー認可、利用者データの整合性は
ビルド、個別の回帰試験、[Android 実 UI QA](android_emulator_qa.md) で確認します。

変更時は capability の acceptance と対応する regression / integration / Android
scenario を同時に更新します。validator PASS は unit/エミュレーター QA の代替ではなく、API・
navigation・scope の入口を失っていないことを保証する conformance gate です。


## Native Chat: compact navigation and immediate submission

The native conversation screen owns one safe-area-aware navigation header: Back,
project-name selector, character display-name selector and title editing. It must
not add a second screen-title/status toolbar, space-path prefix or character prefix.
Selector labels wrap naturally so long names remain readable at narrow widths and
larger font scales; project selection still uses the scoped project chooser and
character names resolve from the offline cache.

The composer represents the **next** turn's model and model-specific effort, not
an earlier effective fallback route or the server's unrelated global mode. An
explicit empty effort capability hides the effort selector. Model and effort are
snapshotted together in the durable dispatch payload and validated server-side.

Native submission has a single Send control. Pressing it immediately clears the
draft and inserts a stable-ID user bubble, before SQLite or network work finishes.
A following send interrupts the active response without an extra steer/stop choice.
Direct requests use abort signals; server requests serialize confirmed cancellation
before handoff. Late events from retired generations do not modify the new stream.
Group chat uses this same submission path. Session promotion changes route params
without replacing the screen, and loading transitions never remount its children.

Foreground chat writes and background synchronization share the SQLite write
coordinator. User insertion and session counts commit atomically; transient lock
retries yield the JS thread and reuse the same submission ID. Accepted failures
stay in history for retry rather than reappearing in the composer. Unsaved-bubble
retry persists the original identity before dispatch. Account/server scope is
retained with queued input and must match before sending.

## Agent-bound Chat and Operations scope

An Agent-bound conversation keeps the human account as its owner and stores an
optional canonical `agent_id` on the session. Selecting an Agent never changes
the Character presentation, participant rows or Project membership. The
catalogue is a server-owned safe projection of the selectable Agent identity
(`id`, display name, lifecycle state, latest revision and optional Character
link); revision instructions, provider settings and credentials are not mobile
selection data.

Mobile may read a live catalogue or use a previously scoped catalogue cache for
choices. Binding, clearing or switching the session Agent is an outbox mutation
and replays with the original session scope, `agent_id` and `expected_agent_id`.
An omitted `expected_agent_id` preserves legacy dispatch semantics; an explicit
`null` means that the session must still be unbound. The server performs the
human ACL, Agent lifecycle/revision, busy-run and compare-and-swap checks. A
stale or busy binding is rejected rather than silently replacing the selection.
A queued dispatch also carries the Agent identity observed when it was created,
so reconnect cannot send an offline message to a different Agent after a
binding change.

A session the user never gave an Agent is run by the owner's default Agent. The
server binds it on creation and marks it with `context.implicit_default_chat_agent_id`
equal to `agent_id`; an explicit bind or unbind drops the marker. Mobile shows
such a session as "Agentなし" and treats the marked default as execution-only:
registering a local Agent-less Chat (promotion or explicit upload) accepts that
marked default instead of holding the send as a binding conflict, and an input
queued while no Agent was observed is dispatched with the real bound id as its
`expected_agent_id`. An unmarked Agent the user did not choose, or a different
Agent than the one explicitly selected, remains a conflict. A dispatch that
carries no observed binding omits `expected_agent_id` rather than sending `null`.
For builds that still send `expected_agent_id: null` (and for a session the
server later gave the default Agent), the dispatch compare-and-swap accepts that
`null` when the session's `agent_id` is the marked implicit default; an unmarked
Agent or any different id keeps returning 409. The Agent bind/clear compare-and-swap
(`PATCH /api/conversations/{id}/agent`) applies the same rule to an `expected_agent_id`
of `null`.

Agent conversation history and AgentRun/WorkItem status are Operations reads.
They are live, permission-checked bounded projections with no mobile
persistence; offline reads are forbidden and must not be represented as a
healthy empty list. The projections retain only safe identity, scope, state,
revision, work-item and run references needed by the Operations screen. Raw
prompts, private transcripts, tool arguments/results, provider data, leases and
credentials never cross this Mobile contract.

### 仕事のチャットとカンバン

「チャット」では「返事がいる」「動いている」「最近」の順に、各組を固定したものから新しい順に並べます。
普段の会話と仕事のチャットを一緒に表示し、どちらかだけに絞れます。普段の会話の2行目は最後の発言です。
AoiDots の常駐の会話は固定し、普段の会話と仕事のチャットの保存・同期は分けます。
カンバンに切り替えると、同じ仕事のチャットを状態別に表示します。
配達・返信・再開の仕様は [仕事のチャット](chat.md) に従います。

「今日」には文字と声で依頼を始められる欄を固定します。空の組は表示しません。
完了報告は題名と要約の一文を「見た」と同じ行に置き、差分や画面があるときだけ大きく表示します。
先頭の5件を超える報告は折り畳みます。

一覧・今日・カンバン・チャット上部の担当の印は責任者、作業中の人、最近の人の順に3人までを表示し、
残りは人数で示します。一時停止中はその場で再開できます。
会話では連続する同じ知らせと移行した記録を折り畳みます。途中で止まった回は知らせを開くと
理由と途中までの文が読めます。待つ理由と再開に必要な操作は末尾に表示します。

`WorkStore` は AoiDots の接続で本人向けのイベントを受け、再接続時に今日・一覧・開いている
チャットを読み直します。最後に取得した内容はサーバー・本人・アクセス世代ごとに暗号化して保存します。
発言は既存の送信箱でチャットごとに順に送り、再送にも同じ `client_message_id` を使います。
返事は表示した版を指定して直接送ります。古い版への返事を自動で送り直しません。

### CrowdWorks fulfillment capability contract

`operations.crowdworks_fulfillment` (p1) lets a human confirm what only a human can
know before an accepted CrowdWorks engagement is produced: the customer's materials
were received, identity documents are prepared, and the contractual delivery deadline.
The Apps entry "案件探し" opens the list of accepted engagements
(`operations/crowdworks`); each engagement opens its pre-start check
(`operations/crowdworks/[opportunityId]`). It uses the shared Axum operations
`list_opportunities_api_operations_opportunities_get` (`status=contract_accepted`,
`limit=50`), `crowdworks_fulfillment_get` and `crowdworks_fulfillment_confirm`; wire
types come from the generated OpenAPI types.

The list can switch to archived engagements. The detail screen archives or restores
the selected record through direct online Axum commands after confirmation.
These commands change local visibility only and never submit externally. Active
fulfillment cards or unresolved external actions prevent archiving.

Both reads are online-only live reads with no mobile persistence. Offline reads are
forbidden, and a failed read shows an error with a retry action rather than a healthy
empty list. The detail screen shows the card's state, the reasons the pre-start check is
blocking now (or that the prerequisites are met), and the conditions: the deadline with
its status, source (listing body, contract page or human input) and evidence — an
`unconfirmed` deadline is a prominent warning because production does not start until
a human enters a date or confirms that no deadline was set — the AI-usage terms, the
customer materials (required, human-registered received, confirmed) and the personal
information requirement (items and whether an applicant profile exists).

The confirmation form sends one direct POST (`resume: true`) with the two
confirmations, up to 20 received-material notes of 200 characters each, the deadline
(`YYYY-MM-DD`; the server rejects a malformed value with 400), the "no deadline"
confirmation and a note of up to 2000 characters. The result reports whether the
stopped card resumed (`resumed`) and the screen rereads the state. The POST is never
added to the generic sync outbox and an uncertain submission is not replayed
automatically; an in-flight submission cannot be duplicated, and a rejected or
failed submission keeps every input so the human can correct and resend it.


### AoiDots resident conversation capability contract

`operations.aoidots_resident` (p1) is the Mobile counterpart of the Web AoiDots panel.
The primary entry is the AoiDots button in the shared screen header (`header.aoidots`,
next to settings), matching the Web header button; it opens the `aoidots` screen,
which hides its own button. The unified chat list also provides a fixed shortcut
to that same screen. The shortcut does not create a regular
session or expose standard chat edit, delete or send actions. The button shows a mark while a reply is being generated,
a card waits for an answer or a message is unsent. It uses
`get_thread_api_aoidots_thread_get`, `post_message_api_aoidots_messages_post`,
and `reset_thread_api_aoidots_reset_post`; message wire types come from the generated
OpenAPI types.

Sending returns 202 immediately. Replies and action results arrive as `aoidots.message`
on the session WebSocket and persist on the originating thread. Each receipt identifies
its request with `reply_to_client_message_id` and lists outstanding actions in
`pending_action_ids`. Each result carries its `action_id`, so requests settle
independently as results arrive or are recovered from the thread. Results of cards arrive as
ordinary replies with a link that opens the work chat. Reconnection refreshes the
thread and replays live permission requests scoped to that owner and session.

Android stores the last thread and unsent messages in the encrypted account store per user and server. Expo used AsyncStorage for the same purpose. The cached thread remains readable offline. On reconnect, queued messages
send in order to their originating session with the same `client_message_id`. After a
non-network failure, Retry uses the same request ID and session. Reset is online only.
Pending text stays available as a draft that the user can restore to the composer
before sending it to the new thread. The AoiDots outbox is separate from the generic
sync outbox.

## Native sidebar conversation controls

The sidebar groups conversation creation, filters, search and history. Settings remains on the screen header gear. Search
is available from the Chat, Tasks and Files panels, ignores the currently selected
Project, and matches titles and message bodies across readable old/current history.
Successful online results merge local-only/unsent matches; offline search uses the
available device cache. Results are bounded to 50 and late responses cannot replace
a newer query.

Timeline and Project grouping share the same long-press menu for title editing,
pin/unpin, whole-branch fork, copy ID, deletion and local-session upload. Long press
must never also open the row; mutation buttons reject duplicate presses. Rename,
pin, delete and upload retain their existing server/offline rules and repository
notifications. Deleting the active session returns to Chat; promoting an active
local session replaces its route with the server ID.

A sidebar fork copies the entire current branch. Server-backed sources require a
fresh unbounded messages response without a delta cursor; a cached last message is
never a valid substitute after a failed full read. The parent chain must be complete.
Genuine unsynced inputs are retained in a local copy after reconciliation with that
full snapshot, without dispatching them. Confirmed deliveries from inactive
branches are excluded. On a local fork's first Server send, copied history is
imported before the new pending input is dispatched; the pending input itself
is not imported as already accepted history. Edited titles survive upload.
Local fork history containing system rows or attachments is retained on-device
with an explicit unsupported-import error rather than silently omitted on upload.
Empty sessions and unsupported local Group/Agent/App contexts explain why they
cannot be forked. Failed local copies are
removed rather than presented as a completed fork.
