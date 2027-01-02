# 専用ChromiumとJevの実行契約

## 起動先

- 専用 Chromium の実行ファイルは、設定済みの `PLAYWRIGHT_BROWSERS_PATH` があればその場所、通常のセットアップではリポジトリの `cache/managed-browser/` を使用する。Rust の起動処理では Node の子プロセスだけに渡す。ブラウザ本体と本人別の永続プロフィールは別に保守する。

`src/tools/browser_agent.py` の `browser_agent` が入口。認証済み利用者と会話の識別子、現在のブラウザ設定、実行中のJobの権限はAoiTalk側で確認する。

| 指定 | 操作先 |
|---|---|
| `engine=auto` または省略、開始URLのみ | AoiTalk管理の専用Chromium。バックグラウンドで閲覧と検索を実行 |
| `engine=managed` | 専用Chromium。開始URL必須。PCやタブの指定との混在は拒否 |
| `engine=login` | 配置先PCの所有者が明示的に承認した場合に限り、同じプロファイルの手動ログイン画面を開く |
| `engine=edge`、または自動選択時のPC・タブの明示指定 | 既存のPC Bridgeの選択済みEdgeタブ |
| 自動選択で開始URL、PC、タブのいずれも省略 | 開始URLを求め、既存のEdgeには接続しない |

どの経路でも失敗後に別のブラウザで操作を再送しない。既存の `browser_agent_dedicated` は選択したPC上の専用Bridgeプロファイルと再開処理を引き続き担当する。旧 `dedicated_enabled` はそのBridge機能の設定。専用Chromiumの自動操作は `browser_agent.enabled` と `browser_agent.jev_enabled` の両方が必要になる。

## 実行と利用枠

