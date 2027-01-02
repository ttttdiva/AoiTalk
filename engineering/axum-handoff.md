# Web セッションと外部サービスへの認証引き継ぎ

## 入口

HTTP の境界は [Axum の署名検査](../apps/server/src/handoff.rs)。API と Web の受信ポートで同じ検査を行い、検証した経路と元の URI だけをアプリケーションのリクエストスコープへ渡す。Gateway 85 の `browserHandoffProof` と同じ署名形式を保つ。検証前のヘッダー値や `Host` では利用者や送信元の権限を決めない。

- ブラウザー引き継ぎの公開パスは `/at/api/auth/handoff/` 配下。署名はメソッド、経路、時刻、パスとクエリを結び付ける。時差の許容範囲は前後 30 秒。Gateway と同じくクエリの順番と同一キーの反復を保ち、`_rsc` だけを除外して URLSearchParams 形式で比較する。
- 署名の欠損や重複、不正な送信元、目的と一致しない署名は拒否する。専用の引き継ぎ経路で電子署名のない要求をローカル認証に切り替えない。通常のローカルログインは有効な Web 入口で行う。
- 署名済みの受け取り側では、ログイン・パスワード再設定画面を表示しない。本人の有効な Web セッションがある場合に限り HTML を配信する。資格情報の無い最初の HTML ナビゲーションのみ `start` へ転送する。事前取得、WebSocket、非表示の部品取得、無効または曖昧な資格情報は転送しない。

## 本人操作

パスワード照合、ログイン制限、AD の認証元の選択、監査は [共通認証処理](../src/api/routes/auth_routes.py) が所有する。通常の JSON ログインと `POST /api/auth/login-form` は同じ処理を一度だけ呼ぶ。フォームの入力を理由に二つ目の認証経路へ自動送信しない。

[対話セッション](../src/security/handoff/interactive.py) は、認証成功後にサーバーが Web の受信経路を確認し、同一オリジンの Fetch Metadata と Origin を照合して発行する。署名済み Gateway 経路は送信元サイトのみを許可する。ローカルは実際のループバックリスナー、構成された公開 HTTPS オリジン、Caddy の公開・ブートストラップ用 HTTPS を認識する。Enterprise は `AOITALK_PUBLIC_HOST`、`AOITALK_HTTPS_PORT`、`AOITALK_BOOTSTRAP_HTTPS_PORT` を配信設定と一致させる。追加の HTTPS オリジンは許可したアプリケーション設定で指定する。ブラウザー向けヘッダーやオリジンだけではパスワード確認も本人確認も成立しない。

署名済み Web Cookie は既存の `AOITALK_SESSION_COOKIE_NAME`、`NEXTAUTH_SECRET`、利用者 UUID、セッション世代、初期パスワード変更フラグと有効期限を維持する。Cookie のパスは受信した公開マウントに合わせ、同名の旧パスと別経路の Cookie は個別の Set-Cookie で失効させる。認証が必要な端末への別ユーザーの上書きを防ぐ。

個人台帳、下書き、期限、健康・経歴などの本人専用 API では専用 Cookie だけから本人を再確認し、OpenAI 利用枠の確認記録にはさらに現在の管理者権限を要求する。内部転送マーカーや代理の ID は権限を付与しない。明示的な Authorization、長期 API トークン、通常 API 用の時刻署名 Cookie、Agent・サービス主体ではこの確認を通過できない。個人財務の Native クライアントは従来の専用アクセス JWT 検証を別途維持する。

## 引き継ぎの確定

[認可コードの外部契約](auth-handoff-client-contract.md) と [登録と署名の共有規則](../src/services/remote_consumer_auth.py) に従う。ブラウザーからの認可とバックエンド間の交換を分離する。Gateway の署名検証だけでログイン済みとは判断しない。

| パスの末尾 | 認証と結果 |
| --- | --- |
| `start` | 受け取り側の署名と画面遷移先を検査し、状態ごとにホスト専用の短期 Cookie を発行する。既存の正当なセッションがあれば登録を省く。 |
| `authorize` | 送信元の署名・現在の本人セッションを照合し、引き継ぎ先を固定した一度限りのコードを生成する。 |
| `callback` | 受け取り側の署名、状態、コード、ブラウザー固有の値、PKCE、本人と世代を検査し、元のセッションの残存期限を上限に Web Cookie を発行する。 |
| `requests` | 登録クライアントの Basic 認証、正確な callback URL と audience、PKCE S256 を確認し、短命な認可 URL を返す。 |
| `client-authorize` | 送信元の署名と Web セッションを要求する。登録済みの callback だけにコードと元の状態を返す。 |
| `exchange` | Basic 認証、PKCE、状態、登録の一致と現在の利用者を確認し、最大 60 秒間の本人識別結果だけを返す。 |
| `consumer-exchange`・`consumer-renew` | 明示登録された 73・86 だけに用途別に署名した短期券を発行する。更新証明を利用券や Web Cookie としては受け付けない。 |
| `registry-status` | 管理者ブラウザーだけが設定の有無と有効登録数を読める。登録の内容や認証材料は返さない。 |

[保存処理](../src/security/handoff/store.py) は既存の `auth_handoff_transactions`、`auth_handoff_client_transactions`、`auth_handoff_rate_limits` を使用する。交換・認可では引き継ぎ行と利用者行をこの順でロックし、待機後に有効期限と世代を再確認する。検査に失敗した場合はコードを消費しない。成功時だけ同じトランザクションで確定する。クライアント登録の取消・変更も交換時に再検査する。匿名の失敗回数は認証前の任意の ID で分割できない。秘密、入力本文、署名、コード、Cookie をログに含めない。

## 検証

- `cargo test --locked -p aoitalk-server --lib handoff::` で Gateway 85 と共有する HMAC ベクトル、重複ヘッダー、元の URI とメソッド、署名期限、経路別の拒否を確認する。
- `pwsh -NoProfile -File scripts/check.ps1 -Scope Backend -TestPath tests/handoff` で合成データを用いる。実リスナー検証にはビルド済みの `AOITALK_NATIVE_LIBRARY` または `AOITALK_NATIVE_PROFILE` が必要。PostgreSQL 試験は Windows のテスト用一時領域に作る認証付きの専用クラスタだけを使う。外部の接続先・既存サービスや本番の資格情報は使用しない。
- [形式仕様](../specs/FormalSpecs/AuthHandoff.lean) の `freshOnly`、`deniedPreserves`、`atMostOnce`、`revocation`、`reachable` が認可後の期限上限、失敗時の保持、単回消費、世代失効、成功可能性を表す。証明は同一行の更新の直列化、ロック後の時計、照合済み認証情報を前提にする。暗号処理、DB ロックの現動作と通信は [隔離試験](../tests/handoff/test_transactions.py) と [認証の回帰試験](../tests/handoff/test_interactive.py) で別に確認する。
