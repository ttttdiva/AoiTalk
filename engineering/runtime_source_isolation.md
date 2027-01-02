# 実行ソースと保存先

Windows の再起動（`restart_aoitalk.py`）はビルド用（`build.lock`）と切替用（`switch.lock`）のロックを分けて持ち、ビルド中でも即時再起動が割り込める。`--update` によるビルドと Web 単独配信は、開始時点のローカル `refs/heads/main` を一度読み、`.local/runtime/<40桁SHA>/` に detached worktree を作る。ビルド、再起動処理本体、起動後の import はそのコピーを使う。マージはいつでも可能で、後から入った変更は次回に反映する。

| 名前 | 用途 |
| --- | --- |
| `src.runtime_paths.SOURCE_ROOT` | `main.py`、Python、同梱スクリプト、プラグイン、MCP、Alembic、同梱リソース、ビルド入力 |
| `src.runtime_paths.HOME_ROOT` | 元の checkout。cwd、venv、.env、設定、DB、モデル、ログ、キャッシュ、利用者データ、案件 41 の作業・マージ・配信 |

Python 子プロセスには固定したファイルの絶対パスを渡す。`-m` の場合は `module_environment()` で import 先を固定する。KT とその CLI は独立し、home の KT 環境と設定を引き続き使う。KT が保持するごみ箱用コマンドは home のキャッシュに内容ごとに置く。

`cache/native-runtime/current.json` の現行と直前の世代、それぞれのマニフェストの `revision` が復旧の基準。ほかの管理対象コピーは操作終了時に Git の手順で外す。独立した Python が使用中なら終了後の次の操作で回収する。手作業の worktree、変更のあるコピー、配信中のアセットは消さない。
