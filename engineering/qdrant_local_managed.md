# ローカル Qdrant Server の起動管理

通常の `main.py` 起動で、明示された Qdrant Server だけを AoiTalk の
ライフサイクルに結び付ける。初回インストール、image pull、index 移行、
OS サービス登録、Docker/WSL 起動、firewall 設定変更は行わない。
`--skip-services` 指定時は、この起動管理も実行されない。

## 有効化の前提と設定

1. 既存のローカル Docker Engine 28 以上が利用できることを確認する。
   Windows は既存 WSL ディストリビューション内の Docker を使う。
   接続先はどちらも `unix:///var/run/docker.sock` 固定で、remote context、
   Docker Desktop の named pipe、rootless の別 socket は対象外。
   Windows で native runtime を使う場合は Docker/WSL は不要で、代わりに
   `scripts/prepare_qdrant_native.py` で検証済み qdrant.exe を用意する。
2. 公式 Qdrant 1.16.3 image の version と RepoDigest を別途検証し、
   同じ daemon に準備する。この機能は `--pull=never` でしか作成しない。
3. Server 用 storage を別途用意し、必要な index 移行・件数・検索検証を終える。
   embedded の `local_path` を Server storage として流用しない。
   storage は Docker ホスト内の既存絶対ディレクトリの実体パスを指定する。
   Windows の場合は Windows の `D:\...` ではなく、指定 WSL 内のパス。
4. PostgreSQL の既存設定更新経路で `rag.qdrant` の次の値をまとめて設定する。
   下記は説明例であり、digest/path をそのまま実行しない。

```yaml
rag:
  qdrant:
    mode: local-managed
    host: 127.0.0.1
    port: 16333
    local_path: null
    image: qdrant/qdrant:v1.16.3@sha256:<実際に検証した64桁digest>
    storage_path: /実際に検証した/server/storage
    wsl_distribution: Ubuntu-22.04  # Windowsのみ。既存の実名に合わせる
```

`config.yaml` を編集するだけでは DB 保存済み設定を切り替えない。
`collection_name` などの既存設定は維持する。新しい API key を生成・配置せず、
このモードでは `api_key` がある設定を拒否する。空文字・空白だけの `api_key` は
未設定として扱う（qdrant-client は `api_key` が None でなければ HTTPS で接続するため、
空文字のまま渡すと平文 HTTP の local Server へ TLS を話しかけ
`SSL: WRONG_VERSION_NUMBER` で初期化が失敗し続ける）。
host、port、image、storage_path の省略や矛盾は起動エラーとなる。
DB が読めない場合も、default/embedded と推測して起動を続けない。

## Windows ネイティブ runtime（qdrant.exe）

Windows では `runtime: native` を指定すると、WSL/Docker を使わず公式
`qdrant.exe` v1.16.3 を AoiTalk が所有する process として起動する。
`scripts/prepare_qdrant_native.py` で公式 zip の SHA256 を検証して
`cache/qdrant-server/qdrant.exe` に配置してから使う。binary は
`cache/` 配下（git 管理外）、storage は `data/qdrant`（git 管理外）、
log は storage 内の `qdrant-native.log` に置く。Linux の運用と
`external` 接続は変更しない。Windows で `runtime` を省略した場合は
従来どおり Docker（WSL 必須）で、native へ暗黙 fallback しない。

```yaml
rag:
  qdrant:
    mode: local-managed
    runtime: native
    host: 127.0.0.1
    port: 16333
    local_path: null
    binary: <aoitalk-repository-root>\cache\qdrant-server\qdrant.exe
    storage_path: <aoitalk-repository-root>\data\qdrant
```

native では `image` と `wsl_distribution` を指定しない。指定した場合は
起動エラーとなる。停止は terminate（15 秒待機後に kill）で、graceful
終了ではない。qdrant.exe は Ctrl+Break で正常終了しない
（STATUS_CONTROL_C_EXIT）ため、異常終了・強制 kill 後の再起動は WAL
回復を伴う。起動管理は所有 process のみを terminate/kill し、他の
process には触れない。異常終了を検出した場合は lifetime failure として
記録し、同じ AoiTalk 実行内での再起動はせず、新しい AoiTalk 実行での
再起動が必要になる。

