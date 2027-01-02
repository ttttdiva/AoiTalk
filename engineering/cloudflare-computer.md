# 永続作業場を貸す（Cloudflare Computer）

AoiTalk が担当・仕事・認可と実行履歴を持ち、外部の Worker がファイルと計算を持つ。PC が停止しても DO のファイルは残る。AoiTalk 自体やエージェントの常駐先を移したり、停止中のホストに代わって定期実行を起動したりはしない。既存の Python の仕事のチャット・操作登録・SQLAlchemy のリースを再利用するため、選択と貸出の接続部を同じプロセスに置く。Cloudflare 固有の I/O は `shared_resources/cloudflare.py` と `deploy/cloudflare-computer` に限定する。

## 仕事別の選択

[Computer の状態一覧](https://github.com/cloudflare/computer/blob/main/packages/computer/README.md#status)・[公式 filesystem ガイド](https://developers.cloudflare.com/agents/tools/filesystem/)と npm 0.11.6 を基準にする。Stable は SDK の位置付けであり、無料枠で動く保証ではない。

| 作業 | 公式の能力と条件 | この接続での扱い |
|---|---|---|
| メモ・実装・差分調査 | Workspace、SQLite DO、ファイル、Git は Stable。Loader 不要 | Free から。読書き・検索・一覧・ローカル Git・指定リポジトリの浅い取得。大規模リポジトリ、複数リポジトリの一括取得、push は PC 側を使う |
| グラフ・小さい集計 | Codemode は Stable、Worker Loader は Paid | 許可時だけ read-only JS。`import {readFile} from 'node:fs/promises'; export default async function () {return await readFile('/notes.txt','utf8')}`。通信なし。返り値を確認してから write で保存 |
| シェルのパイプ | Worker Shell は just-bash、Loader + experimental | Linux の代用にしない。未接続 |
| ネイティブ依存、未知のビルド | ContainerBackend、computerd 同期は Experimental。旧 Legacy は deprecated | 未接続。信頼できないコードを自宅 PC に自動転送しない。GPU、Windows、実機、ADB は既存の専用先のみ |
| 成果物 | Assets・R2 読取マウント・Artifacts 連携は SDK で Stable。各製品の利用条件は別 | 既定は DO 内の SHA-256 固定スナップショット。ダウンロード時に再照合。任意の公開専用 R2 以外に配信しない。Cloudflare Artifacts サービスや R2 契約を自動作成しない |
| 次回の作業 | 同じ DO の再利用は Stable。実行の recover/replay、detach/attach は Experimental | 同じ仕事の次のセッションで再接続。実行そのものは再開・自動再送しない |

## 課金判断（2027-01-02 参照、USD）

| 対象・公式単価 | 無料または月額内 | 超過時 |
|---|---|---|
| [Workers](https://developers.cloudflare.com/workers/platform/pricing/) | Free 10万回/日、CPU 10ms/回。Paid 月額最低 $5、1,000万回・CPU 3,000万ms/月 | Paid $0.30/100万回、$0.02/100万CPU ms |
| [SQLite DO](https://developers.cloudflare.com/durable-objects/platform/pricing/)・[制限](https://developers.cloudflare.com/durable-objects/platform/limits/) | Free 全体5GB、10万回・13,000GB秒・読500万行・書10万行/日。1 DO 最大10GB。Paid 月100万回・40万GB秒・読250億行・書5,000万行・5GB月 | Free は停止し得る（日次は UTC 0時）。Paid は100万単位でリクエスト $0.15、GB秒 $12.50、読 $0.001、書 $1。保存 $0.20/GB月 |
| [Dynamic Workers](https://developers.cloudflare.com/dynamic-workers/pricing/) | Paid のみ。日別の一意 ID＋コードを月計1,000まで。リクエスト・CPU は Workers と共通 | $0.002/個日。匿名 load は毎回計上、起動 CPU も対象 |
| [Containers](https://developers.cloudflare.com/containers/platform/pricing/) | Paid 月25GiB時、375vCPU分、ディスク200GB時 | メモリ $0.0000025/GiB秒、CPU $0.000020/vCPU秒、ディスク $0.00000007/GB秒。送信は北米欧州1TB後 $0.025/GB、オセアニア・韓国・台湾500GB後 $0.05/GB、その他500GB後 $0.04/GB |
| [R2 Standard](https://developers.cloudflare.com/r2/pricing/) | 有効化・支払条件は別確認。月10GB月、A 100万回、B 1,000万回 | $0.0185/GB月、A $4.50/100万回、B $0.36/100万回。インターネット送信無料 |

AoiTalk の予約件数は請求額や残量ではない。Cloudflare のダッシュボードで既契約、同居アプリ、利用期間、残量を確認してから設定する。[Workers](https://developers.cloudflare.com/workers/platform/spend-management/) と [DO](https://developers.cloudflare.com/durable-objects/platform/spend-management/) の支出停止は別々で、全アカウントの他サービスまで止め得る。月額、保存料や別製品まで一括制限できない。超過が許可されず残量を保証できなければ有効にしない。

## 接続契約

1. 配備・秘密の登録・ルート・契約には各々事前許可が要る。`deploy/cloudflare-computer` で `npm ci --ignore-scripts`。通常設定に public route、preview、Loader はない。承認された隔離 HTTPS 経路だけを Worker に接続する。`fixture` 環境はローカル試験専用。既存の公開 Gateway は変更しない。
2. Worker secret `COMPUTER_KEY` と Windows 資格情報マネージャーの汎用資格情報 `AoiTalk/Computer/<ホスト名>` のパスワードを同一のランダムな32～128文字の base64url（パディングなし）にする。アカウント API token は使わない。ホストに `AOITALK_COMPUTER_ORIGIN=https://<ホスト名>` と `AOITALK_COMPUTER_DAILY`（1～1000、未設定なら停止）を設定。リダイレクト・環境プロキシなし。秘密はチャット・検索・設定 API・リポジトリに置かない。
3. Paid 実行には Worker の `worker_loaders: [{binding:'LOADER'}]`、`ALLOW_CODE=1`、ホストの `AOITALK_COMPUTER_CODE_MONTHLY`（UTC 暦月、既定0、最大500）および仕事ごとの明示選択がすべて必要。1回3秒、CPU 50ms、能力呼出32回。DO は32MiB超で新規書込系を制限（物理的な容量保証ではない）。テキスト・保存は各256KiB、Git パック応答は4MiBまで。
4. Web 設定 → リソース → クラウド作業場で、本人が所有する仕事を選び登録。割当は次のターンから。Clone は Worker の `GIT_REPOSITORY` と本人入力が同じ `https://github.com/owner/repo.git` のときだけ。必要なら当該リポジトリ限定の読取専用 `GIT_READ_TOKEN` を Worker secret にする。書込権限を貸さない。公開は配信専用 R2 binding `PUBLIC_FILES` と対応する別オリジン `PUBLIC_ORIGIN` のある構成だけ。公開済みオブジェクトは作業場の削除では撤回されない。
5. `WorkspaceReference` は本人・仕事・provider で台帳を引き、担当・project・task・実行中の turn を照合する。同じ仕事でも対象変更時は貸さない。操作前に排他リースを取り共有予算から失敗分を含め予約。切断・中断で結果不明なら再接続で新しい連番を確立し、ファイル・Git を確認してから続ける。履歴は ResourceEvent、画面は直近の操作。HTTP 管理 API は本人管理者のみ。削除・公開は専用ツールの列挙に含めない。

ローカル試験は同ディレクトリで `node fixture.mjs <venvのPython絶対パス>`。workerd、SQLite、Worker Loader はローカル、Python 側は実際の Terrarium 定義とツール呼出しを通す。実アカウントでの実行・課金・本物のモデルによる呼出しの証明にはならない。
