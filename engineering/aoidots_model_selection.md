# AoiDots モデル選出・事後監査の契約

役割別の具体的なモデル優先順位、期間限定の優先設定はアプリの設定・モデル台帳を正本とする。過去の設定判断はアプリ内の開発作業記録に保管する。

## 台帳と設定

一般選出の経路IDは `model_catalog_data.ACTIVE_ROUTES` が集約モデルIDに対応付ける。旧IDは移行用の識別情報としてのみ保持する。ローカルの登録は、Basaltと、`agent_route` を付けた llama.cpp のプロファイルに限る。仕事のチャットでは、本人のローカル指定と、会話・プロジェクトの `local_only` 設定を守る。専用チームのローカル指定・通常チャット・既定参照は別に解決する。プロバイダーのカタログ全体から一般登録を自動復元しない。

- `agent_jobs.model_catalog` はモデル単位の共通性能点、標準の非キャッシュ入力・出力100万トークン当たりのUSD、出典URLと確認日の上書き。未確認はnull、確認済みの無料単価は0。評価・出典の確度は既定台帳を参照する。実行結果やレビューで点数を更新しない。
- `aoidots.control_plane.paused_harnesses` は停止中の実行経路の一覧。Gemini API の無料枠（`pool`）と従量課金（`gemini`）は別々に止められる。
- `agent_jobs.disabled_models` は無効にしたモデルの共通 `model_id` の一覧。たとえば Opus 5.6 を無効にすると、すべての経路で X-High を含む全推論強度が対象になる。経路ごとの課金条件・同時数は台帳の定義に従う。
- `agent_jobs.model_selection` のversion 2では、role_orderはモデルIDの同順位グループ列。rolesに推論強度、禁止、予備を保持し、会話・計画・秘書・司書だけは必要性能も持つ。初期値は `model_selection.MINIMUM`、`DEFAULT_ORDER`、`_defaults` が正本。担当の仕事（実装・調査・作業・確認）の必要性能は設定に無く、難しさごとの `model_selection.FLOORS` で決まる。編集の競合は取得済みの設定との比較で検出する。
- 初期値は全経路・全モデルが有効。旧担当リストと経路・モデルの組ごとの設定は破棄し、無効なモデルの一覧は空で始める。既存設定の初回移行時だけ `gemini`・`deepseek` と、従量課金の許可が無かった入金済み API を停止し、`hiapi` と `deepinfra` を再開する。無料枠の `pool` を含むその他の経路の停止状態は保持する。
- 期間限定の指示は所有者別のテーブルに保存する。新しいリセット指定は登録時点の確認済み日時を固定し、その日時がなければ受け付けない。

Web とスマホの「利用モデル」ではモデル単位で切り替え、各モデルの下に経路と状態を表示する。「プロバイダー」では[実行経路単位](aoidots_harness_pause.md)で切り替える。未ログイン、キーなし、枠切れは接続や利用枠の状態として示す。5xx・応答なし・接続不可は「サーバーエラー」、429・失敗後の休みは「クールタイム」と表示する。復旧した経路は自動で候補に戻す。入金済み API（HiAPI・DeepInfra・DeepSeek・Kimi）は、経路が有効で、24時間以内に確かめた残高が0.1ドルを超える時だけ使う。確かめられない時は「残高を確認できない」と表示して、ほかの経路へ進む。`agent_jobs.provider_billing` は経路の有効・無効から作る値で、個別には設定しない。

管理者は `GET /api/settings?section=models` で `job_team.disabled_models` を取得し、`PATCH /api/settings` の `agent_jobs.team` に更新後の `disabled_models` と取得時の `expected_disabled_models` を送る。競合時は 409 を返す。役割ごとの順位・禁止、温存、期間限定の優先は変更しない。

## 選出と再評価

