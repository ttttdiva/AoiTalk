"""CrowdWorks の道具に対する、依頼文の解釈の特則(個人版だけ)。

``src.llm.tool_policy`` の変更禁止の判定に、次の2点を足す。

- ``crowdworks_read_job`` は内部への保存を伴うので、読み取りや保存の禁止を尊重する。
- 「モデルや権限の設定は変えない」という限定付きの禁止は、内部の下書き作成の依頼を妨げない。
"""
from __future__ import annotations

import re

from ...llm import tool_policy
from . import TOOL_NAMES

# Only named configuration subjects can scope this exception.  Mask the
# smallest complete prohibition, leaving neighbouring restrictions visible.
_CW_CONFIG_SUBJECT = r"(?:モデル|model|policy|ポリシー|権限|permissions?)(?:設定)?"
_CW_SCOPED_CONFIG_BAN = re.compile(
    r"(?<![A-Za-z0-9_])" + _CW_CONFIG_SUBJECT
    + r"(?:\s*[/／・、,]\s*" + _CW_CONFIG_SUBJECT + r")*"
    + r"(?:は|を)?\s*(?:変更|更新)(?:は|を)?(?:しないでください|しない|禁止|不可|せず)"
    r"|\b(?:do\s+not|don't|dont|never)\s+(?:change|update|modify)\s+"
    r"(?:the\s+)?" + _CW_CONFIG_SUBJECT
    + r"(?:\s*(?:,|/|and)\s*(?:the\s+)?" + _CW_CONFIG_SUBJECT + r")*"
    + r"(?=\s*(?:[.;；\n]|$))",
    re.IGNORECASE,
)
_CW_INTERNAL_REQUEST = re.compile(r"内部|\binternal\b", re.IGNORECASE)
_CW_DRAFT_REQUEST = re.compile(r"draft|ドラフト|下書き|proposed|承認待ち", re.IGNORECASE)
_CW_PREPARE_REQUEST = re.compile(r"作成|準備|進め|\b(?:create|prepare)\b", re.IGNORECASE)
_CW_QA_REQUEST = re.compile(r"(?<![A-Za-z0-9_])qa(?![A-Za-z0-9_])", re.IGNORECASE)
_CW_OTHER_BAN = re.compile(
    r"read[\s_-]*only|読み取り専用|停止|中止|止めて|実行しない|実行(?:は|を)?禁止"
    r"|ツール.{0,12}(?:禁止|しない|不可)|crowdworks_\w+.{0,12}(?:禁止|しない|不可)"
    r"|\b(?:stop|cancel)\b|\b(?:do not|don't|never)\s+(?:use|call)\b",
    re.IGNORECASE,
)


def _internal_proposal_with_scoped_policy_ban(text: str, tool_name: str) -> bool:
    """Separate named configuration bans from an explicit internal CW request."""
    if tool_name not in TOOL_NAMES:
        return False
    request = tool_policy._extract_effective_user_request(text)
    # Steering may revoke the original request; do not infer permission from it.
    if "Human steering update:" in request or "追加指示:" in request:
        return False
    remaining, count = _CW_SCOPED_CONFIG_BAN.subn(" ", request)
    if not count or _CW_OTHER_BAN.search(remaining) or tool_policy.mutation_execution_forbidden(remaining):
        return False
    # Require a positive, bounded internal preparation instruction in one
    # sentence. A prohibition mentioning a draft is not an authorization.
    for sentence in re.split(r"[。;；\n]", remaining):
        if (
            _CW_INTERNAL_REQUEST.search(sentence)
            and _CW_DRAFT_REQUEST.search(sentence)
            and _CW_PREPARE_REQUEST.search(sentence)
            and _CW_QA_REQUEST.search(sentence)
            and not tool_policy.mutation_execution_forbidden(sentence)
            and not re.search(r"(?:作成|準備|進め).{0,12}(?:禁止|しない|不可)|\b(?:do not|don't|never)\s+(?:create|prepare)\b", sentence, re.IGNORECASE)
        ):
            return True
    return False


_CW_CACHE_BAN = re.compile(
    r"(?:内部|internal|cache|キャッシュ|sourcesnapshot|保存)"
    r"[^。;；\n]{0,50}(?:禁止|不許可|未承認|保留|しない|しません|していない|"
    r"していません|されていない|されていません|認めない|認めません|書き込まない|行わない|"
    r"不可|撤回|取り消|不要|なし)"
    r"|(?:no|without|do not|don't|never)\s+"
    r"(?:internal\s+)?(?:cache|caching|storage|saving)",
    re.IGNORECASE,
)


_CW_READ_BAN = re.compile(
    r"(?:(?:案件|求人)[^。;；\n]{0,20}(?:読|取得|確認)|read_job|読み取り|閲覧)[^。;；\n]{0,35}"
    r"(?:禁止|しない|しません|まない|みません|ないで|必要はありません|必要はない|不可|不要|撤回)",
    re.IGNORECASE,
)


def _read_scoped_request(request: str) -> str:
    def mask_external(match: re.Match[str]) -> str:
        # A shared prohibition in a mixed list also applies to the preceding
        # internal subject; retain it for the read/cache constraint checks.
        prefix = request[:match.start()]
        if re.search(
            r"(?:内部[^。;；\n、,/／・]{0,20}(?:保存|書き込み|変更)|"
            r"(?:案件|求人)[^。;；\n、,/／・]{0,20}(?:取得|確認|読む|読取|読み取り|閲覧)|"
            r"全変更|キャッシュ|cache|sourcesnapshot|保存|閲覧|read_job)\s*[/／・、,]\s*$",
            prefix, re.IGNORECASE,
        ):
            return "禁止"
        return " "

    return tool_policy._EXTERNAL_BAN.sub(mask_external, request)

def request_gate(
    *, text: str, request: str, tool_name: str, mutation: bool, task_mode: str | None,
) -> "tool_policy.RequestGate":
    reads_job = tool_name == "crowdworks_read_job"
    scoped = _read_scoped_request(request) if reads_job else ""
    waived = _internal_proposal_with_scoped_policy_ban(text, tool_name)
    reason = None
    if mutation and reads_job:
        if _CW_CACHE_BAN.search(scoped) or _CW_READ_BAN.search(scoped) or _CW_OTHER_BAN.search(scoped):
            reason = "the user explicitly prohibited the read or its internal storage"
        elif (task_mode == "mutate"
                and tool_policy.mutation_execution_forbidden("User request:\n" + scoped)
                and not waived):
            reason = "the user explicitly prohibited mutation"
    return tool_policy.RequestGate(
        reason=reason, ban_text="User request:\n" + scoped if reads_job else text, ban_waived=waived,
    )