起動直前の実行ファイル検証：`_start_native` は spawn の直前に、指定パスを
正規化（symlink/junction を解決）した実体が `qdrant.exe` であること、
SHA256 が検証済み公式 v1.16.3（`_QDRANT_NATIVE_EXE_SHA256`）と一致すること、
その後に `--version` が `qdrant 1.16.3` であることを確認する。hash 確認
より先に `--version` を実行しない（未検証の binary は実行しない）。
検証から spawn までの間は、解決した実体を share-read で開いたままにし、
他 process による書込・rename を遮断する（実証済み：lock 中も
`--version` と起動は通り、書込・rename・削除は失敗する）。lock は hash・
`--version`・spawn の全区間を覆い、検証した実体が起動前に差し替わる窓
はない。`_native_verify_binary` も同じ lock 付き経路（`_native_verified_binary`）
へ委譲しているため、直接の検証呼び出しでも再照合だけの狭い race は残ら
ない。いずれかの確認に失敗した場合は起動せず、エラーを上げる。

保存先の制限：storage は canonical repo 内の `data/` 以下の実ディレクトリ
に限定する。パスを解決してから判定するため、junction・symlink による
repo 外への脱出を拒否する。任意の Windows 絶対パスは許可しない。
PostgreSQL 既定パスと AI モデル以外の新規作業物は repo 内に置く。

通信設定（owned YAML）：起動ごとに storage 内へ `qdrant-managed.yaml`
を原子的に再生成し、`--config-path` で渡す。内容は `service.host:
127.0.0.1`、指定 HTTP port、`grpc_port: null`、`enable_tls/cors: false`、
`cluster.enabled: false`、`telemetry_disabled: true`、storage 各 path
を固定する。storage 各 path は JSON 形式の double-quoted scalar で
書き、UTF-8 で保存する。`#` を含む path が YAML comment で切断されず、
日本語を含む path も例外なく round-trip する。子へ渡す OS 環境変数は
allowlist 方式で、`SystemRoot`・`TEMP`・`TMP`・`PATH`（DLL・temp 解決に
必要なもの）だけを通し、API key や token、`QDRANT__*` の未承認値は継承
しない。`--version` の probe にも本体と同じ allowlist 環境を渡す。
Qdrant に認証情報は不要で、明示設定だけを `_native_environment` で渡す。
`--config-path` なし・
環境変数だけでは既定 gRPC 6334 が開く可能性があるため、この YAML が
唯一の通信設定である。`TEMP`/`TMP` は親から継承せず、repo 内の専用 temp
へ明示する（本体は managed storage の `temp`、`--version` probe は
`data/qdrant-temp`）。`QDRANT__STORAGE__TEMP_PATH` も同じ repo 内 temp
で固定する。OS 全体の環境設定は変えず、子 process へ渡す環境だけを
制御する。

停止の所有権：terminate/kill が例外・timeout で終了を確認できない場合、
live handle と degraded 状態を保持し、cleanup 完了とは報告しない。
handle を先に破棄しない。spawn 中の stop で terminate が失敗した場合も、
子は `self.plan` に登録した degraded として保持し、後続の stop() が当該
child を回収できる。Job 所属確認の失敗で terminate/wait も失敗した場合は、
死亡未確認の子を `_UnconfirmedChildError` で caller へ所有 handle 付きで
引き継ぎ、live handle を close() して失わない。次回起動は port 使用中と
して fail closed し、孤児 process を採用・停止しない。

