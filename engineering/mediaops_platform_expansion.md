# MediaOps: FANZA / TikTok と調査の記録

## 追加された契約

既存 X / pixiv / DLsite / Patreon / YouTube / Instagram を維持し、FANZA と TikTok を共通の型・DB制約・OpenAPI・Web/Mobile生成型・Persona/Account/Research/Content/Operationsへ追加した。

- FANZA は fanza_release。売場（同人/商業）、販売者参照、商品パッケージ、サンプル、価格と通貨、AI利用区分を保存する。AI生成、一部AI利用、未確認を区別する
- TikTok は tiktok_video。単一動画、caption、cover、音源権利、AI表示、明示選択したprivacyを保存する。privacyの自動既定値を与えない
- どちらも実provider稼働を宣言しない。手動引継ぎの準備と外部の実行結果は別で、公開・販売開始をdraft payloadから主張できない
- FANZAのAI利用未確認、TikTokの音源権利未確認はContent readinessと既存Operations Kernelの双方で公開を止める。既存の人間承認・account/revision/hash・QA/権利検証を維持する

公式能力の根拠:
- https://support.dmm.co.jp/doujin/article/48426
- https://developers.tiktok.com/docs/en/content-sharing-guidelines
- https://developers.tiktok.com/docs/en/content-posting-api-get-started

## 調査の記録

調査は画面かAgentの道具で始めた時だけ記録する。定期実行は無い。検索snippetはsignalとして保存し、factへ自動昇格しない。

YouTubeの公開video IDだけは証拠URLに保持する。他のquery値・credential・trackingは破棄する。

## 適用と検証

migration: 20261005_0001（前版20261004_0001）。既存revisionの新媒体flagはfalseを維持する。新媒体を利用した記録があればdowngradeを拒否する。DBへ適用する際は正規Alembic経路を使い、Agent/Team等の業務データは正式API/UIで登録する。

主な検証:
- tests/test_media_fanza_tiktok.py
- tests/test_media_platform_expansion_migration.py
- tests/test_media_common_runtime.py
- frontend/src/components/operations/media/content-variant-panel.test.tsx

これらのfixture成功は、本番DB適用・Agent実登録・外部投稿・実モデル推論・収益の証明ではない。それぞれ別の実行証跡とreadbackで確認する。
