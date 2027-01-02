# 知人連絡帳と EventMonitor 名簿

## 知人連絡帳

Personal Docs で人物ページを作り、`Contact` を付ける。呼び名はページタイトル、関係や知り合った経緯はフィールドに保存する。`ContactAccount` と `ContactInteraction` は人物ページへの参照を持つ。同じ人物に複数のアカウントや交流を登録できる。人物ページの参照一覧から関連する記録に移動できる。

人物ページの「共有画像」で画像、出典、共有日時、原文、メモを保存する。Chat に画像を添付して知人ページへの保存を頼む場合は、現在の個人 Chat で選んだ添付と保存先を指定する。複数の人物が候補になったときは名前を確認する。人物ページが共有した人を表し、保存を操作した利用者は記録者として保持する。

画像は既存のワークスペース配下に書き込み、同じライブラリ内の同じ元ハッシュと保存方針で実体を再利用する。共有の履歴は人物ごとに保持する。静止画は可逆 WebP の方が小さい場合に変換する。動画像、変換失敗、原本保持を選んだ画像は元形式で保存する。既存の添付は現在の保存形式を使う。

## EventMonitor と接続する

EventMonitor の名簿が初期化され、同じ PC で `python -m src.roster_cli request` の v1 契約を使えることを確認する。AoiTalk の設定には既存の EventMonitor チェックアウトへの絶対パスと、連携する Personal Docs 所有者の UUID を指定する。

```dotenv
EVENT_MONITOR_PATH=D:/Dev/48_EventMonitor
EVENT_MONITOR_ROSTER_ENABLED=true
AOITALK_EVENT_MONITOR_ROSTER_OWNER_USER_ID=<Personal Docs 所有者の UUID>
```

所有者の Docs で「活動アカウント名簿」を開き、表示名やハンドルで検索する。アカウント詳細から根拠とメモを確認し、出典付きメモを追加・訂正できる。名簿に保存する情報は公開活動についての情報に限る。個人的な記録は知人ページの本文や交流記録に保存する。

「Docs参照を開く」はライブラリ・接続先インスタンス・種別・外部 ID の組み合わせで同じノードを開く。公開名簿のフィールドは開くたびに EventMonitor から取得する。Chat は同じ認可と更新処理を利用し、名義変更やアカウントの紐付け・解除には既存の確認手順が適用される。

保存結果が未確定の場合は操作状態を確認し、必要な場合は同じ操作 ID と同じ内容で再送する。競合時は取得し直した値を確認して再編集する。EventMonitor v1 ではインスタンスを操作の直前に照合し、個々の更新時には EventMonitor が対象 ID と revision を検証する。

## 実装と検証

- 名簿は `src/services/event_monitor_roster.py`、`src/services/docs_event_monitor_roster.py`、`src/tools/event_monitor_roster.py` が担当する。
- 共有画像は `contact_media_assets` に実体・ハッシュ、`contact_media_shares` に人物・出典・共有日時・本文・記録者を保持する。マイグレーションは `20261201_contact_media`。通常の AoiTalk DB マイグレーションで適用される。
- 隔離した EventMonitor DB で、登録済みアカウントへの根拠付きメモの作成・訂正、同じ操作 ID の再送、競合、停止と復旧を確認した。隔離 PostgreSQL で画像のマイグレーション、重複排除、別人への共有記録、権限を確認した。
- 対象テストは `tests/test_event_monitor_roster.py`、`tests/test_docs_event_monitor_roster.py`、`tests/test_event_monitor_roster_chat.py`、`tests/test_contact_media.py`、`tests/test_contact_media_chat.py`。クライアントの対象テストは `docs-roster.test.tsx`、`contact-media-panel.test.tsx`、`roster-api.test.ts`、`contact-media-api.test.ts`。
- 本番環境での接続設定と DB 更新、Android 実機確認、Event-AutoPin 側のイベント投稿先読みは後続の作業となる。