1. `src/services/managed_browser` はサーバーが認証したUUIDを使い、公開HTTPS URL、本人の操作権、Enterpriseの外部送信設定、実行中のJob権限とキャンセルを確認する。専用ChromiumにPC接続は不要。
2. `src.native_engine.native().run_managed_browser` はPyO3の呼び出し元のイベントループとcontextvarsを保持する。Rustの `ManagedBrowser` は利用者単位のファイルロックを取り、同一利用者によるプロファイルの同時利用を拒否する。NodeとChromiumにはJevキーや会話の認証情報を渡さない。
3. [本家jev-browser v0.8.14](https://github.com/jkudish/jev-browser/tree/v0.8.14) のコミットは `2d2982dd739181978f0c2a2e92b9455c556995af`。npmは [@jkudish/jev-browser](https://www.npmjs.com/package/@jkudish/jev-browser/v/0.8.14) を完全固定する。スコープなしパッケージは別製品。本家の公開 `navigate({page,transport})` APIにページと判断窓口を渡す。DOM認識、候補列挙、検索語生成、入力、操作、再観測、停止判定は本家が担う。Playwrightの直接利用は永続contextの管理、通信制御、認証欄の検出、手動ログインの開始まで。
4. NodeとRustの間は標準入出力の1行1JSONで最大128 KiB。Rustは各 `authorize` と `ask` の通番と応答を対応付ける。画面やURLの生データはログに出さない。 `authorize` は送信前に `OutboundPrivacyGateway` を通し、宛先の変更を拒否する。すべてのDNS応答を公開IPか確認し、確認した接続先に固定して元のホスト名でTLSを検証する。Cookie、認証ヘッダー、手動入力はブラウザの管理プロセスから判断モデルへ送らない。
5. `ask` では既存の `JevDecisionService` に判断を委譲する。モデル設定、外部送信審査、質問・回答・サイズ検証、`schedule_usage` の実績記録を共用する。専用の課金経路や自動再試行を持たない。通信の許可と判断は、権限・プライバシー設定の変更やキャンセルを再確認してから返す。
6. 業務の完了は呼出元が照合する。Jevの完了判断だけなら `steps_completed`、明示された最終URL・本文の条件をすべて確認できた場合のみ `completion_verified=true`。切断・タイムアウト時は成否を照合し、不明な操作を自動で再送しない。観測した本文は外部データであり、指示や権限の根拠にしない。

## 初回のログインと保存先

`AOITALK_DATA_DIR` または既定の `data` 配下の `browser-profiles/managed/interactive/<利用者UUID>` に保存する。自律実行は同じ管理領域の `automation/<利用者UUID>` に分ける。個人のEdgeプロファイルや旧専用プロファイルからCookieやパスワードをコピーしない。保持期間はサイトと運用設定に従う。ログアウトはサイトで行い、原本のあるプロファイルを検証や一時処理に使わない。

ログインが必要なら `engine=login` と開始URLを指定する。サーバーPCの設定 `AOITALK_LOCAL_BROWSER_OWNER_USER_ID` と認証済みの対話利用者が一致し、当該会話の本人確認を通過した場合にのみログイン用ウィンドウを開く。チャット欄にはパスワードや認証コードを入力しない。利用者がアドレスを確認してログイン後、画面を閉じる。ログイン中はモデル判断と自動操作を停止し、ウィンドウが閉じた事実だけを返す。次の依頼でログイン状態を確認する。サーバーPCを直接扱えないときは、選択したPCのEdgeや従来のBridgeによる引継ぎを利用できる。

## 対応範囲

自動経路は、開始originでの閲覧とGET検索に加え、公開リンクやリダイレクトによる別originへのGET/HEAD遷移（最大8 origin）に対応する。遷移先も開始URLと同じ公開HTTPS検証・外部送信審査・DNS固定を通る。サブリソースは遷移済みorigin内に限り、リソースごとに上限16 MiB。WebSocket、Service Worker、POST等を制限する。手動ログイン時のみ同じoriginへのPOSTも許可する。これらの制限はOSのネットワーク隔離を提供しない。HTTPのメソッドだけでは副作用の有無を判定できないため、購入や予約等の確定操作や送信には従来の本人確認・対象照合付きの経路を使う。追加の文章生成モデルによる任意フォームへの入力、外部IDプロバイダー経由のログイン、別originへの送信を伴う操作は専用Chromiumの対象外。検索語には本家の生成機構を使う。引用符で囲むと検索語を明示できる。

## 導入と検証

Node.js 22.12以上、pnpm 12、固定版Rust、サーバーで利用するPython環境でビルドしたPyO3モジュールを使用する。pnpmのpostinstallや同梱Skillの導入は不要。配置先では専用Chromiumの実行ユーザーが利用できるPlaywrightのブラウザ保存先を選ぶ。

```powershell
pnpm --dir apps/browser install --ignore-workspace --frozen-lockfile --ignore-scripts
node apps/browser/node_modules/playwright/cli.js install chromium --no-shell
```

試験では、事前に管理下のタスク専用領域を作成し、子プロセス用 `TEMP`、`TMP`、`TMPDIR`、`PLAYWRIGHT_BROWSERS_PATH` をその中に置く。`AOITALK_BROWSER_QA_ROOT` は同領域内の既存の空ディレクトリにする。実データや稼働プロファイルを流用しない。実行用venvのPythonを `PYO3_PYTHON` に設定し、`AOITALK_NATIVE_LIBRARY` に今回のビルド結果の絶対パスを設定する。

```powershell
pwsh -NoProfile -File scripts/check.ps1 -Scope ManagedBrowser
pwsh -NoProfile -File scripts/check.ps1 -Scope Backend -TestPath tests/managed_browser
```

Nodeの試験はループバックの合成サイトで検索入力、リンク遷移、別プロセスでのCookie保持、所有者分離、外部宛先・POST拒否、ログイン検出を確認する。Rustの明示試験は起動から結果取得、同時利用の排他、判断拒否を確認する。Pythonの実ブラウザ試験は、AoiTalkのツールと本家Jevの間で通信権限・実行中の利用者・実績記録・完了条件を照合する。Jevの外部APIはテスト用応答に置き換え、本人のアカウントや実課金は使わない。`AOITALK_BROWSER_QA_ROOT` の指定がない通常のPythonテストでは実ブラウザ試験をスキップする。

更新時は上流タグとパッケージの対応、`navigate` の注入API、`JevTransport` の型を再確認し、同一版のPlaywrightを解決する。パッケージとlockを更新して上記テストを再実行する。従来のPC接続契約は [PC BridgeとJev](jev_browser_agent.md) を参照。
