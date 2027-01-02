# モバイルから自宅PCの AoiTalk を起動・停止する

Mobile の「設定 → PCサーバーの起動・停止」（ログイン画面からも開けます）で、自宅PCの
AoiTalk の状態確認・起動・停止ができます。PC の電源は操作しません。Enterprise profile では
自宅LANの登録と受け口を提供しません。

## 経路

| 経路 | 状態確認・起動 | 停止 | 認証 |
| --- | --- | --- | --- |
| 自宅LAN | PC で常駐する電源エージェント（既定 `:6197`） | 同じエージェント | 登録した鍵の署名 |
| 外部回線 | 公開ポータルの `/at/.gateway/mobile/runtime`（85_CaddyGateway） | 稼働中の AoiTalk の `/api/admin/shutdown` | 状態確認と起動はポータル認証。停止は加えて管理者ログイン |

画面の経路は「自動」「自宅LAN」「外部回線」から選びます。自動はモバイル回線以外で自宅LANの
登録があれば自宅LANを読み、届かなければ外部回線を使います。起動と停止の依頼は選んだ経路へ
1 回だけ送り、失敗や通信断で別の経路へ送り直しません。状態確認は何も起動しません。

## PC の設定（自宅LAN、初回だけ）

```powershell
powershell -ExecutionPolicy Bypass -File scripts\Register-AoiTalkPowerAgent.ps1
```

- `data\power_control\` に設定（`config.json`）と鍵（`pairing-key`）を作り、ログオン時の常駐
  タスク「41_AoiTalk - Power Agent」を登録して開始します。解除は `-Unregister`。
- 受信を許可するファイアウォール規則（同じサブネットの TCP 6197）は管理者で実行したときだけ
  追加します。管理者でない場合は表示されるコマンドを一度実行します。
- IP を自動判定できない場合は `-LanHost 192.168.x.x` を指定します。
- 状態の確認は `venv\Scripts\python.exe scripts\aoitalk_power_agent.py --check`、
  ログは `logs\power_agent.log` です。

登録後、AoiTalk の稼働中に管理者のモバイルでこの画面を開くと、接続先と鍵を自動で受け取ります
（`GET /api/power/lan-control`）。接続先は画面で直せます。鍵は端末の SecureStore に、登録元の
サーバーと結び付けて保存します。

起動は 85 の Supervisor（`http://127.0.0.1:6044/at/.gateway/mobile/runtime`）へ依頼するため、
PC の Gateway（Caddy と Supervisor）が起動している必要があります。Gateway を使わない構成では
`config.json` の `start_mode: "command"` と `start_command` に固定の起動コマンドを指定します。

## 自宅LANの受け口

| 操作 | 意味 |
| --- | --- |
| `GET /power/v1/status` | 状態の読取 |
| `POST /power/v1/start` | 停止中だけ起動する。起動中・稼働中は何もしない。応答しないプロセスがポートを使っていれば 409 `port_in_use` |
| `POST /power/v1/stop` | 本体へ正常終了を依頼する。受付は 202。処理中は 409 `operation_busy` と理由 |

- 宅内（プライベート・リンクローカル）の送信元だけを受け付け、ブラウザの要求（`Origin` /
  `Sec-Fetch-Site`）は拒否します。
- 要求は `X-AoiTalk-Power-Time` / `-Nonce` / `-Signature`（HMAC-SHA256）で署名し、時刻のずれは
  120 秒まで、nonce の再利用は拒否します。応答も署名し、Mobile は署名の無い成功応答を信用しません。
  計算は `src/power_control/protocol.py` と `mobile/src/lib/server-power/signature.ts` で一致させます。
- エージェントは本体へ `POST /api/power/local-stop` を送ります。この受け口は PC 内の直接接続と
  同じ鍵の署名を要求し、判定は `/api/admin/shutdown` と同じ正常終了ゲートです。強制終了はしません。

## 停止の確認と停止ホールド

停止の受付（202 や受理の応答）は完了ではありません。Mobile は停止を確認できるまで状態を読み戻し
ます（外部回線は受付の 30 秒後から。上限 180 秒）。

公開経路は AoiTalk 宛ての要求をすべて起動のきっかけにします。このため Mobile から停止すると
「停止ホールド」を立て、このアプリの API・同期・再接続・起動待ちを送らず、オフラインと同じに
扱います（未送信の変更は端末に残ります）。次のいずれかで解除します。

- この画面の「起動」、または「接続を再開」
- ログイン、接続先の確認、接続先サーバーの変更
- 停止の確認後に、読取専用の状態確認（前面化時と 60 秒ごと）で別の経路からの起動を確認した

停止できなかった場合（処理中・権限なし・時間切れで稼働中）はホールドを解除します。

## 制限

- このホールドは操作した端末だけに効きます。公開 URL を開いたままのブラウザや別の端末の要求は、
  停止後の AoiTalk を起動し直します。
- 停止より前に認証ヘッダーを受け取って続いている画像・音声の読み込みは、ホールドの対象外です。
- 85 の Supervisor は、終了途中（FastAPI と Next.js の片方だけが応答する状態）を状態確認で読むと
  `failed: port_conflict` を保持し、全部終了した後もそのまま返すことがあります。外部回線ではこの
  場合に停止の完了を確認できず、ホールドを保ったまま案内を表示します。次の「起動」で Gateway が
  再確認して回復します。自宅LANのエージェントはポートを直接確認するため影響を受けません。
- 停止は処理中の会話・中断できないエージェント処理・GPU の利用中は拒否されます。起動方法が正常
  終了に対応しない AoiTalk は `shutdown_unavailable` になります。
