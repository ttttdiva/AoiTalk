# AoiTalk リアルタイム共有会話 — 実装契約（Task b1735021）

Task: 00000000-0000-4000-8000-000000000001 / Slack TS 1794023838.788029
Branch: `task/b1735021-realtime-chat`（worktree `D:\Temp\aoitalk-b1735021-realtime-chat`、base main `88557d2a`）
Lead: この契約の作成者。共有 schema / migration / sync / router 登録は lead のみ所有。

## 原則

- 承諾制・招待承認は新設しない。既存の project / session 認証と閲覧・投稿権限は維持し、非公開会話を第三者へ公開する解釈にはしない。
- 人間メッセージは AI の実行中・停止待ち・不在・失敗と無関係に、即時に耐久保存し、他参加者へ配信する。人間送信と AI 起動は分離する。
- エージェントも同室で発言できる。エージェント・キャラクターの発言は AI 起動のトリガーにならない（agent 同士の無限起動を防ぐ）。
- 既存の message ID / client_message_id / outbox を再利用し、再送・再接続で保存も AI 起動も重複しない。
- 登録キャラの prompt 本文・実会話本文は読まない。テストは合成 fixture と合成 2 ユーザーで行う。実 LLM / GPU / 課金 / 本番 DB 変更は不要。
- Web と Native Mobile は同格。共有 API・設定・永続化の変更では両クライアントへの影響を確認する。
- 保護ファイル（main の未 commit の別工程）に触れない：`src/jobs/{coordinator_bridge,delivery,engine,recovery,types}.py`、`src/jobs/executors/{api_llm,cli_base,crowdworks_monitor,muse,scripted}.py`、`tests/jobs/*`。

## 1. 人間送信と AI 起動の分離（Backend）

現状の問題：`POST /api/conversations/{session_id}/dispatch` は `server.on_user_input` が無いと 503（LLM callback 未準備）、再開 admission 閉鎖で 409 となり、人間メッセージ自体が送れない。

変更後の契約：

- dispatch はまず人間メッセージを耐久保存し、`conversation_persisted` を配信してから AI 起動を試みる。保存・配信が成功すれば HTTP 202 を返す。503 / 409 は人間送信の失敗にはしない。
- 応答（202）の形：
  ```json
  {
    "message_id": "<uuid>",
    "client_message_id": "<client id>",
    "status": "persisted",
    "ai": {
      "state": "queued | skipped_unavailable | skipped_admission_closed | skipped_no_responder | skipped_no_mention_target",
      "agent_run_id": "<uuid | null>",
      "reason": "<human-readable reason | null>"
    }
  }
  ```
- `ai.state = queued` の場合のみ AgentRun / outbox を作る。`skipped_*` の場合は AgentRun を作らない。
- 既存の 400（検証）・403（書込権限なし）・404（session なし）は維持する。
- 既存の stop / steer / generation-status エンドポイントは変更しない。
- WebSocket 直接送信パス（`_handle_user_message_admitted` → `_handle_shared_group_message`）も同じ分離を適用する：保存・配信は即時、AI 起動は別ステップ。失敗時は人間メッセージを残したまま `ai_state` で知らせる。

## 2. 応答対象の限定選択（Backend）

現状：`_handle_shared_group_message` は character（`auto_respond`、joined）を全員順次応答させ、agent は `agent_ids[0]` へ固定で callback する。

変更後の契約：

- 明示呼出しが最優先：`mentions` に `type=agent` の指定があれば、その agent（joined かつ当該 session の参加者であること）を応答対象にする。存在しない・参加していない agent への mention は無視し、`ai.state = skipped_no_mention_target` とする。
- 明示呼出しが無い場合：`auto_respond` かつ `joined` の agent がちょうど 1 名なら、その agent を対象にする。
- 該当 agent が 2 名以上で明示呼出しが無い場合：その人間メッセージでは agent は起動しない（`skipped_no_responder` ではない。`ai.state` は `skipped_multiple_agents` とする）。先頭固定も全員起動もしない。
- character の応答は既存の通り（`auto_respond` かつ `joined` の全員を `GroupChatManager` round_robin で順次）。character 応答は agent 起動のトリガーにしない。
- character 応答のモデルは、Character 自身の provider/model → このターンで選んだモデル（`response_model`。dispatch の直接 fan-out には載らない）→ この会話に保存されたモデル（`chat_llm_settings.main_route`。設定ダイアログの Session effective）→ ランタイム Main → provider 既定、の順に決める（`resolve_group_chat_route`）。native transport が扱えない provider（free-team など）の選択は無視して Main を使う。応答生成に失敗した character の発言は `[<名前>の応答生成に失敗しました: <原因>]` とし、原因は通常チャットと同じ分類（接続先名つきの残高・認証・レート制限など）で示す。未分類のエラーは詳細を出さない。
- agent・character の発言（`sender_type != user`）は AI 起動のトリガーにしない。
- 1 件の人間メッセージにつき AI ターンは最大 1 回（character 群＋agent 最大 1 名）。再送・再接続では `client_message_id` で重複起動しない。

