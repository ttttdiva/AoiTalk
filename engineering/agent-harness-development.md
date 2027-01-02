# AoiTalkのハーネスを追加・更新する

対象サービスの仕様と、実アカウントで利用できる経路・モデルを確認し、以下の型を選ぶ。最も近い既存実装にサービス固有の差分を加える。新しい基盤の設計から始めない。モデルや利用枠だけの変更は、その節から進める。

## API型

1. **使うもの**: `src/llm/manager.py` のクライアント生成と `src/jobs/executors/api_llm.py` の経路情報、`src/services/aoidots_relay.py` の送信処理。同じ通信形式なら既存クライアントを再利用し、独自形式なら近いクライアントの契約に合わせて変換する。
2. **埋める差分**: provider ID、接続先、認証、モデル指定、要求・応答形式、ストリーム、ツール呼び出し、使用量。同じAPI互換でも対応する項目を実レスポンスで確認する。
3. **つなぐ・確かめる**: 設定・モデル一覧を登録し、通常の会話は `src/services/session_llm_runtime.py`、窓口と仕事のチャットは `src/services/terrarium/` から既存の中継へ接続する。短い依頼と必要なツール往復で、実際の送信モデル・最終回答・使用量を確認する。

## CLI型

1. **使うもの**: `src/llm/cli_backends/base.py` の `CLIBackendBase` と `src/jobs/executors/cli_base.py` の `CLIExecutor`。最小構成の例は `src/llm/cli_backends/mistral_vibe.py` と `src/jobs/executors/mistral_vibe.py`。
2. **埋める差分**: `get_cli_command()`、`get_provider_name()`、必要な `parse_output()`、認証・環境変数、cwd、モデル・reasoning、入力方法、イベント・使用量・終了判定。対応する場合だけsession IDとresumeを接続する。
3. **つなぐ・確かめる**: backendを既存factoryとexecutorへ登録する。通常の利用入口から、指定モデル・作業先への反映、採用したツール経路（ネイティブ・MCP・AoiTalk）の実呼び出し、終了・キャンセルを確認する。再開を変更した場合は停止後も同じ会話を継続できるか試す。共通側に必要な変更があればその差分に絞る。

Codex では、モデルのコンテキスト長が不明なときに API 用の暫定値を自動圧縮の閾値に指定しない。圧縮後にも残る初期入力が閾値を超えると、ツールを呼ぶたびに再圧縮される。再開時は同じ試行・セッションで応答を観測した未変更の長い履歴だけを `read_job_context` から参照できるようにし、今回の指示・権限・提出先を必ず渡す。2026-12-16 に `src/jobs/executors/cli_base.py`、`native_job.py`、`job_catalog.py` と `tests/jobs/test_job_dispatch_inputs.py` で確認。

## ブラウザ・GUI型

1. **使うもの**: 近い画面操作は `src/services/gemini_web_transport.py` と `src/jobs/executors/gemini_web.py` を参考にする。同じ会話へ送信し、今回の完了回答を回収する形にできる場合は `src/services/remote_agent_channel.py` の `RemoteAgentChannel` と `src/jobs/executors/external_agent.py` の `ExternalAgentExecutor` を使う。接続例は `src/jobs/executors/cue.py` と `src/jobs/executors/pickle.py`。
2. **埋める差分**: URL・アプリ起動、ログイン確認、会話の選択・作成、モデル選択、入力・添付・送信、回答取得・完了判定。共通channelを使うなら `session/check_ready/send/receive/cancel` を対象サービスに対応させる。デスクトップ・Androidも同じ手順で操作手段を差し替える。
3. **つなぐ・確かめる**: 会話ID・turn ID等で今回の送信と回答を対応付け、短い依頼で確認する。入力の反復・古い回答・途中経過を最終回答として採用しない。送信結果が不明なら元の会話を照合してから復旧し、同じ依頼を二重送信しない。添付や復旧を変えた場合は実画面でも試す。

PC操作には対象サービスの既存ネイティブ機能・MCP・AoiTalkのツール経路を使う。HTTP疎通だけでMCP対応とせず、実際のツール呼び出しまで確認する。ファイルは依頼文に含めない短い値を添付し、受け手が読めたか照合する。

## モデル追加・利用枠変更