1. 会話、仕事の担当選び、名指し、予備、専用経路、復旧確認では、停止中の経路と無効なモデルを除く。実行先、必要な能力、認証・予算・課金許可、禁止、利用枠、経路障害を検査する。必要性能未満・不向き・未採点は予備。会話では無料経路にも同じ明示順位・性能順・予備判定を適用する。
2. 期限付きの本人指定、期限が迫る余剰枠（リセット間近で残りのある週次枠（7日間）、または提供元が終了日を明示した契約・付与枠）、明示順位、自動順位の順に扱う。計画（design）だけは、明示順位を余剰枠より先に見る。だれに任せて進めるかは、枠の使い切りより本人の指定を優先するため。会話には期限付き優先を使わない。自動群の並びは難しさだけで決め、実装・調査・作業・確認の別では変えない。簡単・普通の仕事は、無料の経路、GPT dots、契約の経路（Gemini Web、Antigravityなど）、残高から払う経路の順（`aoidots_choice._by_cost`）。同じ群の中は次の項の順のまま。空いていない群は待たず、すぐ次の群へ進む。無料の経路も共通性能点に応じて候補となる。GPT dots（77点）は、難しい仕事と計画では最後の候補にする。名指しを優先し、会話には使わない。
3. 強いモデルは、難しい仕事のために残す。簡単・普通の仕事では、性能点が85を超えるモデル（`model_selection.AMPLE_SCORE`）を、必要性能に届く軽いモデルの後ろに置く。難しさが付いていない呼び出しは性能点の順のまま。
   週次枠は日割りで使う。使用率が、過ぎた日数の割合に1日分を足した値を超えている経路（`quota_status.ahead_of_week`）は、上の仕事ではさらに後ろへ回す。難しい仕事では同点の時だけ後ろにする。本人の明示順位、期限付きの指定、期限が迫る余剰枠はこれより先に見る。
4. 各群は共通性能点の降順、同点はモデルID・経路IDで安定化する。5時間枠などの短期枠は枯渇や残量不足の判定に使い、そのリセット時刻では繰り上げない。余剰枠の繰り上げは直近の実測で条件を満たす非従量の主候補に限り、期限の早い順とし、同じ期限だけ性能点の降順で決める。週次リセットは残量と残り時間の比、契約・付与の終了は提供元が報告した終了日と付与期間（期間が不明なら固定の下限だけ）で別に判定する。報告のない終了日や、リセットから推測した終了日は登録しない。単価、比較額、レビュー評価は順位に使わない。速度・失敗件数を使う無料主候補の例外は後述。実測の枠切れや認証障害は適格性に反映する。入力・出力の基準トークン数から計算した比較額は表示用。
5. 共有枠では適格な先頭の経路を代表にし、異なる明示モデル同士は併記する。モデル固有の障害なら同枠代替を含む全候補を再評価する。契約限定時の無料経路の利用許可と順位を分ける。
6. 枯渇はその枠を必要とする全経路に適用する。止まった担当の復帰は、仕事に試させず、仕事と並行して確かめる（`src/services/aoidots_upkeep.py`。盤と一緒に始まり、仕事が無い間も動く）。
   - 残量計のある枠は、リセット時刻と1時間ごとに読む。読めなければ最後の読み取りにあるリセット時刻で、それも無ければ1時間で戻ったとみなす。違っていれば次に断られた時にまた止まる。
   - APIに確認用の生成依頼は送らない。提供元の復活時刻と Retry-After の遅い方を守り、並行した成功で短縮しない。障害は別の仕事での連続失敗から休止を延ばし、成功で連続を切る。認証失敗はAPIの設定復旧と区別し、試行では解消しない。
   - 軽・標準の作業と調査では自動順位の無料主候補内に限り、`agent_jobs.model_selection.free_trial_jobs`（既定10、整数0～100、0は初期優先なし）まで実仕事の少ない候補を先にする。直近14日の所有者・経路・枠別の最大100仕事から、各仕事の最新の有効な結果を採用。同種障害が2件あれば初期優先せず、平滑化成功率、同種失敗数、台帳点、成功時所要時間中央値を比較する。共通性能点・手動順位は変更しない。
   - 戻った担当があれば、空きを待っていた仕事はすぐ選び直す。

起動時の移行で既存のcodingのcostをperformanceにし、欠けているresearchの設定を補う。担当の仕事に残っていた用途別の必要性能は消す。推論強度、その他の区分の設定、採点・出典、禁止・予備、期間限定指示は保持する。

