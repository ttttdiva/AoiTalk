# Agent ドメインモデル

Agent は名前・所有者・状態を持つ主体で、AgentRevision はその指示、道具、実行経路、予算を固定した版である。通常のチャットは所有者の Aoi に束縛され、各ターンは AgentRun として記録される。AgentMemory は Agent 固有の長期記憶である。

[仕事のチャット](chat.md) は `conversation_sessions`（`context.surface="chat"`）に保存する。`kanban_cards.chat_id` がその会話を指し、仕事の依頼元・状態・タスク・要約を持つ。`conversation_id` は依頼元の会話を指す。担当は `chat_members`、1回の作業は `chat_turns`、担当へ渡す入力と各発言の配達状況は `chat_inputs` と `chat_deliveries` に記録する。

旧構成の `agent_jobs`・`agent_work_items` などの表は、過去の記録として DB に残る。読み書きするコードは無い。