- **モデル**: `src/services/llm_model_catalog.py` で実際のモデルID・能力・reasoningを扱い、コンテキスト上限・出力上限・料金を対象実装と `config/pricing_catalog.json` に合わせる。動的に取れるモデル一覧を二重に固定しない。既存経路で呼べるモデル追加ではexecutorを増やさない。
- **既定モデルの置換**: 初期値の変更と保存済み設定の移行を分ける。`src/app_config_store.py` と `alembic/versions/` の既存手順を使い、明示選択された設定と共有枠の利用実績を保持する。
- **利用枠**: `src/services/provider_usage_adapters.py` で観測し、`src/services/free_team_service.py` の共有pool・予約・精算と `src/jobs/quota_status.py` へ接続する。API/CLI/Web、アカウント、モデル群の共有単位を確認し、不明値を残量ゼロや未使用に変換しない。無料・契約内・従量課金の区別は `src/services/model_roles_service.py` の `route_billing_class()` と `src/llm/route_billing.py` に合わせ、枠切れ時の停止・フォールバックも確認する。
- **リセット・エラー**: 周期・timezone・複数窓を確認し、`_next_window_end()` と `src/jobs/executors/failure.py` の `quota_evidence()` まで新時刻を通す。既存のUTC・時単位の前提を確認する。認証切れ・一時429・枯渇の分類は `src/services/provider_failure_metadata.py` を再利用する。

## モデル管理情報（用途・採否・履歴）

設定 →「採用・評価の記録」で、モデルごとに用途タグ・用途・状態（採用中／検証中／予備／不採用／削除済み／不明）・採否理由・導入日・最終評価日・性能の記録を残す。保存先は `agent_jobs.model_lifecycle`（`src/jobs/model_lifecycle.py`、API は `PATCH /api/settings` の `agent_jobs.model_lifecycle`）。経路の選出・スコアには影響しない。

- **導入時**: プロファイル追加・版の置換の作業で、新しい行に用途タグ・用途・導入日・状態「検証中」を記録する。持ち主固有の用途や採否をコードの既定値に入れない（公開版にも配布されるため）。
- **検証後**: 状態と採否理由、最終評価日を更新し、性能の記録には「実測」と「申告・過去記録」を分けて、測定条件と根拠（証跡のパス）を必ず添える。未計測の値は書かない。
- **削除・置換時**: 記録は消さず状態を「削除済み」にする。更新前の内容は自動で履歴に残る。重みを削除した版は `RETIRED_*_MODEL_IDS` 等で廃止IDとして残し、一覧に「削除済み（コード上で廃止）」として表示する。
- 一覧の「利用中」はサーバー設定から確認できる事実（ローカル既定・裏方のローカル経路・判定モデル）で、持ち主の採否判断とは別に扱う。

## モデル能力の受入評価

新規モデルの導入・版変更・推論設定変更では [モデル能力ベンチマーク](model-benchmarks.md) と benchmark-aoitalk-model Skill を参照する。既存モデルの一括試験は行わず、採用予定の用途のみを共通課題で評価する。実測結果の保存と台帳点の採用は分ける。

## 共通の仕上げ

- 登録は `src/jobs/harness_routes.py`・`src/jobs/executors/registry.py`、自動選択は `src/jobs/model_ledger.py` を追う。ハーネスは送受信・結果の正規化を担当し、次に何をするかは担当が決める。`src/jobs/executors/base.py` の実行・再開契約を保つ。
- [仕事のチャット](chat.md) では最初の入力に `AttemptInput.input_id` を渡す。途中で受け取れる時は `live`、最初の入力が相手の記録に入った時は `read` を通知する。`deliver` は途中の入力を渡し、`seen` は回の終了や再起動の後に番号で照合する。記録が確認できれば `read`、未達が確かなら `unread`、判断できなければ `unsure`。送信成功だけを根拠に既読にしない。
- 設定が表示されるだけで終わらせず、通常の会話・仕事のチャットの実リクエストへの反映を確認する。共有設定はWeb/Mobileも確認する。context/cacheを扱う場合は `src/aoidots/context_policy.py`・`src/aoidots/cache_policy.py` の適用範囲に合わせる。
- 近い実装の既存テストを使い、今回変えた差分を検証する。利用枠の境界はテストで再現する。実サービスで通した範囲と未確認の条件を分けて報告する。
- 新しい再利用可能な知見だけ、該当節か既存のサービス別文書へ短く戻す。確認日・根拠・関連コード/テストを添え、古いモデル名や料金を現在の仕様として固定しない。統合・push・片付けはルートの `AGENTS.md` に従う。


### チャットの処理中送信・待機解除（2027-01-01）

通常本文は Enter と右下の送信ボタンで同じ追加指示の経路を選ぶ。添付、参照指定、コマンドなど既存 API が受け取れない個別指定は理由を表示して通常待機を維持する。待機解除は空欄に本文と添付を戻し、別原稿があるときは自動送信しない復元待ちとして保持する。IME、Shift+Enter、既存送信検証は維持する。 処理中に実際の本文・添付が空なら、検索などの設定が残っていても停止を優先し、設定を消さない。

### 変更履歴　チャットの停止確認（2027-01-01）