起動・停止の競合と readiness：起動と停止は同一 lifecycle lock で直列化
し、起動中の stop は readiness 公開を中断する。spawn の世代は spawn 前
に固定し、spawn 中に stop 意図が公開された場合は、登録されていない子を
terminate して起動を中断する（spawn 後の世代 bump で意図を上書きしない）。
Popen の生存だけでは healthy/ready にせず、HTTP readiness（`/readyz`＋
version 1.16.3）と同一 child の所有再確認（同一 process・同一 generation）
に加え、所有 child の PID が `127.0.0.1:port` で LISTEN していることまで
確認してから ready を公開する。port 空き確認後に別 Qdrant が bind した
場合、その別 server の ready を受け入れない。

親の異常終了と孤児化：native の子は生成時に管理者所有の Windows Job
Object（KILL_ON_JOB_CLOSE）へ所属させる（`PROC_THREAD_ATTRIBUTE_JOB_LIST`）。
あわせて `PROC_THREAD_ATTRIBUTE_HANDLE_LIST` で、継承する handle を専用
stdin（NUL）と log file の 2 個だけに限定する。`bInheritHandles=True` で
も、他の inheritable な親 handle が子へ渡ることはない。Python 3.12 の
`subprocess.Popen` には job_list の対応がないため、最小の Win32 helper
（CreateProcessW＋STARTUPINFOEX）で生成する。生成後の
AssignProcessToJobObject への fallback はない。Microsoft が、生成と割当
の間に親が落ちると孤児が残ると明記しているためである。Job の作成失敗・
所属確認の失敗は起動失敗（fail closed）で、子を terminate して ready へ
進めない。既存の無関係 process を止めることはない。実証：親を強制終了
させると子は残らず port も空く（合成検証）。

停止の監視：watcher が終了を確認できない場合（wait の例外・生存継続）は
live handle と degraded 状態を保持し、停止照合ができるようにする。死亡
が確認できた場合だけ状態を破棄する。wait の後に poll() まで例外になる
場合は死亡未確認として扱い、handle・plan を保持し、ready を解除して
failure を記録する（watcher thread が落ちても ready が残らない）。

共有 handle の寿命：`_Win32Process` の wait・poll・terminate は毎回
process handle を DuplicateHandle し、専用 duplicate に対して行う。
watcher が無期限 wait 中でも、stop() が共有 handle を close して
wait が未定義動作になることはない（duplicate が kernel object を
保持する）。無期限 wait の間は lock を保持しないため、terminate は
妨げられない。close() 自体は lock 付きで idempotent であり、watcher
と stop() が同時に close しても二重 close にならない。

storage は実ユーザーデータ：`data/qdrant` は利用者の原本データであり、
disposable ではない。削除・初期化しない。disposable なのは Docker
container の側だけで、bind mount の storage は停止後も残る。

Windows の WSL managed storage では、指定した WSL 内パスが `/mnt/<drive>/` の
DrvFS/9p bind mount になることがある。この filesystem は Qdrant が open 中の
segment directory を `.deleted` へ置換する rename を拒否するため、起動 helper は
Windows + `wsl_distribution` + `/mnt/<drive>/` storage のときだけ、owned endpointの
既知collectionへ `PATCH /collections/<name>` で
`optimizers_config.max_optimization_threads=0` を適用する。これはpoint/vector/payloadを
変更せず、既存collectionの永続optimizer設定だけを更新する。WSL内の`/home/...`
などext4 storageとnative Linuxのmanaged storageには適用せず、通常の optimizer を維持する。最適化を停止するため、
segment merge・vacuum・index rebuild の自動処理による性能改善は得られない。
既存 collection の件数・検索確認と、運用側で計画した再構築は別途必要になる。
PATCHが失敗した場合は起動を成功扱いにせず、既存collectionのoptimizer errorは通常再起動まで
残り得る。Qdrant 1.16.3ではoptimizer設定変更後も実行中UpdateHandlerの状態が残るため、
変更を反映した再起動後に`optimizer_status`と件数を再確認する。
新しく作成するAoiTalk EmbeddingGemma 2 collectionにも同じtyped optimizer設定を渡す。
`aoitalk_*__eg2_<16桁hex>` 以外のcollection、remote/external endpoint、embedded local
storageにはこの設定を推測適用しない。

