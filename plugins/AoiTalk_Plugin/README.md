# AoiTalk Plugin（41単独導入）

このディレクトリはAoiTalk MCP v2サーバーの正本です。41 checkout内で、AoiTalk API本体とは別プロセスとして動きます。80 checkout、80のPython環境・`.env`・`PYTHONPATH`は使いません。41本体のMCP v1依存、API、DBには手を加えません。

公開catalogは Task、Projects、Tags、Knowledge sources と仕事のチャットを扱います。API契約とACLは41本体を使います。

Museへの新規委任前に `aoitalk_cli_session_list` の `muse_agents` を確認し、対象の `agent_id` と `agent_revision_id` を create に渡します。履歴には退役済みAgentも残ります。空配列は該当候補なし、null・項目なしは取得不可です。create はその時点の認可と経路を再確認します。

CLI sessionのlocal providerは`codex-cli` / `claude-cli` / `grok-cli` / `antigravity-cli`で、従来どおり`model`と`working_directory`が必須です。`muse-remote`は41側所有routeで、共通identity/idempotencyと任意の`working_directory`（場所のヒント） / `title` / `role_context_mode` / `agent_revision_id`を受け付けます。MuseはローカルGit workspaceを作成せず、必要としません。remote createへmodel、effort、permission、capabilityを送ると、null指定を含めclientがHTTP送信前に拒否します。

`role_context_mode`は`raw`または`agent_role`です。省略/nullはbodyから省き、`agent_role`で`agent_revision_id`を省略したときは41側が正規権限を検証したrevisionをatomicに固定します。指定revisionはUUID規約で検証してそのまま送り、stale拒否は`agent_revision_stale`として返します。Pluginはlatest revisionを取得・注入しません。応答では実際のrevision/binding、role mode/hash、remote execution boundaryとdelivery状態を返し、role本文、credential、provider handle、local host pathを除去します。prepared/sentをrole適用の証明として扱いません。

この同期はsource契約までで、live API、provider、Tunnelへの接続や運用routeの有効化は確認していません。

## 41だけで導入する

1. 41 checkoutのルートで次を実行します。専用venvはpackage内の`venv/`に作られ、41本体の`venv/`には触れません。

   ```powershell
   Copy-Item plugins\AoiTalk_Plugin\.env.example plugins\AoiTalk_Plugin\.env
   powershell -NoProfile -ExecutionPolicy Bypass -File plugins\AoiTalk_Plugin\scripts\setup.ps1
   ```

