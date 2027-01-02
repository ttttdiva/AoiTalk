# Windows の AoiTalk Service Supervisor

Windows の管理構成では、ひとつの常駐タスクが **41_AoiTalk - Service Supervisor** コンソールを所有する。Backend、Gemini HTTP、Worker HTTP、SearXNG コンテナー保持プロセス、AoiTalk Plugin の監視プロセスを個別に管理する。Backend の Axum が API と Web の両入口を所有して Web 世代を直接配信し、Web の状態は `Frontend` として別に表示する。各サービスの出力と状態遷移は常駐コンソールとローテーションする `logs/supervisor/supervisor.log` に集約し、既存のサービス別ログも残す。

## 既存の管理環境での起動

Supervisor 本体（状態遷移、Job Object、readiness、`status.json` / `start-backend.json`、起動依頼）は Rust の `apps/supervisor`（`aoitalk-supervisor.exe`）が担う。タスクと `run.bat` が呼ぶ `scripts/windows_supervisor.py` は入口で、引数を `--root` 付きで `aoitalk-supervisor.exe` に渡す。Python に残すのは次の 4 つだけ。

- `--is-configured`（exe が無くても `run.bat` が直接起動に切り替わらないようにするため）
- `--graceful-backend-stop`（Plugin の認証済み管理セッションが必要なため）
- 切替前に起動した Python 世代の Supervisor が使う標準ライブラリだけの `--child`
- `restart_aoitalk.py` / `setup_native.py` が使う `OPEN`・`ps`・`HIDDEN`・`listener_owned`・`load_config`

### 起動の流れ

1. `run.bat` は `%LOCALAPPDATA%\AoiTalk\supervisor\settings.json` がこの checkout の構成なら `scripts/windows_supervisor.py --request-backend` で既存タスクに起動を依頼する。85 の正式な wake 処理は同じ入口に `--wait-backend-exit` を付け、起動した Backend の世代が終わるまで待つ。
2. Supervisor が `--child Backend` を Job Object に登録し、`windows_startup_gate.py --prepare-only` で共有ランタイムを確認する。登録先の `scripts/start_aoitalk_native.ps1` は `cache/native-runtime/current.json` と世代のマニフェストから、`.local/runtime/<revision>/scripts/` の同名スクリプトを呼ぶ。
3. 固定コピーの PowerShell が、元のリポジトリに隣接する 85 の公開設定と登録ポートを照合する。固定コピーの `start_native.py` が、元の `venv` の Python、元のリポジトリのパス、選択したコミットを launcher に渡す。
4. launcher が環境を浄化し、58/85 の起動ゲート、`switch.lock` の順で取得する。マニフェスト、Python ABI、公開設定、DLL、Web 資産と固定コピーの `main.py` を照合する。ゲート待ちの間に選択が変わった場合は、終了コード 75 を受けた `start_native.py` が launcher を選び直す。
5. launcher は固定コピーの `main.py` を元のリポジトリを作業ディレクトリとして起動し、両ロックを解放する。`AOITALK_NATIVE_LIBRARY` と `AOITALK_NATIVE_STATIC_DIR` は同一世代の絶対パス、`AOITALK_NATIVE_GENERATION` はその ID、`AOITALK_NATIVE_WEB_ADDR` は通常 `127.0.0.1:3002`。標準出力・標準エラーと終了コードは親に引き継ぐ。

起動ゲートと環境の処理は `scripts/start_native.py` と `apps/supervisor/src/launcher/{gate,env}.rs` で揃える。プロファイルは環境を優先し、未指定の `AOITALK_PROFILE` と `AIVTUBER_ENV` だけを元の `.env` から補う。世代の検証条件を変えたら `tests/test_native_verifier_parity.py` で fixture を更新し、`cargo test -p aoitalk-supervisor --test verifier_parity` で Rust と Python の判定を照合する。

PowerShell と Python の補助プロセスは追加コンソールを開かない。`AOITALK_HEADLESS=false` はローカル音声を維持する設定で、子プロセスのウィンドウ表示とは独立している。ブラウザーの自動表示と 41 自身の Caddy 起動は無効にする。`frontend/.env` にある 85 管理の認証引継ぎ登録は、通常起動、終了コード 42 の再開のどちらでも上書きしない。

### Rust の実行ファイルの配置

セットアップと [再起動](restart_operation.md) で `scripts/native_bins.py` が固定コピーの Cargo 設定・ロック・ツールチェーン・`apps/supervisor/` から入力のダイジェストを求める。対応する exe がなければ Backend を停止する前にビルドし、元の `cache/native-bin/<ダイジェスト>/` に Supervisor と launcher を配置する。実行時は選択したコミットと exe の SHA-256 を確認する。

Backend の再起動では常駐中の 41 Supervisor と他のサービスを維持する。Supervisor 本体が切り替わるのは、次に統合タスクが起動した時。

## 起動ゲート