## 起動・終了の確認

通常起動は DB/config 準備後、index client 作成前に `/readyz` と Server の
version を確認する。readiness が 30 秒で成立しなければ起動失敗とし、
この試行で作成した所有 container のみを片付ける。
起動後は既存の検索確認手順で collection 件数・代表検索を確認する。

HTTP のホスト公開は `127.0.0.1:<port>` のみ。Docker 転送のため container 内の
HTTP bind は `0.0.0.0:6333` とする。6334/gRPC、6335/cluster はホストへ公開せず、
cluster は無効にする。既存 Docker bridge 内の別 container からの到達性を
分離する新規 network/firewall 設定は行わない。

通常終了と起動途中の Ctrl+C/SystemExit は、実行ごとの所有 token と取得済み
container ID、image、mount、公開設定を再検証し、その container のみ停止する。
通常停止後は disposable な container が自動削除される。bind mount の
storage は実ユーザーデータであり、削除・初期化しない。
停止・検証に失敗した場合は成功扱いにしない。

強制 kill、電源断、Docker daemon 障害では cleanup を保証できない。
次の AoiTalk 実行は残存 container を勝手に採用・停止しない。所有者と storage、
実際の稼働状態を operator が確認し、許可された通常停止で解消してから再起動する。
既存の不明な listener/container を kill する復旧処理はない。

## 既存モードとの互換

- `mode` 省略または `external`: endpoint の起動・停止・Docker 操作をしない
- `runtime` 省略: 従来どおり Docker。`native` のみ Windows qdrant.exe を使う
- `runtime: native` + `image` / `wsl_distribution` 指定: 拒否（WSL へ暗黙 fallback しない）
- 既存 `local_path` あり、`mode` 省略: 従来の embedded 動作を維持
- `local-managed` と `local_path` の併用: 曖昧なため拒否
- 同一 AoiTalk 実行内の同じ所有 server: 設定・readiness が一致する場合だけ再利用
- 実行中の設定切替: 既存 server を停止せずエラー。正常終了してから再起動する

設定・起動管理は backend 共通のため Web/Mobile の API 契約は変更しない。
index の正式切替と検索 QA は、この起動 helper の単体検証とは別に実施する。

## 参照

