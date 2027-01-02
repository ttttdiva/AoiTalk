# Sakana Chat 無料 Web ハーネス（実験的）

Sakana Chat の公開画面を、専用 Edge プロファイルで操作する Job のテキスト実行経路です。
対象モデルは Fugu Max / Namazu。公式 API の課金経路には接続しません。

## Windows セットアップ

AoiTalk のリポジトリルート（このブランチ）で、既存の Python 環境から実行します。
別 worktree で試す場合、Python 実行ファイルは稼働元の `<aoitalk-repository-root>\\venv\\Scripts\\python.exe` を指定し、cwd はこのブランチの worktree にしてください。

```powershell
.\venv\Scripts\python.exe -m src.services.sakana_web_transport login --owner <AoiTalkのユーザー名>
```

表示された専用 Edge で Sakana Chat のアカウント登録・ログインを行い、ウィンドウを閉じてください。メールでログインする場合は、メールの認証リンクを直接クリックせず、専用 Edge のアドレス欄に貼り付けて開きます。通常の Edge で開くと専用プロファイルへ認証状態が保存されません。
Job の実行時はヘッドレスの専用 Edge を使用し、ユーザーの通常ブラウザと画面に干渉しません。
必要なら Sakana Chat の設定で学習利用を停止してください。通常の Edge とは別プロファイルで、
AoiTalk ユーザー ID に結び付けて保持します。認証情報を設定ファイルに転記する必要はありません。

```powershell
.\venv\Scripts\python.exe -m src.services.sakana_web_transport check --model fugu-max
.\venv\Scripts\python.exe -m src.services.sakana_web_transport check --model sakana-namazu
```

各 check はテストメッセージを1回送信し、回答本文が OK であることを確認します。成功したモデルだけ
接続済みと扱います。AoiDots の「設定」→「プロバイダー」で Sakana Chat を有効にして、Job のモデル台帳から利用してください。
明示的な有効 executor リストを設定している場合は Sakana Chat を追加してください。

## 制約と検証状態

- 無料枠の回数・リセット時刻は公開数値を確認できていないため固定値を置きません。
- ログイン切れ、利用上限、接続不良を失敗として返し、同一送信の自動再送・ゲストへの切替をしません。
- テキストおよび JSON Schema の回答に限定。添付画像、PC ツール、ワークスペース書込、再開、
  通常チャットの独立 provider は未対応。AoiDots / Job のテキスト工程向けです。
- 2026-12-02 時点の未ログイン実画面で、新しいチャット、モデル選択、Namazu / Fugu Max の表記、
  ログイン要求、入力・送信ボタンを確認済み。接続準備が完了せず送信ボタンが無効で、
  実回答 DOM は未確認。最終回答は可視テキスト上の一意な開始・終了マーカーで照合する仮実装です。
  アカウント作成後に上記の E2E check が必要です。
- 利用規約: https://chat.sakana.ai/terms
- 公式 FAQ: https://chat.sakana.ai/faq
- 公式 API（別の有料経路）: https://console.sakana.ai/get-started

## Sakana Code の初回付与枠

Web の `sakana_web` と CLI の `sakana_code` は別の実行経路。Code の台帳 ID は
`sakana_code_fugu_max` と `sakana_code_namazu`。両方とも付与枠の所有者の Job で文章処理・実装・検証に使用できる。
Web の接続状態・スコア・失敗履歴は引き継がない。アカウントの購入残高や契約枠は使用しない。
自動チャージ・購入・他のクライアントからの同時消費がない、初回付与分専用のアカウントを使う。
[公式の付与条件](https://sakana.ai/code/#credits) と [有効期限・消費順](https://console.sakana.ai/terms-of-service#credit-terms) を確認する。
アカウント合算残高の API では購入分を個別照合できない。

1. Windows では WSL Ubuntu-22.04 の Linux x86_64 CLI 0.2.1 を使用する。
   [公式配布](https://dl.code.sakana.ai/cli/install.sh) のアーカイブを照合し、
   展開した実行ファイルを `cache/sakana-code/0.2.1/sakana` に配置する。
   別の配置では `AOITALK_SAKANA_CLI` に絶対パスを指定する。実行前にも固定 SHA-256 を検証する。
2. 最初のクレジットを受け取る際にリポジトリルートで
   `venv\Scripts\python.exe scripts\connect_sakana_code.py` を実行し、表示された公式URLを5分以内に同じPCで開く。
   所有者は登録済みの Sakana Web 利用者。個別指定する場合は `--owner-user-id` に AoiTalk ユーザー ID を渡す。
   [公式CLI](https://github.com/SakanaAI/SakanaCode) がブラウザ認証で通知する新規 $10 の付与額と期限が必要。
   API キー単独での登録、アカウント変更、再登録は受け付けない。
   API が合算額だけを返す場合は、当日中に管理者が公式コンソールの同一アカウントで
   APIキーのマスク表示と、請求の全明細（未使用の $10 付与のみ、購入なし、自動チャージオフ）を照合する。
   `sakana_code_budget.bind_grant` に所有者、`.env` の `SAKANA_API_KEY`、確認値の `ConsoleGrant` を渡す。
   期限は表示日の日本時間0時とし、所有者と期限を暗号化キーの認証データに含める。以降は保存したキーで照会する。
   残高増加や矛盾する内訳を検知した場合は送信を拒否する。照合後の他端末での購入や自動チャージ設定変更を
   合算額だけで常に検出することはできないため、この付与枠専用で運用する。
3. AoiDots の「設定」→「プロバイダー」で Sakana Code を有効にする。
   残高は定期取得と送信直前に検査する。接続状況はモデル利用枠の `sakana_code` で確認する。

### 作業ツール

両モデルは共通の `CLIExecutor` の `text_loop` を使用する。各工程の許可リストと実行権限に従い、
AoiDots がファイルの読み書き、コマンド実行、チーム連携などを行い、実行記録と結果を次のターンに返す。
CLI は隔離した作業場所で一時トークンを使い、実際のワークスペースへの操作は AoiDots のツールに集約する。
各ターンで1回の Responses API リクエストを予約・精算し、最終回答だけを出力スキーマで検証する。
送信前の中断で未送信と確認できる予約は返却する。

### 費用と障害時の扱い

所有者、暗号化したキー、有効期限、残額、未精算予約は data root の
`provider_usage/sakana-code.sqlite3` に保存する。両モデルと複数プロセスが同じ台帳を共有する。
期限15分前から新規送信を止める。付与台帳の削除・再生成や他の端末での並行運用をしない。
`/v1/usage` の payasyougo 残高から $0.50 を差し引いた値と台帳の未使用額の小さい方を使う。
台帳上限は合計 $9.50 で、月替わりの補充はない。残高増加・不明・失効・利用モード不一致時は送信しない。
[料金](https://console.sakana.ai/pricing) の上限として入力・出力それぞれ100万トークン当たり $2・$6 を採用。
`/v1/models` の context_window 全体と最大8192出力トークンを予約し、完了時の実測トークン数で保守的に精算する。
実請求額より早く候補外になることがある。送信結果不明時は予約を維持し、自動再送しない。
料金・モデル変更時には単価と上限を再確認する。
