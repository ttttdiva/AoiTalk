# AoiTalk Plugin の起動

Pluginの通常起動には、リポジトリ直下の `run_plugin.bat` を使います。Plugin専用設定は `plugins/AoiTalk_Plugin/.env` に置きます。root `.env` へのTunnel IDやruntime keyのコピーはしません。

```bat
run_plugin.bat
run_plugin.bat --stop
```

引数なしは起動ensureです。未設定なら `NOT_CONFIGURED` を表示して終了コード2を返し、Pluginは接続しません。初回起動では `AoiTalk Plugin` というタイトルの独立した監視窓を開きます。`STARTED` は監視窓の起動受付を表し、runtimeのhealth/readinessを表しません。実runtimeがhealthyかつreadyになった後だけ、監視窓のstatusに `ready` が記録されます。既に同じwatcherが確認できる場合は既存窓を維持して `ALREADY_RUNNING` を返します。

rootの `run.bat` もmain起動前に `run_plugin.bat` を一度呼びます。Plugin未設定やPlugin側の起動失敗はAoiTalk本体の起動を止めません。AoiTalkのexit 42再起動はmainだけを再起動し、Plugin監視窓やruntimeを再spawnしません。AoiTalkの通常終了でもPluginは独立して動き続けます。

AoiTalk backendが停止している間もPlugin runtimeは監視窓の下で維持します。その間のAoiTalk API呼出は利用できず、backend復帰後は既存tunnel-clientの認証で再開します。

`run_plugin.bat --stop` はinstance nonceに紐づくstop requestを監視窓へ送り、watcherがこのcheckoutのownership marker・alias・profile・Tunnel IDを照合してruntimeを停止した後、停止確認とwatcher終了を待ちます。確認できない場合は `STOP_UNCONFIRMED` を返し、force-killしません。所有を照合できないreceiptやruntimeは変更しません。

監視窓で通常のCtrl+Cを押してPowerShellのfinally処理が動いた場合、所有確認後にそのruntimeを停止します。Windowsの強制的な窓閉じやprocess killではfinallyを保証できません。その場合、窓が消えてもruntime停止済みとはみなしません。次回の起動ensureまたは `--stop` が記録済みPIDとprocess start timeを照合し、同じruntimeの状態を再調停します。

Windows Scheduled Taskは任意の既存background方式として残します。この起動入口はTaskを登録・有効化・無効化しません。同じ専用Taskのwatcherが実行中と確認できた場合は新しい窓を作りません。Home MCP GatewayのTask・process・alias・profileには作用しません。

## ChatGPT のツール一覧更新

Plugin のツール構成を変更した場合は `run_plugin.bat --stop` と `run_plugin.bat` で再起動し、ChatGPT の Plugin 設定からツール一覧を更新してください。現行の実行管理は `aoitalk_job_*` です。廃止済みの `aoitalk_local_task_*` / `aoitalk_agent_task_*` が残る場合はクライアント側の旧ツール一覧であり、互換ツールを追加せず再取得してください。

## 仕事のチャット

個人版で AoiDots を使う本人の Claude Code や Codex から、通常の Plugin の認証で使います。仕事を調べるだけなら `aoitalk_chats_list` で探し、返された `id` を `chat` として `aoitalk_chats_read` に渡します。古いカード番号でも開けます。

本人の依頼を新しく始めるときは `aoitalk_chats_start` に原文と条件を `text` で渡します。登録済みのタスクには `task_id` を使えます。本人の言葉を伝えるのは `aoitalk_chats_say`、全員を止めるのは `aoitalk_chats_stop` です。

### 窓から一緒に作業する

1. `aoitalk_chat_join` に `chat` と希望の `name` を渡します。実際の呼び名は `handle` です。同名の別の窓には別の名前が付きます。初回の操作番号が `window_id` になります。再参加には同じ `window_id` を指定します。
2. `aoitalk_chat_say` に `chat`、`window_id`、`text` を渡します。宛先は本文の @名前、`to` の名前か担当番号、または `reply_to` の発言番号で指定できます。`refs` には例えば `[{"kind":"file","path":"src/main.py","line":8,"label":"起動処理"}]` を渡します。合意した内容は `aoitalk_chat_decide` で「決まったこと」に残します。
3. `aoitalk_chat_wait` に `chat` と `window_id` を渡します。自分宛ての発言が届くまで既定で20秒、最長30秒待ちます。空なら続けて呼べます。届いたら次の呼び出しに `receipt` を渡します。この受信番号がその回の既読操作の番号です。`more` が真なら残りも受け取れます。待たずに確定するには `seconds=0` を使い、返ってきた発言も確認してください。切断したら同じ引数で呼び直します。
4. `aoitalk_chat_leave` でこの窓だけ退出します。窓を閉じてもほかの担当の完了を妨げません。作業フォルダは窓の持ち主が管理します。

開始・本人の発言・停止・参加・窓の発言・決定・退出には、呼び出す側で操作ごとに新しい UUID を `operation_id` として用意します。結果が不明なら同じ番号と同じ引数で再送します。停止の番号は停止処理の前に記録します。再送時にすでに動いていた場合は再停止せず `stop_unconfirmed` を返すため、現在の状態を確認してください。
