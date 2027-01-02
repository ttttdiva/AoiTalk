# Agent プラットフォーム

Agent は identity と revision を分けて持つ。identity は名前・所有者・有効状態、revision（`AgentRevision`）は指示（instructions）、`tool_ids`、役割別の実行 route（`model_overrides`）、予算を持つ。revision は後から書き換わらない。

[仕事のチャット](chat.md) には [AoiDots](aoidots-runtime.md) や各担当が参加する。用語は [機能用語](feature_terminology.md) を参照する。

## Agent の構成

- identity: 名前・所有者・状態。`AgentIdentityService` が作成する。
- revision: 指示、`tool_ids`（使えるツールの絞り込み）、`model_overrides`（役割ごとの route 候補列）。各 route は executor・provider・model・effort を持つ。
- AgentMemory: `agent_id` 単位の長期記憶。

## Aoi 束縛

ユーザーごとの Agent「Aoi」の普通の Chat への通常束縛は実装済みである。新規 session で Agent の指定がなければ、`src/api/conversation_routes.py` が所有者の Aoi を確保して binding を作る（`tests/test_chat_default_agent_binding.py`）。Aoi の Character、個人記憶、添付は維持される。普段の会話はその場で進める。本人が依頼した時や長い仕事、並べたい仕事は、AoiDots が `chats` 道具で仕事のチャットを始める。

画面で Agent を選ばない Chat（「Character-only（Agentなし）」）も、この暗黙の Aoi で実行される。次の 2 点で、権限上使えない tool がターンを失敗させないようにしている（`tests/test_default_chat_agent_authority_denial.py`）。

Personal では、本人が作成した Agent の権限制御を OFF にし、本人が所有する Project（Space 内の場合はその Space も本人が所有）で実行する場合、Agent の割当や grant がなくても本人の Project 権限を上限としてツールを使える。他人が所有する Project や Space、共有 admin、Enterprise の Space は従来の割当と組織 policy に従う。

- 提示: ターンの開始時に、Project grant・Space 割当・組織 policy によって常に拒否される capability family を調べ（`agent_authority_guard.refresh_agent_tool_scope_denials_async`）、その family の tool はモデルへ提示しない。調べられない場合は静的な権限上限のままにする。
- 実行: それでも実行時に拒否された呼び出しは、暗黙の Aoi では turn を終了させず、拒否理由と「再度呼ばず直接答える」指示をモデルへ返して回答を続ける。Agent を明示選択した Chat は従来どおり `tool_execution_blocked` で turn を止める。

この暗黙の Aoi には `context.implicit_default_chat_agent_id`（`agent_id` と同じ値）の印が付く。dispatch の `expected_agent_id` による CAS（`conversation_dispatch_routes` と `agent_run_service._check_expected_agent_binding`）は、Agent を観測しなかった送信側（Mobile 同期前の旧版、またはあとから既定 Aoi が付いた旧 session）が送る明示的な `null` を、session の Agent が印付きの暗黙既定である場合に限り受理する。ユーザーが明示選択した Agent（印なし）や別 ID との不一致は従来どおり 409 `Conversation Agent binding changed` になる（`tests/test_agent_work_chat_ledger.py`、`tests/test_conversation_dispatch_idempotency.py`）。Agent の選択・解除（`PATCH /api/conversations/{session_id}/agent`、`ConversationAgentService.bind_session_agent`）の CAS も同じ条件で `expected_agent_id: null` を受理し、明示 bind/unbind により印を外す。印のない Agent や別 ID は 409 `agent_binding_stale` のまま（`tests/test_conversation_agent_service.py`）。

## Executor と切替

Executor は `start` / `wait` / `resume` / `cancel` を持つ統一インターフェース（`src/jobs/executors/base.py`）である。登録は `src/jobs/executors/registry.py` が正本。

- route は順序付きの候補列（executor、provider、model、effort、pool）。
- 失敗は executor が `failure_class`（quota_exhausted、rate_limited、unavailable、timeout_pre_effect、invalid_output など）に正規化する。
- 次の候補へ進むかは `failure_class` と `side_effects` で決める（`src/jobs/fallback.py`）。副作用が始まった試行は自動でやり直さない。
