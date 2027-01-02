# 提供元・経路別の料金照合

確認日 2026-12-16 JST。金額は特記以外 USD / 100万トークン、税別の標準オンライン推論。表の順は **通常入力 / キャッシュ読取 / 書込 / 出力**。思考が出力に含まれるプロトコルでは再加算しない。別報告の Gemini thoughts は出力単価で一度だけ加える。記号「?」は独立単価未確認または非対応を表し、0への変換を禁止する。日時を特定できない現行表の新規規則には照合開始時刻（2026-12-15 15:30 UTC）以降のみを割り当てた。これは提供元の改定日時を示さない。

機械読取用の規則は [料金カタログ](../config/pricing_catalog.json)。同じ名前でも販売元と契約を分ける。販売元報告額、定価による見積り、実際に無料枠・付与額で相殺された金額、カード請求は独立。契約内のモデルに同名のAPI単価を適用しない。ローカルDBの料金検算はリポジトリ直下から `venv\Scripts\python.exe -B scripts/audit_provider_prices.py`。読取専用トランザクションで公開モデル名と集計だけを出す。過去の見積りや証跡、実額、残高は変更しない。

## Google

[Gemini Developer API 標準料金表](https://ai.google.dev/gemini-api/docs/pricing) と [廃止・自動転送表](https://ai.google.dev/gemini-api/docs/deprecations) を使用。Vertex / [Google Cloud の料金](https://cloud.google.com/model-garden/pricing)、Batch、Flex、Priority、Google AI プランを混ぜない。

|モデル|入力 / 読取 / 書込 / 出力|適用条件・照合差分|
|---|---|---|
|[gemini-4-neon](https://blog.google/innovation-and-ai/models-and-research/gemini-models/introducing-gemini-4-neon/)|3 / 0.15 / 非対応 / 15|2026-11-18発表と一致。暗黙キャッシュのみ。無料Tierなし。思考、ツール定義・内部指示を含む。1Mはコンテキスト長で料金閾値ではない|
|[gemini-4-hydrogen](https://ai.google.dev/gemini-api/docs/pricing#gemini-4-hydrogen)|1.50 / 0.075 / 非対応 / 7.50|暗黙のみ。既存単価一致。2026-11-12発表。既存規則開始前への遡及なし|
|gemini-4-argon|4 / 0.20 / 非対応 / 20|現行表と一致。旧2 / 0.10 / ? / 10は適用開始未確認のまま履歴限定|
|[gemini-3.6-flash](https://aistudio.google.com/docs/models/gemini-3.6-flash)、gemini-3.8-flash|0.75 / 0.075 / ? / 3.75|2026-12-31まで。2027-01-01から1.50 / 0.15 / ? / 7.50。保管は0.50→1.00/MTok時。3.6を追加。[7月発表](https://blog.google/innovation-and-ai/models-and-research/gemini-models/gemini-3-6-flash-3-5-flash-lite-3-5-flash-cyber/)の3.6通常価格と割引開始の境界は未確認|
|gemini-3.5-flash-lite|0.30 / 0.03 / ? / 2.50|テキスト・画像・動画・音声。保管1/MTok時|
|gemini-3.1-flash-lite|0.25 / 0.025 / ? / 1.50|音声の入力 / 読取は0.50 / 0.05。保管1/MTok時|
|gemini-3-flash-preview|0.50 / 0.05 / ? / 3|音声は1 / 0.10。保管1/MTok時|
|gemini-3.1-pro-preview|2 / 0.20 / ? / 12|入力200,000超は4 / 0.40 / ? / 18。保管4.50/MTok時|
|[gemini-2.5-flash](https://developers.googleblog.com/en/gemini-2-5-thinking-model-updates/)|0.30 / ? / ? / 2.50|旧モデル。保存済み読取0.03の当時の適用条件は完全照合できず。2026-12-01から3.5 Flash-Liteへ|
|gemini-2.5-flash-lite|0.10 / 0.01 / ? / 0.40|音声は0.30 / 0.03。保管1/MTok時|
|[gemini-2.5-pro](https://ai.google.dev/gemini-api/docs/changelog)|旧料金未確認|2026-12-01から3.8 Flashへ転送。旧200k境界は履歴限定。3.5 Flashも現在3.6 Flashへ転送|
|gemini-3-pro-image-preview / gemini-3-pro-image|2 / ? / ? / 12（思考・テキスト）|画像出力120。1K/2Kは1,120トークン、4Kは2,000。過去の画像別照合は保存。プレビュー別名の一致は未確認|
|gemini-3.8-flash-tts / gemini-3.8-flash-lite-tts|0.50 / ? / ? / 9 または6|テキスト入力・音声出力。2027-01-01から1 / 18 または12|
|gemma-4-31b-it / gemma-4-26b-a4b-it|Gemma 4 無料Tier|有料Tierなし。無料専用キーで直接送信|

検索・Mapsはモデルごとに無料回数、課金単位が異なる。Neonの検索は共有無料分後14/1,000検索。明示キャッシュ保管は時間課金。未予約のホスト側ツール・メディアは拒否。料金不明の差分を思考と断定しない。

## OpenAI

[標準料金一覧](https://developers.openai.com/api/docs/pricing?latest-pricing-expanded=true&site_locale=en)・[変更履歴](https://developers.openai.com/api/docs/changelog)・[キャッシュ仕様](https://developers.openai.com/api/docs/guides/prompt-caching)・[推論仕様](https://developers.openai.com/api/docs/guides/reasoning)。5.6以降の書込は既定30分 / 12時間。長文対象では入力272,000超で全体の入力・キャッシュ2倍、出力1.5倍。推論は出力内数。Fast、Batch、地域指定などは標準外。

|モデル|入力 / 読取 / 書込 / 出力|差分|
|---|---|---|
|[gpt-5.6-luna](https://developers.openai.com/api/docs/models/gpt-5.6-luna)|0.20 / 0.02 / 0.25・0.50 / 1.20|長文対象。2026-07-30から80%減。旧1 / 0.10 / 1.25 / 6を終了|
|[gpt-5.6-terra](https://developers.openai.com/api/docs/models/gpt-5.6-terra)|2 / 0.20 / 2.50・5 / 12|長文対象。2026-07-30から20%減。旧2.50 / 0.25 / 3.125 / 15を終了|
|[gpt-5.6-sol](https://developers.openai.com/api/docs/models/gpt-5.6-sol)（既存別名 gpt-5.6）|5 / 0.50 / 6.25・12.50 / 30|長文対象。2026-08-21から[旧公式表の11月30日切替](https://developers.openai.com/api/docs/pricing?context-length=long)まで4 / 0.40 / 5・10 / 20。切替日付近は検算から除外|
|[gpt-6.1-sol](https://developers.openai.com/api/docs/models/gpt-6.1-sol)|2 / 0.10 / 2.50・5 / 10|長文対象。無料枠への追加なし|
|[gpt-5.5](https://developers.openai.com/api/docs/models/gpt-5.5)・gpt-5.5-2026-04-23|5 / 0.50 / ? / 30|長文はセッション単位。スナップショットを登録|
|gpt-5.5-pro|30 / ? / ? / 180|読取30という仮定を削除|
|gpt-5.4・[gpt-5.4-mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini)・[gpt-5.4-nano](https://developers.openai.com/api/docs/models/gpt-5.4-nano)|2.50 / 0.25 / ? / 15、0.75 / 0.075 / ? / 4.50、0.20 / 0.02 / ? / 1.25|nano の gpt-5.4-nano-2026-03-17 を登録|
|[gpt-5-mini](https://developers.openai.com/api/docs/models/gpt-5-mini)・[gpt-4.1](https://developers.openai.com/api/docs/models/gpt-4.1)|0.25 / 0.025 / ? / 2、2 / 0.50 / ? / 8|現行単価一致|
|[gpt-4o](https://developers.openai.com/api/docs/models/gpt-4o)・[gpt-4o-mini](https://developers.openai.com/api/docs/models/gpt-4o-mini)・[o4-mini](https://developers.openai.com/api/docs/models/o4-mini)|2.50 / 1.25 / ? / 10、0.15 / 0.075 / ? / 0.60、1.10 / 0.275 / ? / 4.40|gpt-4o-mini-2024-07-18 を登録|
|gpt-realtime-2.1 / [2](https://developers.openai.com/api/docs/models/gpt-realtime-2) / [1.5](https://developers.openai.com/api/docs/models/gpt-realtime-1.5)|音声32 / 0.40 / ? / 64|テキスト4 / 0.40 / ? / 24（1.5出力16）、画像5 / 0.50。予算確保時はキャッシュ割引を無視|
|gpt-realtime-2.1-mini|音声10 / 0.30 / ? / 20|旧32/64を修正。テキスト0.60 / 0.06 / ? / 2.40、画像0.80 / 0.08|

Web検索10/1,000回＋検索文の入力。非推論Previewは25/1,000回。ファイル検索2.50/1,000回、ストレージ0.10/GB日（最初の1GBを除く）。コンテナは1GBで0.03/20分から。Realtimeの単一レートは音声のみ。混合メディアの決済推定には使用しない。台帳の gpt-fixture と synthetic は公表されたモデルとして確認できず、外部照会対象から除外。

## その他の販売元

条件付き無料の行には、無料枠外での公開定価を併記した。照合日は上記共通。発効日の記載がない行は現行表のみ確認。モデル名の大文字小文字以外は上流・別経路の料金に代替しない。

|公式資料・モデル|入力 / 読取 / 書込 / 出力|条件と差分|
|---|---|---|
|[Anthropic Claude Fable 5.2](https://www.anthropic.com/claude/fable) claude-fable-5-2|8 / 0.20 / 10・16 / 40|2026-11-09発表。未登録から追加。標準global・5分/1時間。Fast・地域限定は別|
|[claude-opus-5-6 / claude-sonnet-5-6](https://platform.claude.com/docs/en/about-claude/pricing)|4 / 0.20 / 5・8 / 20、2 / 0.10 / 2.50・4 / 10|追加。上記3モデルとも1Mまで長文加算なし。[思考](https://platform.claude.com/docs/en/build-with-claude/extended-thinking)は出力。検索10/1,000件＋トークン。US指定1.1倍|
|[DeepSeek](https://api-docs.deepseek.com/quick_start/pricing) deepseek-flash|0.15 / 0.003 / ? / 0.60、ピーク0.30 / 0.006 / ? / 1.20|[12月14日版](https://api-docs.deepseek.com/updates/) V4.1-Flash-1214。旧deepseek-v4-flash・deepseek-v4-flash-vision-expも転送。旧固定料金は2026-08-16 16 UTCで終了。以降の不明期間は保留|
|同 deepseek-v4-pro|0.66 / 0.022 / ? / 1.98、ピーク1.32 / 0.044 / ? / 3.96|V4-Pro-0813。中国祝日を除くUTC月〜金01–04時、06–10時。対象時間に祝日不明なら未確定。検索・Fetch各0.75/1,000成功、OCR 0.225/1,000ページ|
|[DeepInfra V4 Flash](https://deepinfra.com/deepseek-ai/DeepSeek-V4-Flash)・[Pro](https://deepinfra.com/deepseek-ai/DeepSeek-V4-Pro)|0.09 / 0.018 / 0.1125・0.18 / 0.18、1.30 / 0.10 / ? / 2.60|deepseek-ai/DeepSeek-V4-Flash と deepseek-ai/DeepSeek-V4-Pro。Flash書込は5分・1時間。Priority/Flexは別|
|[deepseek-ai/DeepSeek-V4.1-Flash](https://deepinfra.com/deepseek-ai/DeepSeek-V4.1-Flash)|0.14 / 約0.004 / ? / 0.42|旧0.20 / 0.006 / ? / 0.60から30%割引。読取の表示精度と割引計算が合わず自動計上を保留。終了日未確認|
|[HiAPI](https://hiapi.ai/en/pricing) deepseek-v4.1-flash・deepseek-v4-flash|0.44 / 0.014 / 0.44 / 1.32、0.14 / 0.035 / ? / 0.28|書込5分・1時間同額。現行一致。過去キャンペーンの失効前の金額は未確認|
|[Moonshot Kimi K3](https://forum.moonshot.ai/t/kimi-k3-is-here-our-most-capable-model/480) kimi-k3|3 / 0.30 / ? / 15|[API標準](https://platform.moonshot.ai/docs/pricing/chat)・1M。Batchは60%。[検索とFetch](https://platform.kimi.ai/docs/pricing/websearch)は別課金で、既存の一律0.004/回は根拠未確認のため削除|
|[TypeSafe Jev](https://docs.typesafe.ai/models) jev-1.13.0・jev-1.14.0|0.042 / ? / ? / 0|[出力無料・前払・自動補充・請求書](https://help.typesafe.ai/articles/5187202169-how-much-does-jev-cost)。画像・テキスト。自己負担禁止時は送信停止。jev-latest・jev-preview の固定対応は未確認|
|[Groq GPT-OSS 120B](https://console.groq.com/docs/model/openai/gpt-oss-120b)・[20B](https://console.groq.com/docs/model/openai/gpt-oss-20b)|0.33 / 0.17 / ? / 0.71、0.17 / 0.09 / ? / 0.36|openai/gpt-oss-120b、openai/gpt-oss-20b。現行定価追加。無料アカウント限定|
|[Groq qwen/qwen3.8-27b](https://console.groq.com/docs/model/qwen/qwen3.8-27b)|0.80 / ? / ? / 4|現行追加。以前の発効日は未確認|
|[Cloudflare Workers AI](https://developers.cloudflare.com/workers-ai/platform/pricing/)|@cf/qwen/qwen3.8-27b 0.45 / ? / ? / 3.20、@cf/openai/gpt-oss-120b 0.35 / ? / ? / 0.75、@cf/openai/gpt-oss-20b 0.20 / ? / ? / 0.30|Qwenは12月14日以前の同額表も確認。無料分10,000 Neurons/日を共有。契約外の課金へ移行させない|
|同 @cf/zai-org/glm-4.7-flash、@cf/google/gemma-4-26b-a4b-it|0.06 / ? / ? / 0.40、0.10 / ? / ? / 0.30|上流の無料枠を適用しない。5モデル追加|
|[Z.AI](https://docs.z.ai/guides/overview/pricing) glm-4.7-flash|無料 / 無料 / 無料 / 無料|FlashXは別。glm-4.5-flashは現行無料表を確認できず許可対象から除外|
|[Cohere](https://cohere.com/pricing) [command-a-03-2025](https://docs.cohere.com/v2/docs/command-a)・[command-a-reasoning-08-2025](https://docs.cohere.com/v2/docs/command-a-reasoning)|2.50 / ? / ? / 10、後者の独立料金は未確認|Trialキーの条件内のみ。Production・商用には転用不可|
|[OVHcloud](https://www.ovhcloud.com/asia/public-cloud/prices/)|gpt-oss-120b 0.09/0.47、gpt-oss-20b 0.05/0.18、Qwen3.8-27B 0.47/3.19、Qwen3.5-397B-A17B 0.71/4.25、DeepSeek-V4.1-Flash-1017 0.31/1.25、Mistral-Small-3.2-24B-Instruct-2506 0.10/0.31|Asia表の通常入力/出力のみ。キャッシュ・地域通貨未確定。認証なし無料経路と分離|
|[Sakana Code](https://console.sakana.ai/pricing) fugu-max・sakana-namazu|v2.0 1 / 0.10 / ? / 4.50、v1.0 2 / 0.25 / ? / 6、Namazu v1.0 1.90 / 0.30 / ? / 6|Maxはv2.0が既定。思考は出力。検索・取得0.007/回、Namazuコード実行0.12/時。組込ツール付きでは内部の各呼出も計上。既存専用付与枠の予約上界2/6を維持|
|[Mistral](https://docs.mistral.ai/inference/pricing) deepseek-v4-1-flash-1017・zai-glm-5-3-flash・mistral-large-4-0|0.30 / 0.007 / ? / 1.20、0.15 / 0.03 / ? / 0.50、0.70 / 0.07 / ? / 2.10|[VibeとAPI契約](https://mistral.ai/pricing)は別枠。API定価は比較用。契約内・超過無効の利用に限定|
|[Grok 4.7](https://docs.grok.com/build/agents-window/models/grok-4-7)|2 / 0.50 / ? / 6、Fast 4 / 1 / ? / 12|500k別モデル4 / 1 / ? / 12。Grok Build・Botの定額枠はAPIと分離。[追加購入・自動補充](https://docs.grok.com/build/agents-window/help/account-and-billing/overages)は契約側の設定|

## ゲートウェイとアカウント契約

- [Vercel Gateway](https://vercel.com/docs/ai-gateway/pricing) は販売元の動的価格を送信時ごとに確認。無料側は [nvidia/nemotron-3.5-lightning-free](https://vercel.com/ai-gateway/models/nemotron-3.5-lightning-free)、[reflection/beam-contributor](https://vercel.com/ai-gateway/models/beam-contributor)、[recursive/flint-v1.1](https://vercel.com/ai-gateway/models/flint-v1.1)。提供条件とデータ利用に注意。
- 同付与枠は [zai/glm-4.7-flash](https://vercel.com/ai-gateway/models/glm-4.7-flash) 0.07 / 0.01 / ? / 0.40、[openai/gpt-oss-120b](https://vercel.com/ai-gateway/models/gpt-oss-120b) 0.10 / ? / ? / 0.50から、[alibaba/qwen3.7-flash](https://vercel.com/ai-gateway/models/qwen3.7-flash) 32kまで0.03 / 0.006 / 0.04 / 0.13から、[alibaba/qwen3-coder-next](https://vercel.com/ai-gateway/models/qwen3-coder-next) 0.50 / ? / ? / 1.20。最安値は予約上限に使わない。付与専用・購入なしの確認が必要。
- [OpenRouter](https://openrouter.ai/pricing) の [openrouter/free](https://openrouter.ai/openrouter/free) と [:free](https://openrouter.ai/docs/guides/routing/model-variants/free) はゼロ単価指定に限定。[deepseek/deepseek-v4.1-flash-1017](https://openrouter.ai/deepseek/deepseek-v4.1-flash-1017) は提供先別変動（表示例0.036 / 0.01 / ? / 0.50）。実績には報告額を優先。販売終了・転送後の別モデルの現行単価は使わない。
- [Kilo](https://kilo.ai/leaderboard/inference) の reflection/beam-contributor は無料、nvidia/nemotron-3.5-lightning:free は無料指定のみ。[BlockRun](https://blockrun.ai/docs/api-reference/models) の nvidia/nemotron-3.5-lightning は無料、nvidia/nemotron-3-super-120b は現行未確認。匿名経路に支払情報を添付しない。
- [NVIDIA NIM](https://build.nvidia.com/) は無料開発エンドポイントのみ。外部ホストの有料Serverless価格はNIMの単価ではない。個別の従量単価・無料枠の履歴は未確認。無料専用アカウントの明示確認なしでは停止。
- [OpenCode Go](https://opencode.ai/docs/go/) は月契約。Use balance 無効が前提。各モデルの定額内1M単価は未確認。[OpenCode Free](https://opencode.ai/docs/console/models/) は単価0のモデルだけを、提供元の一覧から自動で取る。通常版の単価を流用しない。
- [Codex CLI](https://developers.openai.com/codex/pricing)、[ChatGPT](https://openai.com/chatgpt/pricing/)、[Claude Code / Duet](https://claude.com/pricing)、[Antigravity](https://antigravity.google/pricing)、[Gemini Web](https://one.google.com/about/google-ai-plans/)、[Grok Bot](https://grok.com/plans)、[Sakana Web](https://chat.sakana.ai/) は契約枠の対象。契約内の1M単価と個別アカウントの超過設定は未確認。API料金と合算しない。
- [Muse](https://muse.ai/)、[Cue / Manus](https://manus.im/pricing)、[Pickle の Sheets 転送](https://developers.google.com/workspace/sheets/api/limits) と GPT dots はリモートの契約・連携。転送費と推論料を区別。実モデルの個別単価未確認。ローカルの Ollama、SGLang、OpenAI互換ローカルは端末内推論。API単価は非適用で、電力等の費用をゼロと断定しない。非公開モデル名・パスは外部検索しない。

## 経路ごとの公開モデルID対照表

既定の台帳と過去の利用記録の和集合。過去のみ・無効・転送済みも含む。別名の実モデルが記録にない場合は確定しない。定額内の単価・経由先別の旧単価が表にない場合は未確認。

- **anthropic**　`claude-fable-5-2`, `claude-opus-5-6`, `claude-sonnet-5-6`
- **antigravity**　`default`, `gemini-4-carbon-high`, `gemini-4-carbon-low`, `gemini-4-carbon-medium`, `gemini-helium-high`, `gemini-helium-low`, `gemini-helium-medium`, `gemini-4-neon-high`, `gemini-4-neon-low`, `gemini-4-neon-medium`
- **blockrun**　`nvidia/nemotron-3-super-120b`, `nvidia/nemotron-3.5-lightning`
- **claude_code**　`claude-fable-5-2`, `claude-opus-5-6`, `claude-sonnet-5`, `claude-sonnet-5-6`, `default`, `fable`, `haiku`, `opus`, `sonnet`
- **claude_duet**　`claude-duet`
- **cloudflare**　`@cf/google/gemma-4-26b-a4b-it`, `@cf/openai/gpt-oss-120b`, `@cf/openai/gpt-oss-20b`, `@cf/qwen/qwen3.8-27b`, `@cf/zai-org/glm-4.7-flash`
- **codex**　`gpt-5-codex`, `gpt-5.3-codex-spark`, `gpt-5.6-luna`, `gpt-5.6-sol`, `gpt-5.6-terra`, `gpt-6-astra`, `gpt-6-luna`, `gpt-6-sol`, `gpt-6.1-sol`, `gpt-6.1-terra`, `gpt-6.3-astra`
- **cohere**　`command-a-03-2025`, `command-a-reasoning-08-2025`
- **cue**　`cue`
- **deepinfra**　`deepseek-ai/DeepSeek-V4.1-Flash`, `deepseek-ai/DeepSeek-V4-Flash`
- **deepseek**　`deepseek-flash`, `deepseek-v4-flash`
- **gemini**　`gemini-2.5-flash`, `gemini-2.5-flash-lite`, `gemini-3-flash-preview`, `gemini-3-pro-image-preview`, `gemini-3.1-flash-lite`, `gemini-3.5-flash-lite`, `gemini-3.6-flash`, `gemini-3.8-flash`, `gemini-4-argon`, `gemini-4-hydrogen`, `gemini-4-neon`, `gemma-4-26b-a4b-it`, `gemma-4-31b-it`
- **gemini_web**　`gemini-helium-high`, `gemini-4-neon-high`
- **gpt_dots**　`gpt-dots`
- **grok**　`grok-4.7`
- **grok_bot**　`grok-bot`
- **groq**　`openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen/qwen3.8-27b`
- **hiapi**　`deepseek-v4-flash`, `deepseek-v4.1-flash`
- **kilo**　`nvidia/nemotron-3-ultra-550b-a55b:free`, `nvidia/nemotron-3.5-lightning:free`, `reflection/beam-contributor`
- **kimi**　`kimi-k3`
- **mistral**　`deepseek-v4-1-flash-1017`, `zai-glm-5-3-flash`
- **mistral_vibe**　`deepseek-v4-1-flash-1017`, `mistral-large-4-0`, `zai-glm-5-3-flash`
- **muse**　`muse-chat`
- **nvidia-nim**　`nvidia/nemotron-3-ultra-550b-a55b`, `z-ai/glm-5.3-flash`, `nvidia/nemotron-3.5-super-vl-120b-a12b`, `qwen/qwen4-35b-a3b`, `nvidia/nemotron-3.5-lightning-30b-a3b`
- **openai**　`gpt-4o-mini`, `gpt-5.4-nano`, `gpt-5.5`, `gpt-5.6-luna`, `gpt-5.6-sol`, `gpt-5.6-terra`, `gpt-6.1-sol`。日付別名は上表参照。
- **jev**　`jev-1.13.0`, `jev-1.14.0`
- **opencode-go**　`claude-haiku-5-5`, `deepseek-v4-pro`, `deepseek-v4.1-flash`, `glm-5.3`, `glm-5.3-flash`, `gpt-5.6-luna`, `gpt-6-luna`, `grok-4.7`, `hy3`, `hy4`, `kimi-k2.7-code`, `kimi-k3`, `kimi-k3.1-pro`, `longcat-2.5`, `mimo-v2.6-flash`, `mimo-v2.6-pro`, `minimax-m3`, `minimax-m3.1-flash`, `qwen3.7-plus`, `qwen3.8-flash`, `qwen3.8-max`, `qwen4-max`
- **opencode_free**　一覧は実行時に取得（`src/jobs/opencode_models.py`）
- **openrouter**　[apodex/apodex-1.1-mini:free](https://openrouter.ai/apodex/apodex-1.1-mini:free), [baidu/ernie-5.5-flash-preview:free](https://openrouter.ai/baidu/ernie-5.5-flash-preview:free), [cohere/north-mini-code:free](https://openrouter.ai/cohere/north-mini-code:free), [deepseek/deepseek-v4.1-flash-1017](https://openrouter.ai/deepseek/deepseek-v4.1-flash-1017), [dots-studio/dots-3-note-preview:free](https://openrouter.ai/dots-studio/dots-3-note-preview:free), [liquid/lfm-2.5-2.6b:free](https://openrouter.ai/liquid/lfm-2.5-2.6b:free), [liquid/lfm-3-1.7b:free](https://openrouter.ai/liquid/lfm-3-1.7b:free), [meta/muse-ember-1.1:free](https://openrouter.ai/meta/muse-ember-1.1:free), [nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free](https://openrouter.ai/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free), [nvidia/nemotron-3-ultra-550b-a55b:free](https://openrouter.ai/nvidia/nemotron-3-ultra-550b-a55b:free), [nvidia/nemotron-3.5-lightning:free](https://openrouter.ai/nvidia/nemotron-3.5-lightning:free), [nvidia/nemotron-3.5-super-vl:free](https://openrouter.ai/nvidia/nemotron-3.5-super-vl:free), [openrouter/free](https://openrouter.ai/openrouter/free), [particle-ai/particle-1:free](https://openrouter.ai/particle-ai/particle-1:free), [poolside/laguna-s-2.1:free](https://openrouter.ai/poolside/laguna-s-2.1:free), [poolside/laguna-xs-2.1:free](https://openrouter.ai/poolside/laguna-xs-2.1:free), [recursive/flint-v1.0:free](https://openrouter.ai/recursive/flint-v1.0:free), [recursive/flint-v1.1:free](https://openrouter.ai/recursive/flint-v1.1:free)
- **ovh**　`DeepSeek-V4.1-Flash-1017`, `Mistral-Small-3.2-24B-Instruct-2506`, `Qwen3.5-397B-A17B`, `Qwen3.8-27B`, `gpt-oss-120b`, `gpt-oss-20b`
- **pickle**　`pickle`
- **requesty**　`nvidia/nemotron-3-ultra-550b-a55b`
- **sakana_code**　`fugu-max`, `sakana-namazu`
- **sakana_web**　`fugu-max`, `sakana-namazu`
- **vercel-credits**　`alibaba/qwen3-coder-next`, `alibaba/qwen3.7-flash`, `openai/gpt-oss-120b`, `zai/glm-4.7-flash`
- **vercel-gateway**　`nvidia/nemotron-3.5-lightning-free`, `recursive/flint-v1.1`, `reflection/beam-contributor`
- **zai**　`glm-4.5-flash`, `glm-4.7-flash`

- **dola**　[Dola利用条件](https://www.dola.com/legal/terms/en)。dola-chat は Web の無料プランに含まれる通常チャット。内部モデル名・トークン単価は非公開のため推定しない。ワーク・有料機能を許可しない。