`85_CaddyGateway/runtime/state/aoitalk-backup-start-gate/operation.lock` を既存の 58/85 契約に従い初回は作成し、Windows の排他ハンドルで保持する。`aoitalk-backup-lease/request.json` の所有者、世代、ハートビートと有効期限を検証する。バックアップ中はロックを解放して待ち直す。作成直後で読み取れない要求にも既存の 65 秒の猶予を適用する。手動でのロック削除、リース書換え、別ディレクトリへの迂回は行わない。

`powershell.exe -NoProfile -NonInteractive -File scripts\start_aoitalk_native.ps1 -VerifyOnly` は Gateway と選択世代の整合性を読み取りで確認する。ゲートの作成、DB 操作、サービス起動を伴わない。`-PublicSettings` はビルド・再起動のため公開値 10 項目だけを JSON で返す。公開設定の取得だけでは世代や起動成功の確認にならない。

## 稼働確認と終了

- `%LOCALAPPDATA%\AoiTalk\supervisor\status.json` で Backend と Frontend を含む六つの状態を確認する。API は通常 `127.0.0.1:3000/api/health` の `status=ok` と `boot_id`、Web は `127.0.0.1:3002/at/login` の空でない HTTP 200 を確認する。両 listener が所有する子プロセスに属することも検証する。リダイレクトや別サービスの応答では ready にしない。
- 一時的に応答がないサービスは degraded と表示する。異常終了時の再試行間隔は段階的に延ばし、Backend が起動に 3 回連続で失敗したら自動再試行を停止する。原因の修正後に明示的な開始要求で再開できる。
- 終了コード 42 は Backend の新しい起動を指示する。正常終了の 0 では API と Web を停止したままにし、他の管理サービスを維持する。手動の起動要求または wake で再開する。
- Ctrl+C では管理権限を確認して正常停止を要求する。処理中、所有元不明、停止未確認の場合は Supervisor を維持する。正常停止後に所有確認済みの Plugin 監視を停止し、所有する Job を閉じる。コンソールを強制的に閉じると正常停止の確認を経ない。
- 通常の再起動、強制停止を許容しない運用、実行世代の切戻しは [再起動の運用](restart_operation.md) に従う。

## 初回のタスク導入と旧定義の復旧

1. `powershell -File scripts/install_windows_supervisor.ps1 -Action Plan` で現行の定義を確認する。
2. 旧 Backend の正常停止と launcher の終了を確認する。保守時間帯に所有確認済みの Plugin 監視を `run_plugin.bat --stop` で停止し、旧 Gemini、Worker、SearXNG の各タスクを停止する。
3. `powershell -File scripts/install_windows_supervisor.ps1 -Action Install` は旧タスクの XML を `%LOCALAPPDATA%\AoiTalk\supervisor\legacy-tasks` に保存し、不要になった四つのログオンタスクを無効化する。通常は既存の AoiTalk タスクを再利用する。登録済み ACL で定義の変更が許可されない場合は、既存のログオンゲートから同じ利用者の `AoiTalk - Service Supervisor` に起動を依頼し、元のログオン処理は終了する。ポートと Gemini OAuth の状態は保持する。
4. `settings.json` に登録された起動タスクを開始し、全状態とポートを確認する。旧タスク定義への切戻しは統合タスクを停止した後に `-Action Rollback` で行う。旧タスクの自動開始やアプリのソース・実行世代・DB の復元は含まれない。

Power Agent と Agent Job Monitor はアプリ停止中も動作する独立した非表示タスクのままにする。共有ローカル LLM コーディネーターの所有元も維持する。Supervisor が設定されていない環境の `run.bat` は既存の対話コンソール、Plugin 起動、`main.py` と終了コード 42 の再開経路を使用する。


## Web 配信の所有と復旧

Windows の通常 checkout では両入口を Axum が所有し、静的配信も Axum の `apps/server/src/transport/web_catalog.rs` が同じプロセスで直接行う。別の Web 子プロセスや動的ポートは無い（旧 `scripts/web_origin.py` は廃止）。3002 固有の認可、Gateway 署名、Cookie、WS、API、リダイレクト、CSP も Axum 側にある。OCI は同梱物を使う。

配信表は `build_native_runtime.py` の世代ストアを読むだけで、書き換えない。配信するのは次のものに限る。

- 選択中の Web リリース
- 有効期限内の履歴
- バックエンドの切替から 7 日間は、退役したバックエンドの `/assets/`

起動時と選択が変わったときに、各ファイルをマニフェストのダイジェストと照合する。照合が終わってから配信表を交換する。マニフェストに無いパス、リンク、`.env`・`.map`・鍵ファイルは配信しない。選択はリクエストごとに読み直す。読み直しや照合に失敗したリクエストは 500 になり、配信表は直前のまま残る。追加の常駐タスクや Caddy の設定は不要。Web 世代の確認と復旧は [再起動手順](restart_operation.md) を参照。