停止後の追加待機が300秒で終わると、その後にワーカーが終了しても停止未確認の警告が残っていた。期限後は元の生成ハンドルの `worker_completed` に一度だけ通知を登録する。停止対象のフェンスを維持し、同じ会話・実行・ハンドルのまま保存済みの途中応答を確認した場合だけ `cancelled` に更新する。終了未確認は警告を維持し、終了後の保存失敗は生成中と区別する。タスクの終了、Run のキャンセル記録、モデルの常駐数やリース数から停止を推定しない。

### ローカルLLMの必須案件情報参照（2027-01-01）

`OpenAICompatibleLocalClient._chat_impl` は、必須の `list_project_information` が応答の
`tool_calls` にない場合、本文があると空応答の再試行も働かず、そのまま検証エラーを返していた。
必須指定と公開権限が有効なら、対象のスキーマだけで一度再要求する。再要求で別の操作や複数の操作を
受け付けず、通常のツール実行ループに結果を返し、実行監査で参照成功を確認する。
進捗レビューは既存の専用処理を使う。

回帰試験（Windows、作業ツリー直下から実行。空の `.runtime\owned\required1931\tmp` を
`TEMP`、`TMP`、`TMPDIR` に、作業ツリーを `PYTHONPATH` に指定）

```cmd
<aoitalk-repository-root>\venv\Scripts\python.exe -B scripts\pytest_owned_basetemp.py --basetemp "%CD%\.runtime\owned\required1931\tmp\pytest" -- tests/test_openai_compatible_local_engine.py::test_required_project_read_retries_once -q -p no:cacheprovider
```

### AoiDots API 利用枠と送信判定（2026-12-11）

- Gemini API の無料専用経路は、登録済みの無料モデルに専用キーで本依頼を直接送る。通常・プロモと同じキー、従量課金への切替、課金機能の利用を拒否する。送信前に残量・可用性・手動記録を照会せず、利用量は送信後に記録する。429 の扱いは [無料専用とプロモの区別](free_team_gemini_credit.md) に従う。プロモの残高確認と予約は維持する。
- Muse は認可と会話の対応をローカルで確認し、新規会話ではスレッドを作成してから本依頼を送る。週次残量、CLI の状態確認、送信前の履歴取得は実行条件にしない。送信後の照合には当該ターンの識別子を使用し、受理が不明な場合は再送しない。
- [販売元別の単価と発効条件](provider-pricing.md)を参照する。従量課金は既定で無効で、設定が無い時も無効のままにする。通常APIの paid 指定、専門チーム、Realtime上限、Jev前払残高だけでは自己負担を許可しない。料金カタログへの掲載は送信許可ではない。Grok Build は契約枠で利用し、追加の確認フラグは不要。DeepInfra・HiAPI・DeepSeek・Kimi の通常 API には `agent_jobs.provider_billing` の `paid` 許可が必要。無料限定の Job では使用しない。
- DeepInfra・HiAPI・DeepSeek は、有効かつ従量課金を許可した経路の残高を確認する。直近15分の実測で残高が尽きていれば枠切れとし、再測定で残高が戻れば自動で再開する。未取得や古い測定値は残高ゼロとみなさず、提供元が実際に返した拒否やクールタイムに従う。
- NVIDIA NIM は無料専用契約を明示確認する。Vercel の月間枠は送信時に公式応答で無料チームを確認する。キーの存在や接続成功だけでは判定しない。
- 契約型ハーネスの任意の利用枠観測は非同期に取得し、未取得を理由に送信を拒まない。既知の枯渇・認証・接続・同時実行の状態は引き続き扱う。
- OpenAI API / OpenRouter の無料専用経路の課金保護を維持する。終了済み HiAPI 無料キャンペーンは通常 API に混在させない。


## 暫定評価と休止中のモデル（2026-12-11）
未契約の OpenCode Go、Mistral Vibe、Mistral API と未採用の Kimi は、契約・認証が整った場合に限り、[経路とモデルの設定](aoidots_model_selection.md)に従って選出する。Go の一般選出は契約内の代表経路に限り、利用枠の観測を送信条件にしない。Mistral の契約枠は超過課金 OFF を事前に確認する。
ローカルは管理対象プロファイルの実モデル ID ごとに台帳行を作成する。休止中は表示・選出しないが設定は保持する。未準備のプロファイルは実行候補にしない。管理外の接続先は明示設定モデルの行で扱う。
暫定スコアは既存評価尺度を基準とした相対的な共通性能で、公開ベンチマークの正答率そのものではない。量子化・派生モデルは元系列やツール対応を参考に保守的に見積もり、実機での評価は別途行う。

比較資料: OpenCode Go の公式モデルカタログ（https://opencode.ai/docs/go/）、Qwen の公式モデルカード（https://huggingface.co/Qwen）、Google Gemma の公式モデルカード（https://huggingface.co/google）、Tencent の公式モデルカード（https://huggingface.co/tencent）。Go/Mistral の同じ基盤モデルでも接続経路の性能・ツール適性は実測までは暫定。


