# Gemini Web を AoiDots で使う

AoiDots のモデル台帳には `Gemini Web · Neon (High)` が表示される。実行経路は `gemini-web / gemini-4-neon-high`、実行担当の ID は `gemini_web`。Windows 上の専用 Edge で Gemini Apps を操作する。Gemini API キーの発行や Antigravity CLI の認証はこの経路には不要。

仕事のチャットではカードと担当ごとに会話の URL とモデルを保存する。続きはその URL と過去の発言の表示を確認し、未読分と今回の依頼管理番号、必要な接続用の札を送る。作業場所や書き込み可否は変更時だけ伝える。今回の番号を含む利用者の行から先を照合し、完了後のタブは保持しない。URL が不明、別の会話への転送などで開けなければ、送信前に止めて次は全文から始める。接続障害・利用上限は通常の経路切替で扱う。

## 初回設定

1. Gemini Web で Neon と思考レベル「高」を選べる Google アカウントを用意する。PC 作業は Gemini Task のネイティブ Home MCP Gateway を使用する。対応する Gateway で list_job_tools / call_job_tool を提供する。
2. 専用ブラウザーを使用する AoiTalk ユーザーのログイン名または UUID を確認する。以下の `YOUR_AOITALK_LOGIN` をその値に置き換え、リポジトリのルートで実行する。所有者を設定し、モデル編成にこの担当を加える。開いた通常の Edge ウィンドウで Google に手動でログインする。ログイン中は Playwright / CDP を接続しない。

```powershell
.\venv\Scripts\python.exe -m src.services.gemini_web_transport login --owner YOUR_AOITALK_LOGIN
```

設定済みの PC では、末尾の `--owner` とユーザー名を省いてログイン画面を開き直せる。実行用の Gemini 専用 Edge が起動中なら、この経路で動いている担当がいないことを確認してから専用ウィンドウを閉じて login を実行する。Google へのログインが完了して Gemini が開いたら、通常の専用 Edge を終了する。次の確認は Gemini 側で利用可能な場合に限り、実行用の新しい専用タブでモデルとモードを選ぶ。プロンプトは送信しない。Google が引き続きログインを拒否する場合は、Google の案内に従い、Web 経路は未接続として扱う。

```powershell
.\venv\Scripts\python.exe -m src.services.gemini_web_transport check
.\venv\Scripts\python.exe -m src.services.gemini_web_transport check-workspace
```

## 仕事の割り当て

文章・画像入力は Chat の Neon High、PC 作業は Task の Neon を使用する（Task には思考レベル選択がない）。Home MCP Gateway の list_job_tools / call_job_tool をネイティブ MCP として呼び出し、同じ Task の中で連続して操作する。各試行の新しいタブで Neon の選択状態を確認し、Chat では High も確認する。Gemini 側にツール実行の確認が表示された場合は、その依頼タブで確認する。

各試行には固有の依頼管理番号がある。モデルに番号の復唱は求めない。新規タブに復元された下書きは消去し、対象の入力欄だけを操作してから依頼文全体を照合する。回収対象は、その試行で送ったメッセージに続くモデルの最終回答。停止ボタンが消え、回答のコピー・やり直し操作が表示され、本文が連続した観測で一致した時点で回収する。送信の成否が不明なまま AoiTalk が再起動した場合は、元のタブを照合して回収を試みる。回収中のタブを閉じるとその試行の回答を照合できなくなる。

Web の上限は `gemini_web` の枠として扱う。稼働中のブラウザーから読み取れた使用量とリセット時刻を編成に利用する。観測できない値は不明のまま扱う。既定は同時実行 1。モデル台帳のスコアと並列数は既存の編成設定で調整できる。

## 利用枠と画像入力

専用ブラウザの `/usage` を開き、週間・5時間の利用率と、ブラウザのタイムゾーンで表示されたリセット時刻を取得する。Antigravity CLI の利用枠とは別に集計する。Neon High は両経路で会話90・実装86・視覚90・一般作業86。同じ用途の候補として残し、通常時は会話・視覚のために温存し、残量に余裕があれば実装・一般作業にも割り当てる。依頼に添付された画像は既存の外部送信設定で許可された場合に限り Gemini の画像添付欄へ直接渡す。

