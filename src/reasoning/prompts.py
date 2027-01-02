"""Prompt templates used by the reasoning subsystem."""

COMPLEXITY_EVALUATION_PROMPT = """
Evaluate the complexity of the following user request.

User input: {user_input}

利用可能なツール:
{available_tools}

Score each factor from 0 to 1, one per line.
multi_tool: score
dependencies: score
conditional: score
data_transformation: score
"""


TASK_DECOMPOSITION_PROMPT = """
Break the following user request into concrete execution steps.

User input: {user_input}

利用可能なツール:
{available_tools}

Conversation context:
{context}

One line per step. Separate multiple tools or dependencies with commas.
Step: id | description | tools | prerequisite ids | expected output
"""


# ツール選択の指示のうち、追加機能がある配布でだけ足す行。
_MEDIA_GUIDE = ""
# edition:personal begin media
_MEDIA_GUIDE = "- 画像生成やYouTube/NicoNico再生には `media_assistant` を使う。\n"
# edition:personal end media

TOOL_SELECTION_PROMPT = """
Select the most appropriate tools for the task below.

Task description: {task_description}
Task type: {task_type}

利用可能なツール:
{available_tools_with_descriptions}

Selection rules:
- 情報検索には `search_past_chats` またはWeb検索を使う。
- タスク/TODO、案件情報Docs、内部 WBS.dbtable、
  follow-up planning には `list_project_information`、`list_record_tables`、
  `get_upcoming_wbs_tasks`、`create_record_table`、`append_record_rows`、
  `create_task`、`patch_project_information_doc` などの直toolを使う。
  外部WBS Excelを内部 WBS.dbtable に取り込む時だけ `sync_wbs_tasks` を使う。
- 案件情報Docsを書く前に `list_project_information` で正本を読み、既存見出しを尊重して
  `patch_project_information_doc` の section_heading / operation / change_summary /
  source_refs_json を使う。根拠のない断定は本文ではなく要確認またはQ&A candidateに回す。
- ローカルファイル作業には `search_files`、`list_directory`、
  `read_file` などの直filesystem toolを使う。
- 時刻、天気、計算には `get_current_time`、`get_weather_info`、`calculate` を使う。
__MEDIA_GUIDE__- インストール済みskillが適切な場合だけ `invoke_skill` を使う。

One line per tool: Tool: tool_name
"""


TOOL_SELECTION_PROMPT = TOOL_SELECTION_PROMPT.replace("__MEDIA_GUIDE__", _MEDIA_GUIDE)


STEP_EXECUTION_PROMPT = """
Execute the following step with the required tools.

Step: {step_description}
Required tools: {required_tools}

Previous step results:
{previous_results}

Shared context:
{shared_context}
"""


RESPONSE_GENERATION_PROMPT = """
Generate the final user-facing response from the execution results.

Original user input: {user_input}

Execution plan:
{execution_plan}

Execution results:
{execution_results}

Response requirements:
1. Answer the user's request directly.
2. Summarize important results clearly.
3. Mention errors only when relevant.
4. Use concrete facts rather than vague statements.
"""


ERROR_RECOVERY_PROMPT = """
One execution step failed. Propose a recovery plan.

Failed step: {failed_step}
Error: {error_message}
利用可能なツール: {available_tools}

Describe the alternative approach and its steps briefly.
"""


PROGRESS_TEMPLATES = {
    "analyzing": "Analyzing the task...",
    "planning": "Building an execution plan...",
    "plan_display": """Execution plan:
{plan_steps}""",
    "executing": "Executing steps... ({current}/{total})",
    "steering_applied": "追加指示を反映します",
    "step_complete": "Completed: {step_description}",
    "step_failed": "Failed: {step_description}: {error}",
    "complete": "Done: {summary}",
    "partial_complete": "Partially complete: {summary}",
}


def format_plan_steps(steps):
    """Format execution plan steps for display."""
    formatted = []
    for i, step in enumerate(steps, 1):
        deps = f" (dependencies: {', '.join(step.dependencies)})" if step.dependencies else ""
        formatted.append(f"  {i}. {step.description}{deps}")
    return "\n".join(formatted)


def format_execution_results(results):
    """Format execution results for display."""
    formatted = []
    for step_id, result in results.items():
        if result.success:
            formatted.append(f"- {step_id}: success")
        else:
            formatted.append(f"- {step_id}: failed ({result.error})")
    return "\n".join(formatted)