## 無料クラウド LLM の登録規約（確認日 2026-12-12）

起点は https://github.com/RitOnchain/awesome-free-ai-apis（`data/providers.json`・`data/models.json`）。OpenRouter・Gemini・Mistral・OpenAI の無料枠は既存の経路があるため重複登録しない。新しい独立ハーネスは作らず、すべて `api_llm`（OpenAI 互換）の provider として `src/llm/free_cloud_providers.py` に定義する。

- provider・エンドポイント・許可モデル・無料枠・登録手順は無料クラウド定義で管理する。一般選出の経路ID・集約モデル・採点根拠は `model_catalog_data` で管理する。Web の ID 一覧（`frontend/src/lib/free-cloud-providers.ts`）だけは手で合わせ、テストで一致を検査する。
- 無料専用は構造で守る: `FreeCloudTransport` が許可リスト外のモデル・自分のチャット URL 以外・支払いヘッダー（x402・wallet 等）を送らず、`api_route_allowed` は `billing: paid` や許可リスト外のモデルを通さない。提供元が「有料モデルを使え」と案内しても従わない。ウォレット・決済のコードは持たない。
- キーの無い経路は未接続と表示する。キー保存 → 実リクエスト 1 回の接続確認（`verify_provider`）→ 確認したキーの指紋を保存、の順を経るまで利用可能にしない。キーを変えると再確認が必要。キー原文は返却・ログ・証跡へ出さない（`*_api_key` は設定ストアで暗号化される）。接続確認で経路やモデルの設定は変更しない。Groq・Cloudflare・Cohere は課金に移れる契約・キー種別（Groq Developer 従量課金、Cloudflare 有料プラン、Cohere Production キー）があるため、無料契約の明示確認を接続確認前にも要求する。Vercel の単価ゼロ経路は送信時の価格検証を必須とする。明示的なOFF設定（`free_plan_disabled`）は尊重し、提供元の契約による課金可能性はUIに表示する。接続確認でも、利用者が指定した許可リスト外のモデルは送らない（`model_not_allowed`）。提供元が拒否したキーを本文に反映して返すことがあるため、無料クラウド経路の失敗ログは例外クラス・分類・HTTP ステータスだけを残し、例外本文とトレースバックは出さない。
- 同じモデルの経路を追加する場合は既存の集約モデルIDを参照する。未採点の新モデルは実行可能な予備に残す。性能点、標準単価、利用枠の扱いは [モデル選出契約](aoidots_model_selection.md) に従う。
- 要求したモデルと実際に応答したモデルを分ける: 差し替えが起きる提供元（BlockRun は混雑時に別の無料モデルで応答する）では、`requested_model`・`provider_response_model`・`model_substituted` を試行の証跡へ残し、差し替わった試行は指定モデルの実績（`score_observations`）に数えない。
- プロンプトが提供元の改善に使われうる無料枠（Kilo・BlockRun）は、リポジトリを送る workspace 作業の既定を無効にする。
- 実サービスに通した範囲と通していない範囲を分けて残す。2026-12-12 の確認: Kilo は匿名で HTTP 200・同一モデル・`tool_calls` 取得。BlockRun は `nvidia/nemotron-3-super-120b` で HTTP 200・同一モデル・`tool_calls` 取得（`tool_choice=auto`）、`nvidia/nemotron-3.5-lightning` で `tool_choice` 指定時に HTTP 200・同一モデル・`tool_calls` 取得（`tool_choice=auto` の短トークン要求では `length` で 0 件、混雑時は 429（Retry-After 30 秒）や Nemotron 3 Super 120B 等への差し替えあり）。OVH は匿名の上限に達して 429（`x-ratelimit-limit-year`・retry-after 約 20 日）となりチャットは再確認できなかった。429 を受けたら次の候補へ切り替える。キーが要るサービスは未確認。
- NVIDIA NIM の登録順は Nemotron 3 Ultra、GLM-5.3 Flash、Nemotron 3.5 Super VL、Qwen4 35B A3B、Nemotron 3.5 Lightning。2026-12-30 18:05〜18:20 の実測では、約1.4万〜2.8万トークンと道具1つで5モデルへ並列に各25回送り、約80秒で全125回成功した。回数の上限はモデルごとに混雑状況で変わる。全体に一律の回数制限は設けない。429 と枠切れは該当モデルだけを休ませ、同じアカウントの他モデルに切り替えられる。認証エラーは提供元単位で扱う。
- `free_cloud_failure` は DEGRADED と 404/410 を `unavailable` に分類し、`retry_after_seconds`（DEGRADED 10分・提供終了1時間）を付ける。NIM の無応答上限は5分。接続確認は先頭のモデルから試す。Job のネイティブツール利用の根拠（`free_cloud.native_job_models`）は接続確認では付けず、`scripts/verify_free_cloud_native_tools.py` でツール呼び出し → ツール結果 → 回答の往復を通したモデルだけを `--save` で記録する（根拠の無いモデルは文字のツール手順で動く）。実測と仕様は `src/llm/free_cloud_providers.py`・`src/jobs/executors/failure.py` と `tests/jobs/test_free_cloud_providers.py`・`tests/jobs/test_v2_route_hold.py`。