### 選択 agent の実行束縛（追補）

選択した agent が表示上の sender 名だけ変わり、実行は別の既定 agent になる不一致を起こさない。選択は実行の束縛まで届ける：

- dispatch（REST 原子経路・非原子経路）と WS fallback は、決定した `ai_decision.agent_id` を run 作成へ渡す。原子経路は `create_or_get_dispatch_turn` / `create_server_dispatch_turn` の `agent_id` 引数、非原子経路と WS fallback は `create_run` の `agent_id` 引数（group のときのみ。personal は `agent_id=None` のまま canonical 解決を維持する）。
- group session には canonical agent が無い（`bind_session_agent` は group の canonical bind を `group_agent_binding_forbidden` で禁止する。この禁止は解除しない）。代わりに `ConversationAgentService.pin_group_turn_binding` が、選択 agent について joined 参加者・active・作成者/admin または project grant＋人間 project read の権限を確認し、既存の `AgentExecutionBinding` へ正確な revision snapshot を 1 ターン分 pin する。`ConversationSession.agent_id` は読まない・書き換えない。
- `AgentRunService._pin_session_agent_binding` は group かつ `requested_agent_id` ありの場合にこの group pin を呼び、返された agent/revision を run の typed identity とする。`AgentRun.agent_id` / `agent_revision_id` / `run_metadata["agent_binding"]`（binding_id / snapshot_hash / revision）が実行する agent を指す。実行再解決（`resolve_chat_agent_execution`）は snapshot hash を検証し、不一致なら失敗する。
- group pin は `_agent_for_selection` で最新 active revision を解決するため、run 作成時に revision を渡す必要はない。personal 経路は従来の canonical pin を維持する。
- 受入は純粋関数の PASS だけでは不可。サービス境界の合成試験（`tests/test_conversation_realtime_group_binding.py`）で、選択 agent＝run の agent/revision/binding、canonical 未書換、非参加者・非 group は拒否を確認する。ルート境界の合成試験（`tests/test_conversation_realtime_dispatch.py`）で、選択 agent が run 作成へ転送されることを確認する。

### mention_fingerprint と `type=agent`（追補）

- `normalize_mentions` は `type=agent`（UUID の id）を保持する。`SUPPORTED_MENTION_TYPES` に `agent` を追加し、`mention_fingerprint`（`conversation_dispatch_fingerprint` の `mentions`）へ含める。これにより同じ `client_message_id` で明示 Agent A→B を変えた再送は fingerprint が変わり 409 となり、完全同一の再送は保存・AI とも 1 回になる。
- `MentionResolver` は `agent` 分岐を持つ。Agent が存在し `active` であること、session が渡された場合はその session の joined 参加者であることと送信者の session アクセスを確認する。参加者でない・不在・非 active の mention は fail-closed の拒否とし、モデル向け文脈へは安全な拒否行だけを出す。選択（`conversation_response_target`）と実行 pin が参加者・権限を改めて強制するため、resolver 単体で実行可否を決めない。表示名は canonical の `display_name` のみを使い、クライアント表示名は信用しない。
- WS 経路（`_handle_user_message_admitted`）は `resolve_mentions` へ `session_id` を渡す。

新設ファイル（案）：`src/services/conversation_response_target.py`（選択ロジックの純粋関数＋単体試験）。

## 3. イベント契約（WebSocket）

既存イベントは維持し、後方互換にフィールドを追加する。クライアントは未知フィールドを無視し、欠けた任意フィールドに耐えること。

- `conversation_persisted`（既存、拡張）：`{session_id, role, message_id, sender_type?, sender_id?, sender_display_name?, client_message_id?, created_at?}`。受信側はこのイベントで当該 session の差分を再取得する（既存の Web の挙動を維持）。
- `message_ack`（新設、WS 直接送信パス用）：`{session_id, client_message_id, message_id, status: "persisted"}`。送信者本人のみに送る。HTTP 202 応答が ACK を兼ねるため、REST 経路では送らない。
- `ai_state`（新設）：`{session_id, agent_run_id?, state: "queued | running | waiting_stop | cancelled | failed | completed", reason?}`。人間投稿の ACK と AI 状態の表示は分離する。`failed` / `cancelled` でも人間メッセージは残る。
- `ai_state` の発火（実測、2026-11-07）：`queued` は dispatch 原子経路・非原子経路および WS 直接送信で発火する。`completed` は応答者なし・character のみのグループターン終端で発火する。`running` / `waiting_stop` / `cancelled` / `failed` は `ai_state` としては発火しない。生成の開始・停止待ち・取消・失敗は `stream_end`（`status: completed | failed`）と `GET /api/conversations/{session_id}/generation/status`（`running` / `cancellation_pending`）で観測する。終端フックへ `ai_state` 発火を追加すると既存の `completed` 通知と重複するため、この追補では発火点を追加しない。将来 `running` 等を `ai_state` で出す場合は、生成コールバック側の開始・停止・終端の各フックへ重複なく追加すること。
- 配信時の権限再確認：`ConnectionManager.broadcast` の既存の認証再確認に加え、共有会話の配信では受信者ごとに `user_has_session_access(session_id, user_id)` を配信時に確認し、アクセスを失った受信者には配信しない（接続は `disconnect_user` で切るか、配信から除外する）。

