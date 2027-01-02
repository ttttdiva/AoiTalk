# AoiTalk の再起動

Windows の稼働環境のルートで、目的に合う方を一度だけ実行する。

```powershell
Set-Location <aoitalk-repository-root>
# main へ取り込んだ変更を反映する
.\venv\Scripts\python.exe scripts\restart_aoitalk.py --update
# 今すぐ復旧する（ビルドしない）
.\venv\Scripts\python.exe scripts\restart_aoitalk.py
```

取り込み後の反映に引数なしを使わない。main の最新が未ビルドなら旧版で一度再起動し、続いて裏の `--update` がもう一度再起動するため、停止が二重になる。

再起動はあらゆる作業に優先し、いつでも即実行できる。条件や事前確認を付けない。

## 即時の再起動（引数なし）

管理画面の「サーバーを再起動」も同じ処理を使う。ビルド用の `build.lock` と再起動用の `restart.lock` を分け、ビルド中でも再起動できる。再起動同士は起動確認まで直列化する。停止・世代切替に使う起動ゲートと `switch.lock` はランチャーも取得するため、起動依頼の前に両方を解放する。

1. ビルドしない。`main` の最新がビルド済みならそれを、まだなら出来上がっている一番新しい有効な世代を選んで、切替用ロックのもとで即時に旧プロセスを停止・切替する。`main` の方が新しければ、起動後に `--update` を低優先度で裏に起動する。
2. 85 の Supervisor が応答しなければ、断らずに起動し直してから進む。58/85 の起動ゲートが取れなければ、取らずに進む。画面の要求の対象 boot がすでに入れ替わっていれば、再起動は済んでいるため成功で返す。
3. 停止とポート解放を確認して選択を原子的に更新し、[Supervisor](windows_service_supervisor.md) から起動する。API と Web の所有、新しい boot_id、native_generation、ログイン画面と管理者権限を確認する。断ってよいのは、起動できる版が1つも無い時と、3000/3002 を AoiTalk ではないプログラムが持っている時だけ。

## 失敗と復旧

サーバーの Web 初期化失敗は異常終了する。再起動処理は原因を出力し、直前のコピーを再選択して 41 の Supervisor に起動を依頼する。復旧できても依頼した版への切替は失敗として返す。CLI の JSON の `restored`、管理画面からの操作は `logs/maintenance/admin-restart.log`、起動詳細は `logs/supervisor/supervisor.log` と `logs/app/latest.log` で確認する。

初回の旧 checkout 起動には固定済みの前版がない。停止前にこの方式を導入した最初のコミットから復旧用の世代も作る。旧プロセスのメモリや未コミット変更は再現できない。両版に共通の不具合、ポート競合、依存や DB 移行の不整合では復旧も失敗し得る。DB は自動で戻さない。原因解消後、選択中の版を停止状態から起動するには `--start-only` を使う。

## 変更の反映（`--update`）

`--update` は main の最新をビルドし、出来上がったら切替用ロックを取って再起動する。ビルド中に main が進んだら、最後の1つだけを作る。ビルドの失敗は、動いている版に影響させない。aoidots_update.py と、エージェントが変更を入れる時に使う。

ロックを待つ間に別の再起動が同じ版を反映していれば、再起動せず `already_live` と出力して成功で返す。省くのは、稼働中と選択中の世代がどちらもビルドした候補と同じで、その revision が今の main と一致し、ログイン画面が HTTP 200 を返す時だけ。一つでも確かめられなければ再起動する。`.env` や依存だけを変えて同じ版を再起動する時は引数なしを使う。

## 実行の記録

`restart_aoitalk.py` は実行のたびに `logs/maintenance/restart-audit.jsonl` へ1行を追記する。項目は `execution_id`、`timestamp`（UTC）、`mode`、`parent_pid`、`parent_name`、`cwd` だけで、コマンドライン、引数、環境変数、利用者データは残さない。`mode` は `immediate`、`update`、`web_request`、`start_only`、`handoff`、`verify_after`。呼び出し元が先に終了していれば `parent_name` は null になる。書き込めない時は `audit` の失敗を出力し、再起動と復旧は続ける。

## Windows の Web 単独更新

```powershell
.\venv\Scripts\python.exe scripts\deploy_web.py deploy
```

main の固定コピーから Web を構築し、`cache/native-runtime/web-<backend>.json` を交換する。API は停止しない。バックエンドや契約が一致しない場合は `restart_aoitalk.py --update` で反映する。`status` は選択表示、`rollback` は直前の Web へ戻す。

`http://127.0.0.1:3000/api/health` の boot_id と native_generation が変わらず、`http://127.0.0.1:3002/at/login` が HTTP 200 で X-AoiTalk-Web-Generation が選択と一致することを確認する。確認失敗時は直前の配信表を復元する。旧画面が必要とするアセットは切替後7日間補完する。