2. [OpenAI公式tunnel-client v0.0.14 release](https://github.com/openai/tunnel-client/releases/tag/v0.0.14)からWindows AMD64版を取得します。確認済みの版は`0.0.14+0f870e50a973fa820d4c409000059e181e8d242b`です。公式asset/checksumを確認して展開し、`.env`の`TUNNEL_CLIENT_PATH`に`tunnel-client.exe`の絶対pathを設定します。代わりに`plugins\AoiTalk_Plugin\.tools\tunnel-client.exe`へ置くか、`PATH`上の`tunnel-client`を使えます。binaryはGitに含めません。setupはclientをdownload/updateしたりTunnelを作ったりしません。

   公式CLIで`--version`、`help quickstart`、`help runtimes`、`runtimes connect --help`、`runtimes status --help`、`run --help`を実行して確認済みです。この構成は`runtimes connect`を使います。

3. `.env`に既存の`AOITALK_BOOTSTRAP_ADMIN_USERNAME` / `AOITALK_BOOTSTRAP_ADMIN_PASSWORD`を設定し、発行済みのAoiTalk用IDを`HOME_MCP_AOITALK_TUNNEL_ID`へ、runtime keyを`HOME_MCP_AOITALK_RUNTIME_API_KEY`へ設定します。既存のlogin identityを使い、新しいadmin、bypass identity、scope拡張は作りません。実ID/keyをREADMEやログへ書かないでください。

   41本体の`.env`をidentity参照に使う場合は`HOME_MCP_AOITALK_ENV_FILE`に絶対pathを書きます。このファイルから読むのは既存bootstrap username/passwordだけです。Plugin設定ファイルの選択とは別で、80の`.env`は参照しません。Plugin設定は既定でこのpackageの`.env`を使います。`connect_tunnel.ps1 -EnvFile <path>`はそのファイル全体をPlugin設定として選び、URL、target、Tunnel設定を含む値を検証と起動の両方へ渡します。空のusername/password placeholderはidentity参照先へfallbackし、空でないPlugin設定値や環境変数を優先します。API URLは`HOME_MCP_AOITALK_URL`で指定でき、既定は`http://127.0.0.1:3000`です。plain HTTPはloopbackに限ります。

   新AoiTalk Tunnel IDはこの41側設定だけに置きます。80側の`HOME_MCP_AOITALK_TUNNEL_ID`は未設定のままにし、homeの`CONTROL_PLANE_TUNNEL_ID`やruntimeを変更しません。1 IDで2つのPlugin catalogを公開できるかは検証していないため、2 IDがOpenAIの一般仕様として必須とは説明しません。

4. 設定を検証してから手動起動します。検証は接続せず、起動はTaskを登録しません。

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File plugins\AoiTalk_Plugin\scripts\connect_tunnel.ps1 -ValidateOnly
   powershell -NoProfile -ExecutionPolicy Bypass -File plugins\AoiTalk_Plugin\scripts\connect_tunnel.ps1
   ```

   aliasは`aoitalk-41`、profileは`aoitalk-plugin-41`、health portは既定`127.0.0.1:8783`です。portが使用中ならlauncherは接続前に失敗します。`AOITALK_PLUGIN_HEALTH_LISTEN_ADDR`を空きloopback portへ変更してください。別checkout/entryのalias、profile、Taskは停止・上書きせず失敗します。

### Console / module entryを直接使う場合

専用venvの`aoitalk-plugin` console entry、または`python -m aoitalk_plugin.stdio`をPlugin package外のworking directoryから起動する場合は、起動環境に正規rootを指定してください。`AOITALK_PLUGIN_ROOT`は`.env`と`aoitalk_plugin`があるPlugin directory、`AOITALK_REPOSITORY_ROOT`は41 checkout rootです。別のPlugin設定ファイルを使う場合は`AOITALK_PLUGIN_CONFIG_FILE`にその絶対pathを指定します。省略時は`AOITALK_PLUGIN_ROOT`直下の`.env`です。`HOME_MCP_AOITALK_ENV_FILE`は引き続きbootstrap identity参照だけを選びます。

```powershell
$repo = (Get-Location).Path
$plugin = Join-Path $repo 'plugins\AoiTalk_Plugin'
$env:AOITALK_PLUGIN_ROOT = $plugin
$env:AOITALK_REPOSITORY_ROOT = $repo
$env:AOITALK_PLUGIN_CONFIG_FILE = Join-Path $plugin '.env'
& (Join-Path $plugin 'venv\Scripts\aoitalk-plugin.exe')
# module entryを使う場合:
# & (Join-Path $plugin 'venv\Scripts\python.exe') -m aoitalk_plugin.stdio
```

5. ChatGPTのPlugins/Connectors画面でcustom MCP serverを追加し、Connectionを**Tunnel**にして新しいAoiTalk tunnelを選択します。自分のaccountでPluginをInstallし、tools一覧をRefresh/再読込してください。tool call中もtunnel-clientを起動したままにします。

## Windowsログオン時の起動

手動起動を確認してから専用Taskを登録できます。登録scriptは`-ValidateOnly`を実行し、Taskを自動開始しません。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File plugins\AoiTalk_Plugin\scripts\install_autostart.ps1
Start-ScheduledTask -TaskName 'AoiTalk Plugin'
```

Task名は`AoiTalk Plugin`、working directoryは41 checkout、entryはこのpackageの`connect_tunnel.ps1 -Watch`です。homeのTask/config/runtimeは変更しません。watchは30秒ごとに専用aliasのhealth/readyを確認し、専用aliasだけを再接続します。

状態・PID・時刻は`logs/aoitalk_plugin/status.json`、watchログは`logs/aoitalk_plugin/supervisor.log`、clientログは`logs/aoitalk_plugin/tunnel-client.log`、tool telemetryは`logs/aoitalk_plugin/tool_logs/`です。profileは`data/aoitalk_plugin/profiles/`、cacheは`cache/aoitalk_plugin/`です。

HTTP と stdio の診断ログは `logs/aoitalk_plugin/runtime-{claude|muse|stdio}-{PID}.log` に直接書き込みます。5 MiB ごとに切り替え、過去3世代を保持します。パイプに接続された標準エラーと HTTP の標準出力は同名の `.raw.log` に分離し、stdio の標準出力は MCP 応答専用です。各サービスの起動時に7日以上更新されていない同サービスの診断ログを整理します。

切断・再起動前に利用者へ通知してください。手動復帰はこの41 checkoutで行います。

```powershell
Stop-ScheduledTask -TaskName 'AoiTalk Plugin'
powershell -NoProfile -ExecutionPolicy Bypass -File plugins\AoiTalk_Plugin\scripts\connect_tunnel.ps1 -Stop
powershell -NoProfile -ExecutionPolicy Bypass -File plugins\AoiTalk_Plugin\scripts\connect_tunnel.ps1 -Watch
```

`-Stop`はidentity markerとaliasを照合後、このruntimeだけを停止します。Task削除は同じcheckoutで`install_autostart.ps1 -Unregister`を使います。homeのTunnel ID/Taskを復旧目的に変更しません。

## 開発・テスト

root pytestの既定collectionは`tests/`だけなのでpackageのMCP v2 testsはroot MCP v1 suiteに混ざりません。専用venvで実行します。

```powershell
plugins\AoiTalk_Plugin\venv\Scripts\python.exe -m pip install -r plugins\AoiTalk_Plugin\requirements-test.lock
plugins\AoiTalk_Plugin\venv\Scripts\python.exe -m pytest plugins\AoiTalk_Plugin\tests
```

`scripts/smoke.py`は41 APIへ接続せず、stdio の初期化と道具一覧の件数・重複を確認します。管理contract fixtureは80から移した固定copyで、41側OpenAPI/Pydantic出典SHAを含みます。API/DTO検証は41 checkoutの既存`venv/`を使います。

41と80の両checkoutが隣接している開発環境では、次のコマンドが記録済みの80のGit revisionから移管元のclientとfixtureをSHA-256で照合します。

```powershell
plugins\AoiTalk_Plugin\venv\Scripts\python.exe plugins\AoiTalk_Plugin\scripts\check_migration_sources.py
```

## 移管元と重複

Plugin正本は41の`plugins/AoiTalk_Plugin/aoitalk_plugin`です。80からAoiTalk固有clientを分離し、このPluginを正本として扱います。MCP packageを80からimportせず、大きな共通化もしません。移管baselineは80の`e130d4744623f4518cad6785fe200b09e288c317`で、CLI client/schemaのRole/Muse契約は80の`4c1ba420301140b799ee0c30e440f250230743b5`から同期しました。manifestのCLI recordsだけこのsource commitへ更新し、他moduleのprovenanceは各recordの既存pinを維持します。管理contract fixtureは41の実装を正本とします。記録済みrevisionの出典hashを検証できます。現在の契約は41の実装とテストを正本とします。

Enterprise handoffからこの任意Plugin packageを除外します。Enterprise外部連携制約は変更しません。Public配布は既存tracked-file規則でpackageを含めます。ID、runtime key、`.env`、binary、venv、profile、log、cacheは配布しません。

CLI の `aoitalk_cli_session_tail` はイベントの `next_cursor` と、Attempt 出力の `output_cursor` を別々に返します。次回はそれぞれ `after` と `output_cursor` に渡してください。出力は最大 4000 文字ずつ返し、`output_has_more` が真なら続けて取得します。保持範囲から失われた文字数は `output_lost_chars` に表示します。`output_cursor` は後続 Attempt の待ち行列も保持するため、Attempt が終わった後も引き続き渡してください。

### Claude Code プロジェクト向けタスク読取

専用 venv の `python -m aoitalk_plugin.task_read_stdio` は、既存の認証と設定読み込みを使い、`aoitalk_tasks_list` と `aoitalk_task_read` だけを公開します。必要なツールが欠ける場合は起動しません。Claude Code のプロジェクト `.mcp.json` では Python の絶対パスと `AOITALK_PLUGIN_ROOT`、`AOITALK_REPOSITORY_ROOT` を指定します。設定・identity の参照先を変更する場合は上記の `AOITALK_PLUGIN_CONFIG_FILE` / `HOME_MCP_AOITALK_ENV_FILE` にパスだけを指定し、認証情報自体は記載しません。参照可能な範囲は既存の AoiTalk 認証に従います。


### Claude（claude.ai カスタムコネクタ）向けHTTP入口

ChatGPTのTunnelと同じcatalog（`build_mcp_server`）を、認証付きStreamable HTTPでClaudeに出します。ChatGPT側のTunnel、alias、Task、health portには触れません。

- 入口: `python -m aoitalk_plugin.http_server --secret-dir <絶対path>`。listenは`127.0.0.1:8784`だけです。
- 認証: `/aoitalk-mcp/<64桁hex>/mcp`の秘密pathと`Authorization: Bearer <token>`の両方が一致しないと404/401です。秘密は`.local/claude-http/secrets/`（本人だけのACL、Git対象外）に置き、引数やログに出しません。
- 公開: 既存Cloudflare Tunnel `aoitalk-home`の`nk-h01.f5.si`に`^/aoitalk-mcp/[0-9a-f]{64}/mcp$` → `http://127.0.0.1:8784`のingressを1本足します（85_CaddyGatewayの管理script）。新しいTunnel、DNS、hostは作りません。

`powershell
powershell -NoProfile -ExecutionPolicy Bypass -File plugins\AoiTalk_Plugin\scripts\install_claude_http_task.ps1
`

秘密がなければ作り、Task `AoiTalk Plugin - Claude`（ログオン時起動、落ちたら1分後に再起動）を登録して起動します。`-Unregister`で止めて削除します。起動時のエラーは`logs/aoitalk_plugin/claude-http.log`で確認できます。

claude.aiでは **Settings > Connectors > Add custom connector** に`.local/claude-http/secrets/connector.txt`のURLを入れ、認証は **No sign in**、Request headersに`Authorization`と`Bearer ...`を入れます。このファイルは表示・共有しないでください。
## 単一クリップ取り込み（Personal Clip Intake）

旧 `aoitalk_clip_prepare` は読み取り専用の移行案内だけを返します（`ok=false`、`saved=false`、`error=clip_prepare_retired`）。旧一覧が表示されたら `tools/list` で再取得してください。クリップの保存は本体の単一受付台帳・振り分けルーター（`/api/personal/clip-intake/*`）へ統一しています。プラグインは `/api/auth/login/mobile` で取得した対話的アクセストークン（Cookie なし Bearer）で認証します。

- `aoitalk_intake_connection`: 認証と `/api/personal/clip-intake/records?limit=1` の読み取り疎通を確認（書き込み未検証）。
- `aoitalk_intake_targets`: `GET /api/personal/clip-intake/targets` で振り分け先ルート一覧と設定済みDocs取り込み先（Inbox・fallbackを除外）を参照する。
- `aoitalk_intake_submit`: テキスト・URL・Base64ファイル（`file_name`, `file_base64`, `mime_type`）を `POST /api/personal/clip-intake/ingest` へ投入（テキストのみは JSON、ファイル添付ありは multipart/form-data、既定 `source_label="plugin"`、添付上限 10 MiB）。受付台帳の record（`id`, `status`, `route_kind`, `destination_label`, `review_reason` 等）を返す。判定できない投入は Docs の Inbox へ保存せず `needs_review` に残す。
- `aoitalk_intake_records`: `GET /api/personal/clip-intake/records` で受付台帳（`status`, `route_kind`, `q`, `limit`）を参照する。
- `aoitalk_intake_correct`: `POST /api/personal/clip-intake/records/{record_id}/correct` で誤分類・要確認レコードを訂正し、次回ルーティングヒントへ反映する。
- `aoitalk_intake_retry`: `POST /api/personal/clip-intake/records/{record_id}/retry` で保存済み原本を使って再分類・再振り分け（既定 `quality="high"`）を実行し、保存ノードの実在を検証する。
- `aoitalk_intake_search`: `GET /api/personal/clip-intake/search` で 個人の記録を検索する。

外部作業は既存認証を設定した上で `python scripts/report_external_work.py report --repo-id <登録ID> --branch <branch> --task-id <task UUID> --agent codex --state working` で申告できます。`--repo-path` は登録済みの実パスに限ります。完了段階には `--summary`、`--reviewed-sha`、`--verification` が必要です。`link --repo-id <登録ID> --work-id <作業ID> --task-id <task UUID>` で紐付けを変更できます。管理stdioの `aoitalk_external_work_report` も同じAPIを使います。認証情報は既存の環境設定から読み、引数に渡しません。


## 仕事のチャットとCLIセッション

本人の依頼は `aoitalk_chats_start`、一覧と履歴は `aoitalk_chats_list` と `aoitalk_chats_read`、本人からの発言と停止は `aoitalk_chats_say` と `aoitalk_chats_stop` です。外で開いた窓が一緒に作業するときは `aoitalk_chat_join` で参加します。[窓から参加する手順と再送](../../engineering/aoitalk_plugin_launch.md#仕事のチャット)を参照してください。

外部連携の `aoitalk_kanban_add`、`aoitalk_kanban_list`、`aoitalk_kanban_show`、`aoitalk_kanban_answer`、`aoitalk_kanban_cancel` も同じ仕事のチャットを操作します。`card.id` は仕事の番号、`card.chat_id` は会話の番号です。新規依頼の再送時は同じ `request_id` を使います。質問が複数あるときは `show` の `asks` から `ask_id` を指定し、許可を求められたときは本人の選択を `choice` に渡します。返事が届いたか分からない場合は、再送前に `show` で確認します。

CLIの `aoitalk_cli_session_create` は `agent_id`、`provider`、`idempotency_key` を必要とし、ローカルproviderではさらに `model` と `working_directory` が必要です。`send` にも同一内容を識別する `idempotency_key` が必要です。`status`、`list`、`collect`、`tail`、`cancel`、`reconnect` で観測・操作します。応答喪失時は同じキーと引数で照合し、reconnectで再送しません。`muse-remote` の利用可能な入力や結果は公開schemaとAoiTalk側の権限に従います。

### Muse 用 Streamable HTTP

共通カタログの道具を提供します。

`scripts/install_muse_http_task.ps1` でユーザーログオン時のタスクを登録・起動する。
既存の aoitalk-home に `nk-h01.f5.si` の `^/aoitalk-muse/mcp$` だけを
`http://127.0.0.1:8786` に転送するルールを既定ルールより前に置く。
Muse には https://nk-h01.f5.si/aoitalk-muse/mcp を指定し、Secure Credentials で
通常 Edge は `.local/muse-http/secrets/edge.secret`、専用プロファイルは
`profile.secret` の値だけを Bearer として登録する。両方とも同じ AoiTalk 権限で動く。
失効時は該当ファイルだけを削除する。次のリクエストから反映される。
再登録時にインストーラーを再実行すると欠けたファイルに新しい値が発行される。