## 4. 通知と mute（Notifications）

- 新設テーブル `conversation_notification_mutes`（migration は lead が作成）：`id UUID PK`、`user_id TEXT NOT NULL`、`session_id UUID NOT NULL`、`muted_at TIMESTAMPTZ NOT NULL DEFAULT now()`、`UNIQUE(user_id, session_id)`。履歴・同期・WS 配信には影響しない。
- REST（新設、lead が router 登録）：`GET /api/conversations/{session_id}/notification-mute` → `{muted: bool}`、`PUT /api/conversations/{session_id}/notification-mute` body `{muted: bool}` → `{muted: bool}`。閲覧権限のある参加者のみ。
- 新設通知種別 `conversation_message`：人間メッセージの保存時に、参加者のうち以下を除いて通知を作成する。
  - 送信者本人
  - mute 中のユーザー（当該 session）
  - アクセス権限を失ったユーザー
  - （WebSocket 接続中のユーザーにも通知レコードは作る。未読バッジと通知一覧の一貫性のため。OS 通知の発火はクライアント側の既存ポリシーに従う）
- プッシュ通知の payload にはメッセージ本文を含めない（送信者表示名と session タイトルまで）。アプリ内通知一覧では session へのアクセス権がある場合に本文を表示してよい。
- 既存の通知基盤（`NotificationDelivery` / task 通知 worker / 通知一覧 API）を再利用し、新しい配信基盤は作らない。
- 配線（追補）：人間メッセージ保存後に `notify_conversation_human_message` を呼ぶ。REST dispatch は skipped 経路と queued 経路（原子・非原子の両方）で呼び、WS group パスは `_handle_shared_group_message` が自ら保存したときに呼び、REST 経路で既に保存済みの行では呼ばない（dedupe key により再呼出も同一行へ収束する）。呼び出しは best effort で、通知失敗で人間送信を失敗させない。呼び出し側に ambient transaction が無いため専用 session で `commit=True` とする。service の既定 `commit=False` は維持する。
- 配信時 ACL（追補）：保存後に権限剥奪・mute 変更があっても、worker 配信時点（`deliver_due_notifications` の pending 走査）で `_conversation_message_notification_is_current` が session アクセスと mute を再確認する。不通なら行を `cancelled` として保持し、broadcast / Web Push を送らない（dedupe 行は監査のため残す）。
- project なし共有 session（追補・解決済み）：`NotificationDelivery.project_id` を nullable 化（migration `20261107_0002_notif_proj_null`）し、一覧 API の join を outer join 化したため、project なし session でも in-app 行（project_id NULL）を作成する。`to_dict` は project_id を `None` で返す。task 通知は常に project を持つため挙動は変わらない。`tests/test_conversation_notification_service.py::test_project_less_session_creates_in_app_notification` が検証する。
- mute の PUT 世代ガード（追補・解決済み）：会話 A の PUT 待機中に B へ切り替え、A の成功が遅れて返ると B の表示が上書きされる反例を修正。Web は toggle 側で現在表示中の sessionId（sessionRef）を保持し、PUT の成功・失敗・finally・callback を「開始時 session ＝ 現在 session」のときだけ反映する。Mobile は GET/PUT で epoch を共有し、setMuted 開始時に epoch を進める。連打時は最新の保存だけが有効。同じ sessionId での user 切替は AuthContext の認証無効化→画面再マウントで hook がリセットされる。
- Web 入口（追補・解決済み）：Web の mute クライアントは FastAPI へ直接 `/api/conversations/...` を fetch しない。chat-api の dispatch と同じ認証付き python-proxy 経由（`/api/python-proxy/conversations/{id}/notification-mute`）を使う。

## 5. 同期と順序（Web / Mobile 共通）

