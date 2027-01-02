# Android の Gateway 接続

## 接続と復帰

配布アプリの接続画面で「接続先」から「Gateway」を選択する。既にログインしているときは「設定」の「Gateway の認証と連携」から操作できる。端末の連携と AoiTalk の本人認証を別々に扱う。設定中は元の接続を一時停止し、「元の接続を再開」で保存されたサーバー、署名、本人、権限、セッション版を再検査する。端末連携の更新だけでは AoiTalk の認証は成立しない。

1. 「Gateway 認証」でブラウザを開き、利用するサービスと端末の表示を確認して承認する。認可の受付は10分間有効。認可コードの寿命は120秒で、受信したアプリが直ちに交換する。
2. Android 12 以降でリンクの関連付けがない場合は「Android のリンク設定を開く」から「対応リンクを開く」を有効にし、一覧で `az-vnetspace.com` を選ぶ。設定項目の名称は端末によって異なる。アプリで自動的に端末設定を変更しない。既にブラウザに戻り先の案内が表示された場合は、アプリで「認証をやり直す」を選ぶ。認証結果の URL をコピー、送信、入力する必要はない。
3. 受信後に通信に失敗した場合は「認証を再試行」で同じ交換を再開する。受信前の「キャンセル」はブラウザで開始した要求だけを終了する。古い解除要求が残っている場合は「以前の連携解除を再試行」を使う。別の有効な連携は維持する。
4. 上書き更新や端末の再起動でも設定を維持する。更新や復旧のためにデータを消去しない。配布は[配布規約](mobile-auto-update-standard.md)に従う。

[Android のリンク検証手順](https://developer.android.com/training/app-links/verify-applinks)に従い、公開された Digital Asset Links、OS による自動検証、利用者の手動選択、ブラウザからの実際の復帰を独立して検査する。利用者が選択した状態（`DOMAIN_STATE_SELECTED`）は自動認証（`DOMAIN_STATE_VERIFIED`）の成功件数に含めない。

## 認証と保存

- 公開先は `https://az-vnetspace.com/at`、クライアントは `aoitalk-android` 固定。復帰は `https://az-vnetspace.com/.gateway/mobile/callback/aoitalk` の HTTPS だけに限定する。旧 `aoitalk:` は通常の読み取り用画面遷移でのみ使う。申請ごとに state、PKCE S256、交換要求 ID を作る。
- [Portal](../apps/mobile/app/src/main/java/com/aoitalk/mobile/Portal.kt) は発行元、state、リダイレクト先、フラグメントの項目と重複を検査する。承認の code と拒否の access_denied を区別する。不正な応答で進行中の申請を取り消さない。Intent の URL 自体は処理時に取り除き、ログ、画面遷移、アプリ設定に保存しない。再開用の最小データを Android Keystore の鍵で暗号化して SQLite に保存する。
- 85 の受付結果の保持期間は300秒。応答を失った場合は当初の要求 ID を使い、処理の制限時間30秒を含めても保持期間に収まる場合だけ交換または更新を再試行する。開始時刻が不明、時計の逆行、期限外の場合は認証をやり直す。確定拒否は対象操作だけを終了する。送信時と現在の資格が一致し、Gateway から `401` と `X-AZV-Gateway-Error: invalid_token` を受けたときは、そのアクセストークンだけを失効させ、保存済みの更新資格で自動更新を試みる。更新資格自体が確定拒否（`invalid_grant`）された場合や期限切れの場合だけ、その端末資格を再認証待ちとする。アプリの JWT と Gateway の資格を相互に転用しない。
- [旧版の復旧](../apps/mobile/app/src/main/java/com/aoitalk/mobile/GatewayMigration.kt) では、署名付きの上書き更新、移行対象の本人とサーバーの署名、旧 SDK の保存先・発行元・サービス・アプリ・復帰先の一致を検査する。アクセスの期限切れと更新資格の期限切れを分け、利用できないアクセストークンは移さない。旧版の未完了の更新・交換の ID と元の申請時刻を保持する。未達の解除はログアウトしていても引き継ぎ、古いログイン状態を復活させない。既存の新しい接続を旧版の内容で上書きしない。
- 同梱している旧 SDK と Expo の SecureStore、WebSocket、multipart の実装は旧形式の参照元。Android の実装と QA は `apps/mobile` を対象とする。形式仕様の範囲と前提は[対応表](../specs/README.md)を参照する。

## 通信経路

[NetworkRules](../apps/mobile/app/src/main/java/com/aoitalk/mobile/NetworkRoutes.kt) が Wi-Fi とインターネットの経路を選ぶ。Wi-Fi 名が一致した場合だけ LAN を候補にする。インターネット経路に Gateway が選ばれている場合、直接接続 URL へ自動的に迂回しない。初めて利用する別名では、保存済みの基本接続先と同じ署名鍵を使ったサーバー証明を、アプリの資格情報を送る前に検証する。切替可能なのは読み取り専用の証明要求で、更新要求、添付の送信、結果不明の削除を別経路へ再送しない。

[Session](../apps/mobile/app/src/main/java/com/aoitalk/mobile/Session.kt) と [AuthenticatedClient](../apps/mobile/app/src/main/java/com/aoitalk/mobile/AuthenticatedClient.kt) が HTTP、WebSocket、保護されたメディア、multipart に共通の認証境界を提供する。Gateway のヘッダーを付ける先は所定の HTTPS origin と `/at/` 配下だけ。送信直前にネットワークと本人を再確認し、対象が変わったら通信を中止する。未送信原稿は保持し、認証付きリダイレクトと暗黙の再送を禁止する。URL のクエリに JWT や端末の資格情報を載せない。

## サーバーの起動・停止

自宅PCの AoiTalk を Mobile から起動・停止する経路と、停止後にアプリの通信を止める扱いは [モバイルから自宅PCの AoiTalk を起動・停止する](mobile_server_power.md) を参照します。