- [Qdrant 1.16.3 設定](https://github.com/qdrant/qdrant/blob/v1.16.3/config/config.yaml)
- [Qdrant 1.16.3 Dockerfile](https://github.com/qdrant/qdrant/blob/v1.16.3/Dockerfile)
- [Docker port publishing と 28.0.0 未満の注意](https://docs.docker.com/engine/network/port-publishing/)
- [Docker create](https://docs.docker.com/reference/cli/docker/container/create/)

## Windows ネイティブへの移行（scripts/migrate_qdrant_native.py）

同ホスト・同 version（1.16.3）の loopback source（WSL Docker）から
loopback native target への collection snapshot 転送を行う。script は
Qdrant service の起動・停止を一切行わず、本番 WSL/Docker・本番 DB 設定・
WSL には触れない。両 endpoint は loopback の http のみで、同一 URL は
拒否する。

- 既定は read-only の `plan`（snapshot 作成・書込・転送なし）。
  `transfer` は `--execute` が必要。汎用 `cutover` は unsupported で、
  停止前に拒否する（AoiTalk 停止で owned live source も消えるため
  cutover は成立せず、1 回の lease check では数分の download/recover
  中の喪失も検知できない）。最終 cold 切替（保護 cold copy・検証・
  CAS・restore の直列化）は dots 側で行う。58/85 は改変しない。
- 転送は collection ごと：両 endpoint が 1.16.3 であることを書込前に
  確認→source snapshot 作成→target の snapshots directory へ stream
  download（1 MiB ずつ、SHA256 計算、temp 経由の排他的・原子的配置）
  →`PUT /collections/<name>/snapshots/recover` に download 済み file の
  絶対 file URI を渡して restore（POST は存在せず、basename だけの
  location は相対 URL として 400 になる）→poll で source と一致するまで
  待機→exact 検証（POST `/points/count` exact:true の件数・config・
  optimizer・payload_schema・is_empty aggregate count）→alias を
  `POST /collections/aliases` で target へ再作成（黙って落とさない、
  競合は拒否）。target が空でない場合は上書きしない。status の色
  （green/grey/yellow）は optimizer 予定の反映で、色の完全一致は検証の
  gate にしない。ただし red・unknown など明示の error 状態は、件数・
  optimizer が一致しても verified にしない（restore 完了時に拒否する）。
- 実測（dots 独立 hot rehearsal）：media 約 4.23 GB の snapshot
  upload/restore は約 409 秒のため、snapshot 操作の timeout は 900 秒
  以上とし、不明な結果は live target と照合する。timeout 900 秒は宣言
  だけでなく各操作の接続へ実際に適用する。初回 restore 時の gridstore
  map index path-not-found は無条件に無視せず、最終 receipt に記録し、
  schema・optimizer の検証を別途要求する。log scanner は locale に依存
  せず gridstore の ERROR 行を記録し（英語 "not found"・日本語「見つか
  りません」のいずれも）、restore 期間の行だけを対象にする。
- receipt は `<repo>/.runtime/qdrant-migration/<collection>.json` へ原子
  的・耐久的に書く（fsync＋tmp 置換。snapshot 名・サイズ・SHA256・
  source/target の件数・config・optimizer・alias・log 所見・timeout）。
  receipt は source/target endpoint と target storage に束縛され、別
  binding では再利用しない。recover POST の前に pending receipt を保存
  し、中断しても所有情報を失わない。中断後の再実行は live target と
  照合してから判断し、盲目的に再転送しない。検証済み receipt の resume
  は新規受入と同じ必要条件で再検証する（source 不変・live target の
  件数・config・schema・optimizer・is_empty 集計・alias）。不足 alias
  は再作成するが、別 collection へ移った alias は黙って skip せず拒否
  する。`verify` CLI も verified・binding・payload_schema・is_empty・
  alias まで確認する。binding を欠く旧 receipt は transfer では fail
  closed し、そのまま通さない。移行は `migrate-receipt` で明示的に行い、
  全面再検証に通れば binding を付けて書き戻し、通らなければ拒否する。
  source 変更・target の schema ずれ・壊れた receipt は拒否する。
  source の件数不変だけでは内容不変と扱わず、最終 cold 世代・opaque
  snapshot の provenance を維持する。collection 名は source/API/
  `--collection` 由来でも、target snapshots と receipt filename へ使う
  前に Windows でも安全な単一 basename として検証する（`../`・`:`・
  末尾 dot/space・Windows 予約名 CON/PRN/AUX/NUL/COM1-9/LPT1-9
  （上付き COM¹²³/LPT¹²³ を含む）・その他 Windows 不可文字を書込前に拒否）。snapshot 名も同じ規則で
  拒否する。配置先が target storage 内であることを正規化して確認し、
  未所有の既存 snapshot は上書きしない。uncertain recover で即時
  count が一致しない場合は pending を残して安全拒否し、遅れて適用
  された場合は次回 resume で検証する（盲目的再転送はしない）。download の tmp は
  PID＋乱数の一意名で排他作成（`"xb"`）し、既存 tmp は上書き・削除せず、
  同一 process の同時 run も競合しない。失敗時の cleanup はこの run が
  作成した tmp だけを対象とし、exclusive open 前の失敗では他者の tmp
  に触れない。endpoint URL に userinfo・
  path・query・fragment は含めず、`localhost` は `127.0.0.1` へ正規化
  する。hot rehearsal は最終 cold cutover の代わりにはならない。