- 順序はサーバー割当の `(created_at, message_id)` で決める。複数同時投稿も DB への insert 順で直列化し、クライアントはこの順序で表示する。
- 再接続・オフライン復帰時は、クライアントが保持する最終 `message_id` 以降の差分を既存の差分取得で取り直す（新規の全量取得はしない）。
- outbox は既存の `client_message_id` と pending dispatch を再利用する。送信の再試行は同じ `client_message_id` で行い、二重保存・二重 AI 起動をしない。
- ユーザー切替時は旧ユーザーの session を表示・配信しない（接続の session/user 紐付けを切り替える）。

## 6. 受入試験（合成 2 ユーザー）

- 人間送信が AI 不在・AI 実行中・AI 停止待ち・AI 失敗の各状態で即時保存・配信されること。
- 再送・再接続で保存と AI 起動が重複しないこと。
- 明示 @Agent 呼出し、単独 auto agent、複数 auto agent（起動なし）、agent 発言が AI を起動しないこと。
- 通知：自分の発言は通知なし、mute 中は通知のみ抑止（履歴・同期は継続）、アクセス剥奪後は配信・通知なし。
- オフライン復帰、別端末、ユーザー切替、unknown 送信者の回復、AI 障害・キャンセル中の人間送信。
- 既存の個人チャット・agent 機能の回帰保護（対象の既存試験を実行）。
- 追補の受入：選択 agent＝実行 agent（サービス境界・ルート境界の合成試験）、mention_fingerprint（A→B 再送は 409、完全同一は保存・AI とも 1 回）、通知配線（skipped / queued / WS 直接の各経路で 1 回、REST 経由の fan-out では重複なし）、配信時 ACL（保存後の mute・離脱で配信取消）。

## 7. ファイル分割と所有

- Lead（この契約の作成者）：`alembic/versions/*`（mute migration）、router 登録（`server.py` / `server_parts` の登録箇所）、`contracts/openapi/fastapi.json` 再生成と型生成の確認、統合と最終報告。
- Backend 担当：`src/api/routes/conversation_dispatch_routes.py`、`src/api/server_parts/chat_message_mixin.py`（応答対象選択まわり）、`src/services/conversation_response_target.py`（新設）、`tests/test_conversation_realtime_*.py`（新設）。
- Notifications 担当：`src/memory/models/notifications.py`（mute モデルのみ追加）、`src/services/conversation_notification_service.py`（新設）、通知ルート（新設ファイル、lead が登録）、`tests/test_conversation_notification_*.py`（新設）。migration ファイル自体は触らない。
- Web 担当：`frontend/src/hooks/use-websocket.ts`、`frontend/src/hooks/use-chat-websocket-events.ts`、`frontend/src/lib/chat-websocket-events.ts`、メッセージ一覧の ACK / AI 状態表示、mute 設定 UI、関連テスト。
- Mobile 担当：`mobile/src/features/conversation/*`（送信・タイムライン・生成イベント）、`mobile/src/lib/websocket.ts`、`mobile/src/sync/engine.ts`（差分まわり）、mute 設定 UI、関連テスト。

各担当は自分のファイルだけを触る。他担当のファイルに変更が必要なら lead へ報告し、lead が調整する。

## 8. 検証記録（受入）

- 独立PG受入（dots、2026-11-07 16:31 JST、TS 1794036692）：PostgreSQL 16.9 の専用使い捨てDBで 21/21 PASS。内容は全 migration graph 適用と単一 head `20261107_0002_notif_proj_null`、実通知 service 15 件、mute のユーザー分離・再接続、unique/FK/cascade 制約の実DB確認。305 source/migration hash は前後不変。証跡は `artifacts/verification/realtime-chat-pg-dots-final-20261107.json`。実DB・実LLM・ADB には触れていない。
- 0002 downgrade のデータ方針（運用上のロールバック時）：`downgrade()` は `notification_deliveries.project_id` を `nullable=False` に戻すだけで、データの扱いを含まない。upgrade 後に project なし共有 session の通知で `project_id IS NULL` の行が1件でも残っていると、downgrade は DB 側で失敗する。ロールバックを行う場合は、事前に `SELECT count(*) FROM notification_deliveries WHERE project_id IS NULL` が 0 であることを確認し、NULL 行がある場合は先に解消すること（当該行は一時的な配信記録であり、会話履歴から再導出できるため削除してよい。project を後付けで補完する方法もある）。NULL 行を残したままのロールバックは行わない。
- 実ブラウザQA（2026-11-07、使い捨てDB・合成2ユーザー）：オーナー側は PASS（ACK、ai_state 別表示、ミュート GET/PUT、コンソール error 0 件、通知 fan-out 1 行）。2人目（member）側は F1（共有会話を Web で開けない）・F2（開けても送信・ミュートが使えない）・F3（`muted_at` が約9時間ずれる）が未受入で、同 writer が是正と再QAを継続中。詳細はスレッド返信 TS 1794036575。