## 用途と選定の関係

[仕事のチャット](chat.md) では、難しさでモデルの順位を決める（`src/services/aoidots_choice.py`）。目的は、要る道具と、本人が決めた禁止・順位・推論強度を選ぶためだけに使う。責任者は普段は難しさだけを渡し、特別な理由がある時だけモデルを名指しする。断られて休んでいる経路は、だれが断られたものでも、戻る時刻まで候補から外す。本人が名指しした担当の枠が切れた時は、別の担当へ替えずに回復を待つ。

| 目的 | 役割 | 使う場面 | 選び方 |
|---|---|---|---|
| 計画 | `design` | 分担が要る依頼をまとめる | 明示順位。必要性能に届く経路の後に GPT dots |
| 実装 | `coding` | 実装を受け持つ | 難しさの順 |
| 調査 | `research` | 情報を調べる | 難しさの順 |
| 作業 | `worker` | 一般の作業や裏方の処理 | 難しさの順 |
| 確認 | `review` | 成果を確かめる | 作った側と別の系統の中で、難しさの順 |

難しさの順は、4つの用途で同じ。

| 難しさ | 必要性能 | 並び | 必要性能に届かない予備を使う時 |
|---|---|---|---|
| `light` | 60 | 無料、GPT dots、契約、残高 | すぐ |
| `standard` | 70 | 無料、GPT dots、契約、残高。同じ群では軽いモデルが先 | すぐ |
| `hard` | 80 | 性能順 | すぐ。届くモデルが、枠はあって同時に動かせる数がいっぱいなだけの時は、空くまで待つ |

枠切れやクールタイムの解消は待たない。難しい仕事で、必要性能を満たす担当が同時実行数の上限だけで動けない時は、予備に替えず空きを待つ。計画でほかの責任者を選べない時は、最後の候補の GPT dots に限り最低点と分担能力（`PARTS`）を求めず、1人で全工程を任せる。

- 難しさは `light` / `standard` / `hard`。初回の判定（`aoidots_choice.rate`）では、難しさと分担の要否を決める。判定できない時は `standard` で1人から始める。小さい依頼は担当が責任者を兼ねる。分担する仕事と、この PC の中だけの仕事は原則として AoiDots がまとめる。担当を招く時は `invite` で受け持ち、役割、難しさを伝える。
- API、CLI、Web 版を必要な能力で絞る。道具を使えない担当でも最後の返事が発言になる。
- 選出の理由と、候補から外れた理由（停止、温存、枠切れ、能力不足など）は参加者の選出記録に残す。
- 同じ担当のモデルだけが替わる時は同じ参加者を使う。別の担当に交代する時は、受け持ちと未読を引き継ぐ。前任者のネイティブセッションは渡さない。
- 会話は `desk` の順位、秘書は `secretary`、司書は `librarian` を使う。AoiTalk の道具を使えない経路は、会話では自動で選ばず、設定の「会話」に理由を出す。
- 会話（`desk`）の自動順では、直近24時間・最大10件の1回あたり応答時間の中央値で明らかに遅い経路（2件以上で10秒超、1件のみなら30秒以上）がある場合、それより後ろにある速い経路（10秒以下かつ遅い経路の中央値の半分以下）のうち、台帳の性能点が「遅い経路の点−10」以上かつ会話の必要性能以上のものだけを元の順を保って直前へ引き上げる。未計測の経路や点の無い経路は動かさず、本人の順位表・会話で選んだモデル・仕事のチャットの担当選びには影響しない。遅い記録は24時間経過で期限切れになる。

### 共有枠のモデル

- モデルごとの利用範囲は `job_model_scope`、実行手段ごとは `job_harness_scope` で指定する。`lead_only`（温存）は計画（`design`）と本人の名指しに限る。`all_jobs` は制限しない。名指しは停止と禁止を通さない。指定の無いモデルはすべての用途で使う。会話は別の順位・予備・禁止を持つ。

## 一時優先の一括設定