OpenCode Free は Go 契約と独立した[公式 CLI](https://opencode.ai/docs/cli/)で使う。

- モデルは固定しない。`src/jobs/opencode_models.py` が1時間ごとに OpenCode の提供中の一覧（`https://opencode.ai/zen/v1/models`）と `https://models.dev/api.json` を読み、提供中・単価0・廃止予定でない・ツール対応のモデルを台帳、チャット、設定に載せる。消えたモデルは外れる。読めない時は `data/agents/internal/opencode-free/models.json` の前回の一覧を使う。
- 点は、同じモデルが `DEFAULT_MODELS` にあればその点。無ければ `https://models.dev/models.json` の公開試験の結果を、採点済みモデルとの直線関係で換算する（上限79）。どちらも無ければ60で、簡単な作業から使う。設定で変えた点が優先する。
- OpenCode は、自分のツールを付けない無料モデルの要求を断り、`provider.free-limit`（429）と返す。ツールを禁止した設定では、枠が残っていても必ずこの返事になる（2026-12-31 に確認）。ツールは常に渡す。書き込めない所では権限を `ask` にし、答える人がいないので実行されない。
- OpenCode の無料枠の上限は、全部の無料モデルで1つ。1つのモデルが上限になると、ほかの無料モデルも同じ返事になる。Muse Ember を4件同時に約20分使って上限になり、戻る時刻は約70分後と返った（2026-12-31 に確認）。
- 仕事ではカードの作業フォルダで、CLI 自身のファイル操作・シェル・Web を使う。会話は `--session` で続ける。本人の設定にある MCP サーバーと Claude Code 用の指示は読み込まない。
- 本当の 429 は再送せず、モデルごとに待機期限を記録し、既存の経路選択に返す。同時に使う数は制限しない（6モデル並列を確認）。

Vercel の単価0経路 `vercel-gateway` と月間付与枠 `vercel-credits` は分離する。両経路とも全候補の価格を送信前に確認する。[公式料金](https://vercel.com/docs/ai-gateway/pricing)では初回購入で無料枠が終了し、無料枠では BYOK を使えない。[公式 API](https://vercel.com/docs/ai-gateway/sdks-and-apis/rest-api) の `/credits` が返すチーム残高・累計だけでは購入区分を識別できない。月間経路では同じキーで、単価0を毎回確認した固定モデルに利用者データを含まない短いリクエストを送る。無料チーム固有の 403 を得た場合だけ月間枠の予約に進む。成功や一般の拒否では許可しない。2026-12-16 に確認した応答条件は `src/llm/vercel_budget.py` と `tests/test_vercel_budget.py` で管理する。

月間枠は鍵指紋に紐付け、直近30日の共有上限5米ドルと実残高の双方で並行予約を制限する。定期取得は残高の読み取りのみで送信許可を与えない。生成IDのある送信は個別明細で精算する。IDのない完了済み送信と旧版で明示的に集計対象に移行済みの送信は、猶予後に整合する複数の公式残高・累計が得られた場合のみ集計上の二重控除を外す。個別実費は不明のまま残す。

### 契約内経路とMuseの復旧

標準の候補順・設定移行・枠の判定は [モデル選出契約](aoidots_model_selection.md) を参照する。
OpenAI の Sol と Luna は日本時間9時更新の独立枠。Muse の期限を推測せず、枠消費のための送信は行わない。
同じ消費枠では原則1件に順位を付ける。429は共有枠の枯渇、モデル固有の制限、一時的な混雑を区別する。
OpenRouterの無料自動選択と無料個別IDは同じ日次・分間枠を使う。出力不備・文脈長・ツール不対応が確定した場合は独立枠を先に試し、同一枠の別モデルも再選定する。同一モデルの推論強度だけを変えて再試行しない。

Pickleの既定無進捗時間は330秒。受取時に計時を更新し、取消はサーバー上でpendingのセルだけを置換する。取り下げた試行から遅延したツール要求を再開しない。Sakana Webは作業場所やツールを必要としない資料検証で軽作業の適性を使える。

提供元の追加利用設定は契約内に保つ。

仕事のチャットでは、Muse のサイドチャットと `AgentJobMuseBinding` をカードの担当ごとに1つ持つ。`remote_target_key` は担当の ID、`conversation_session_id` は元のチャットの ID。本人との会話と旧試行の照合は元の対応を維持する。
中断後の本依頼送信は同じ実行と未送信の `turn_pinned` を再確認した場合に限る。送信開始後の履歴遅延・VM休止は再送根拠にならない。
CLIのHTTP・Gateway 429は一時制限とし、観測不能を枯渇と扱わない。

### AoiDots の入力と証跡の受け渡し

- Claude Code と Codex は、許可済みのネイティブ機能と MCP を同じ試行で使う。追加操作は `search_job_tools` で検索し、正確な名前で引数を取得する。実行時は本来のツール名と引数で権限・監査・再送を検査する。最終本文のツール呼び出し例は実行しない。
- 本人の依頼、検証の成否、不明な操作の証跡を残し、名簿や長い引継ぎの詳細は `read_job_context` で取得する。ページは試行内だけで有効。Muse の Gateway では `action=search` と `action=call` を使う。保存済みの大きなツール応答は `read_job_tool_result` で権限を再確認する。Fastsh の長いテキスト応答は試行専用の一時領域に保存し、抜粋にパスと SHA-256 を添える。

### 通常会話とVMの利用

Muse、Grok Bot、Claude Duet、Pickle、Cue の通常依頼は、共有台帳の内部種別 `conversation` に送信と照合の証跡を残す。VMの登録・稼働状態、親枠や子枠の空き、モデル台帳の旧既定数を候補選定や送信の条件にしない。サービスの利用枠、本人の利用許可、認証、操作権限は引き続き検証する。

Museは接続先ごとの認証更新を排他し、同じ会話と未確定の実行を重ねない。送信前と確認できた場合だけ更新後に再入場し、送信済みの可能性があれば元の記録で履歴を照合する。Grok Bot は操作IDと完了印で応答を識別する。Duet、Pickle、Cue は同じ接続先の会話を直列に扱う。実画面のロックやDuetの特典枠は独立して検査する。旧VM貸出に対応する未確定操作は元のIDで照合する。

ブラウザ実操作などで明示的にVMを要求した場合に設備の枠を確保する。VM操作の子枠は `targets.VM_SUBAGENT_SLOTS` に従う。AoiDots の「設定」→「リソース」は設備の貸出・待機だけを表示し、通常会話や認証の待機を設備の待機数に含めない。

### 仕事のチャットで次の依頼を渡すとき

Gemini Web、GPT dots、Muse、Grok Bot は完了を `resume_handle` の `over: true` で伝える。担当の `native_session` に保存し、次はその印を渡して `start` と `wait` で未読分を送る。Gemini Web と GPT dots の中断した返事待ちだけは `poll_messages` の分を `resume` で聞き直し、後から届いた発言を次に残す。

GPT dots と Grok Bot には仕事ごとのセッションがない。初回からカードの題名と番号の先頭8文字を添え、毎回新しい完了印を渡す。送信後に失敗しても `over` を残す。接続障害や枠切れには従来の経路選定を使う。作業場所の説明は初回と変更時に送り、接続用の札は毎回更新する。

### GPT dots の Slack 連携

- 本人と dot の Slack DM で、同じ仕事の返事を同じスレッドに集める。根の `ts` を保ち、今回の投稿時刻 `after` より後の返事だけを読む。長文の続きは同じスレッドに request.txt を添える。共有台帳は使わず、JSON も求めない。実装は `src/jobs/executors/gpt_dots.py`、送受信は `src/services/slack_dm_transport.py`。
- 長さでなく沈黙で見切る。25分返事が無ければ一度だけ聞き、50分で「取り下げました」と伝えて次の担当へ渡す（`response_timeout.py`）。「利用上限」「未完了」と報告した時も次へ渡す。作業中の許可の依頼には答えられないので、許可の要る操作をせずに進めるよう返す。
- Slack は、dot が読んでいるかどうかに関係なく投稿を受け付ける。トークンの確認（『接続を確かめる』）が通っても、返事が来るとは限らない。一言も返事が無いまま終わった時は `readiness.json` の `silent_at` に残し、選ばない（画像生成も同じ）。`aoidots_upkeep` が1時間おきに短い質問を送り、返事が来たらまた選ぶ。その依頼の後に別の依頼へ返事をしていれば、沈黙とは数えない。
- dot は、アプリが投稿したメッセージでは自動では動かない。ChatGPT の dot の側に、この DM を見張る登録か定期確認が要る。2026-12-05〜19 の間にそれが止まり、返事が来なくなった。2026-12-29 08:40 に ChatGPT の dot へ見張りを頼み直し、返事が戻った。
- dot はこの DM を30分ごとに定期確認する（2026-12-29 の設定。1時間に2回までのため15分間隔は設定できなかった）。依頼を受け取るまでは通常、次の確認まで最長30分ほどかかり、実行時刻によってはさらに遅れる。13分で受け取ったとの実測報告もあるが、確認間隔は30分。
- dot は作業ツリーで変更をコミットし、同じチャットに報告する。元のブランチへの取り込みは責任者が `chat` の `land` で行う。GPT dots 自身が責任者なら[仕事のチャット](chat.md)が自動で取り込む。
- 仕事に貸したブラウザ、画面、Android、長時間の処理は、dot が自分の Home MCP Gateway の同じ名前の道具で行う。AoiTalk の `chat` と、Task・予定・Docs の道具は dot からは呼べない。
- 同時に頼むのは2件まで。たくさん同時に頼むと、受け取りの返事だけで終わることがあった。

### Claude Duet のEdge連携（2026-12-17）

- 接続経路は登録済みEdgeのみ。所有者と専用チャネルを `claude_duet.owner_user_id` と `claude_duet.channel_url`、拡張のprofile UUIDと同一アカウントの表示ラベルを `claude_duet.browser_context_id` と `claude_duet.browser_account_label` に設定する。環境変数はそれぞれ `AOITALK_DUET_OWNER_USER_ID`、`AOITALK_DUET_CHANNEL_URL`、`AOITALK_DUET_BROWSER_CONTEXT_ID`、`AOITALK_DUET_BROWSER_ACCOUNT_LABEL`。
- 同じ AoiTalk Browser 拡張（MV3、同一key/ID、既存Native Messaging）の専用コマンドを使う。背景動作は拡張1.0.5 / Duet background policy version 2が必須。contextの通信version 1を維持し、既存サーバーでも先に新拡張へ更新できる。新サーバーから旧拡張では観測・送信・回答回収へ進む前に更新を案内する。旧 /messages/chan_… 設定からIDを引き継ぎ、Webでは /duet/chan_… と /new#settings/usage を使う。ポップアップで既存の作業チャネルを明示登録し、別タブに切り替えてから使う。同じURLの個人タブは探索せず、未登録・閉じたチャネルを自動作成/復元しない。複数の明示登録がある場合は最後に選んだタブでなく設定URLとの完全一致を使う。アーカイブされたチャネルから私用・未登録チャネルには切り替えない。定期観測や回答回収はタブを作らない。新規送信ではチャネルが非表示・送信可能で利用枠タブが無いと確認した時だけ、明示登録したチャネルと同じ窓に非アクティブな利用枠タブを1枚作って再利用する。初回の利用枠観測が必要なら公式 Usage タブもポップアップで登録する。接続断・ページ変更・本人確認不一致・スリープ時は停止する。アーカイブが分かったら公式画面の有効な作業チャネルを選び、設定のURLと登録先を合わせる。既送信の回答回収はアーカイブ中も元の登録・相関マーカーを守る。
- モデル選定には所有者・チャネル・プロファイル・アカウントごとの新鮮な両枠の正残高と課金状態を使う。24時間上限なしの明示と表示欠落を区別し、いずれも自動送信しない。通常プラン枠への移行表示がある場合も停止する。オートチャージOFFやクレジット残高ゼロから使用クレジットOFFを推定しない。送信済みの回答取得は新規選定の残高条件から分離する。
- 公式画面の表示済みメーターのみを読み、登録済み非アクティブの利用枠タブを更新する。新しいdocument ID・同じprofile/接続epoch・アカウントを検証。定期観測では最長5分間、いずれかのリセット時刻まで観測値を再利用する。24時間枠を使い切ると新規割当と待機分の開始を止め、リセット時刻だけでは再開せず、再観測で正残高を確認する。週次/24h両枠の正残高と追加使用量OFFを送信直前に確認し、拡張側にも単回・短時間の確認記録を持たせる。不明な上限/課金設定は送信拒否。手入力/古い観測は送信許可に用いない。
- Duetの実行経路ID・請求契約・独立した週次/24時間枠・保存済み順位は共通モデルと分離する。送信ボタンとは別の、登録済みチャネルの選択モデル表示だけに明確な Opus 5.6 がある場合に限り既存共通性能点を用いる。選択不明・古い証拠は暫定点と未確認表示へ戻す。根拠となった選択が発注直前に変わった場合は送らず、別モデルへ切替えない。
- 専用チャネルへの送受信は既存の作業Gatewayと相関マーカーを維持。送信開始を既存ハーネス・拡張側に記録して不確実な送信を再試行しない。秘密情報・Cookie・認証トークンの取得や非公開API、認証回避は行わない。観測の正本は `src/services/claude_duet_quota.py`。送信前判定・回答回収の回帰テストは `tests/jobs/test_claude_duet_browser.py`。実特典を消費せずに検証する。

### AoiDots Dola Basic Chat（明示・テキスト専用）

本人のWeb窓口では、候補がある場合に入力欄の「Dolaに質問」を選ぶ。通常の「送信」やEnterではDolaへ送らない。専用の認証済み経路は GET/POST /api/aoidots/dola-basic-chat。POSTは既存AoidotsPostInに dola-basic: で始まる一意キーを使う。有効化は既存Dola所有者向けの dola.basic_chat_enabled のみ、既定OFF。候補表示は無料プラン・ログイン・応答の実測ではない。

送信するのは依頼のテキスト1件だけ。仕事のチャットや窓口の操作判定・会話履歴・添付・ツール・他プロバイダーは使わない。既存の専用Edgeが利用中なら閉じたり前面に出したりせず、ヘッドレスの専用プロファイルで無料プランと通常Chatを確認できなければ止まる。既存Dolaの資格・料金設定は変更しない。

### Dola Web 通常チャット

`dola.enabled` は通常チャットの接続設定。Dola は AoiDots の担当候補に含めない。

Windows の通常の Edge で[通常チャット](https://www.dola.com/chat/) にログインする。専用プロファイルはデータルートの `browser-profiles/dola/<所有者UUID>/`。個人用 Edge、デスクトップ版、API キー、公開 Gateway は使わない。

1. Windows のリポジトリルートで `venv\Scripts\python.exe -B -m scripts.verify_dola --watch` を起動する。有効な保存済み所有者が一意で、専用プロファイルが未使用の場合に通常の Edge を起動する。既存プロセスを引き継がない。専用 Edge はループバックの動的ポートで待ち受ける。認証中は CDP・Playwright で接続しない。年齢、同意、アカウント選択、Windows Hello は本人が操作する。
2. `waiting_identity` では専用 Edge を開いたままにする。Windows UI Automation で単一ウィンドウ・タブの Dola チャットにログイン済みサイドバーが連続して現れるまで待つ。所有者、PID、起動時刻、Edge 実行ファイル、プロファイル、ウィンドウ、ローカル待受を再照合して同じページに接続する。確認中に閉じられた場合は再起動・再認証しない。検証終了時は専用の単一チャットタブだけを閉じる。ウィンドウなしで8秒後も残る自分の起動プロセスだけを再照合して停止し、終了待ちは最大5秒とする。
3. 空のチャットで「チャット」タブと入力欄のモードを照合する。既定がワークの場合は空の状態でチャットへ切り替える。通常チャットには独立したモデル選択がないため、モードの識別には `dola-chat` を使う。内部モデル名や契約プラン名は使わない。設定のサブスクリプションで無料タブの基本チャットと無料プラン継続の表示を確認する。残量、購入、同意は操作しない。ゲスト・認証要求、無料表示未確認、確認失敗では有効化しない。
   個別に本人が無料プランと確認済みの場合、専用 Edge を閉じて `venv\Scripts\python.exe -m scripts.verify_dola --owner <所有者UUID> --model dola-chat --confirmed-free --enable` でも検証できる。
4. 無料プランを確認し、通常チャットに固定テキストを1回送って応答を確認する。応答が不明な場合は再送しない。
5. `--enable` は所有者を照合して通常チャットの接続設定を保存し、保存値で接続可能か確認する。別所有者への上書きはしない。確認記録はサービス発行の課金証明ではない。アカウント・契約変更時には再検証する。

### AoiDots の送信前確認

- Codex、Claude Code、Antigravity、Gemini Web、Grok Bot、GPT dots、Cue、OpenCode Go は追加確認や送信前の利用枠照会を行わない。認証・明示的な一時停止・実際の利用上限エラーは引き続き扱う。
- OpenRouter は送信単位で無料 ID と価格、転送オプションを検証する。公式の残高・無料日次上限が不明なら送信しない。ローカルのプロセス間共有台帳は送信失敗も数え、日付境界でも直近60秒の使用量を引き継ぐ。
- OpenAI と Anthropic の配布額は `credit_allowance_pools` と `credit_allowance_reservations` に保持する。利用設定だけで送信を許可しない。接続先、鍵指紋、組織、プロジェクトが一致し、購入残高ゼロ、付与専用、外部使用量、自動チャージ無効の新しい証跡が必要。手入力の額は同期証跡の代用にできない。台帳の使用トークンに単価を掛けた金額は枠の換算値であり、プロバイダー請求額とは分ける。
- Sakana Code は共有初回付与の内訳、購入残高ゼロ、自動充填なしを確認する。合計しか返さない場合は [公式画面で照合した当日付与](sakana_web.md) の暗号化記録を要求する。確認できない場合に従量経路に切り替えない。