無料プランでは Helium だけを使い、Neon は確認も選択もしない（`src/jobs/provider_plans.py`）。無料と記録するのは、`/usage` の表示から分かった時か、本人が契約を伝えて `record_plan("gemini_web", "free", source="owner")` で残した時。記録が無い間は不明のまま扱い、Neon も候補に残る。モデルの一覧で Neon だけが選べないことは、プランの根拠にしない。有料でも画面の一時的な不調で同じ表示になり、無料と残すと Neon が使われないままになる（2027-01-01 にこの推定を試し、試験は 2 件通ったが、この理由で採用しなかった）。有料に変えた時は `"paid"` で記録し直す。自動では戻らない。

接続の確認（`gemini_web_ready`）は、最後に成功した記録があればページを開かない。ページを開くたびに Google の新規接続の制限へ近づくため、失敗した後だけ、6分から倍に延ばして最長1時間おきに確かめる。画面の準備が間に合わなかった失敗は PC の混雑が原因なので、最長10分おきにする。

タブはすべて裏のタブなので、Edge の既定では Windows の最低の優先度になる。担当の試験やビルドで CPU が埋まると画面が準備できず、モデルを選ぶ所で必ず時間切れになるため、専用 Edge は `--disable-renderer-backgrounding` などを付けて起動する。カードが終わらせずに残したプログラムは `src/services/card_programs.py` が1分おきに終わらせる。制限を受けた時は、5分から倍に延ばして待つ。

## 実際の送信・PC 接続の検証

`check` / `check-workspace` は入力欄の検証までで、モデルへの送信は行わない。以下は実際に送信して応答を検証する。`check-workspace-e2e` は Task のネイティブ MCP 接続を検証する。所有者が希望する場合だけ `--always-allow` を付けて Home MCP Gateway に常時許可を設定できる。新規 PC 作業はネイティブ MCP を使い、作業ツールの権限・実行記録を維持する。

```powershell
.\venv\Scripts\python.exe -m src.services.gemini_web_transport check-e2e
.\venv\Scripts\python.exe -m src.services.gemini_web_transport check-workspace-e2e
```

実行タブは OS のフォアグラウンドを奪わず、タブ単位の CDP フォーカスエミュレーションで応答表示を完了させる。

道具の呼び出しを JSON の文章で書かせる方式は無い。道具を渡す依頼は、フォルダの有無によらず Task で送り、Home MCP Gateway が試行ごとの一時トークンで許可された道具を直接呼び出す。専用 Edge は AoiTalk の終了では終わらない。再起動の後は、同じタブの同じ番を引き続き聞き、その番のトークン（保存せず、依頼管理番号とこのPCの鍵から作り直す）で道具も使える。再起動の前に受けた書き込みの呼び出しは、同じ request_id でも繰り返さず「結果不明」と返す。誰も待っていない古いタブは、起動後に閉じる。伏せ字を使った番は対応表が残らないので続けず、記録を渡して新しく始める。利用枠の取得を含む自動処理はヘッドレス起動とし、手動ログインだけ通常ウィンドウを使う。

## 既存 Gemini コネクタのサービス起動

AoiTalk のサービスは Home MCP Gateway の汎用 MCP カタログへ
`list_job_tools` と `call_job_tool` を追加して配信する。コネクタの表示名、
公開 URL と OAuth issuer、承認済みの grant を引き継ぐため、同じ公開 origin と
既存の OAuth 状態ディレクトリを指定する。通常起動は Home MCP Gateway の
検証済み Rust 実行ファイルを選択し、`gemini --aoitalk-job-tools` で既存の 2 ツールを維持する。
作業の認可・実行・冪等性は従来の Broker (8769) が担当する。明示的に Python を選択した場合だけ旧入口に戻る。

```powershell
.\scripts\install_aoitalk_gateway_http_task.ps1 -Service gemini -GatewayRoot 'D:\Dev\80_HomeMCPGateway'
```

このコマンドの既定の状態ディレクトリは Gateway の `.local/gemini-mcp`。
切替中も既存リクエストを処理するには、新タスクを空きポート（例 `-Port 8777`）に起動し、同じ OAuth DB と承認キーを使う。新リスナーの issuer と resource を確認し、公開 ingress の Gemini ルールの転送先だけを新ポートへ変更する。旧ポートの接続が解放されてから旧タスクを削除する。
公開 ingress の `/gemini-mcp` と対応する OAuth discovery は設定したループバックポートへ転送する。起動後は通常の Gemini コネクタからツール一覧と
依頼に許可された操作を確認する。

2027-01-01: The corrected nearest fixture -k locked_neon passed all three plan cases (unknown, paid, free; 26.35 s). The explicit owner record was applied through the existing record_plan function only after confirming no Gemini Web plan existed; Gemini Web free/owner, Neon false, Helium true, and other provider records unchanged. No inference, provider request, quota reset or restart was initiated.