Web・Androidは `POST /api/model-priorities/batch` で `set`、`edit`、`clear` をプレビューする。登録時は経路IDと用途を複数、または適用可能な全用途を指定する。共通の期限と順位を定め、用途・経路の組ごとに順位を上書きできる。編集・解除は対象ルールIDを明示する。

プレビューは通常の経路選定と同じ性能点・必要性能・禁止・利用条件・モデルの重複を照合する。対象、除外理由、競合を確認してから同じ要求と `preview_token` を返す。確定時には単体操作と共通の所有者ロック下で再計算し、変更があれば409を返す。適用対象は一トランザクションで保存する。期限後は通常の選定に戻る。明示順位、性能点、課金許可、本人認証、実際の利用枠を変更しない。

### Model visibility and role scopes

- `agent_jobs.model_selection.job_model_scope` is an optional map from selectable model ID to `lead_only` or `all_jobs` in the existing version-2 payload and CAS. Both old snapshots omitting the map retain its current saved value. No presets are written on read.
- Only the role `design` and the owner's explicit nomination satisfy `lead_only`. The desk has independent bans/order and does not use a `lead_only` route.
- Validate ledger admission and role policy of the route's model. A CLI native resumption launches new inference even if its recorded model does not change, and rechecks admission before launch. A browser's receipt-only recovery remains observational; an already-running process is not cancelled.
- The existing read-only route diagnostics render eligibility, rejection reasons, or “no candidates / wait” from saved settings. Neither GET, saving a scope, nor preview starts work or reserves a model call.



### Reserve an execution harness without changing shared model IDs

- Normal Web editing writes the optional `agent_jobs.model_selection.job_harness_scope` through the existing policy CAS. Keys are the actual registered harness identities Claude Code, Codex, Antigravity and Gemini Web. The editor displays catalog row membership; a shared allowance is shown only if all members carry the same nonempty allowance identity and funding class. It does not infer common quota from a vendor or model name, and does not merge these separate harnesses.
- `lead_only` adds a restriction to existing model/role rules. `all_jobs` removes only the harness-specific restriction. The previous `job_model_scope` is retained and shown in the compatibility section; no migration writes or provider/ledger changes occur. Old full-policy snapshots omitting the new field retain its stored value.
- The same eligibility function checks the actual executable route after replacement, with its concrete harness/provider identity. API and free-pool entries with matching model IDs are not members.


### Verified allowance purpose routing (opt-in)

Antigravity's Gemini windows and Gemini Web's subscription are two different registered groups. The
`purpose_allowance_policy` map is saved by the existing model selection CAS; old clients preserve it.
The default is legacy selection. A harness reservation (`lead_only`) comes first: the split only divides a quota that is open to all work.
It also explicitly allows Neon for declared hard coding and general work in the chosen allowance, even if
the old role setting bans the shared Neon model ID. The saved ban is not removed and applies again in legacy
mode, to other tiers and roles, and to every other route, including the direct API. This overlap exception
does not override explicit model scope, a concrete route ban, disabled models, paused routes, payment,
rights, quotas or desk bans.

Desk uses Neon and its existing quality threshold. Speed is shown from the same wire/provider's recent
inference samples. A minimum only applies if explicitly entered; then missing or below-threshold samples
reject that route. Design and hard-declared coding/work use Neon. Light-declared routine work
uses Helium.
Standard, unclassified, verification and review use a different eligible allowance or wait.
A nomination, temporary preference or restored route never upgrades or downgrades this selection.
Only automatic candidates surviving in that same allowance are sorted by performance (stable ties).

The final provider-send boundary uses the declared plan/step difficulty from trusted attempt metadata;
a persisted candidate's self-reported grade does not authorize a send. Receipt-only reconciliation is
unchanged. The settings preview uses the existing role/tier diagnostics and starts no model calls.

If an owner used the legacy Desk-wide Helium ban only to prefer Neon on the shared allowances,
changing both allowances to split and removing only that one Desk entry is a single policy CAS.
Their Helium stays rejected there even while Neon is exhausted; the independent registered Gemini
API free pool can use its own Hydrogen/Flash by existing preference and availability. The Desk's
non-paid billing guard and the separate billing permission for paid routes are not changed by this edit.
