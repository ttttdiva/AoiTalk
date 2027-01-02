from __future__ import annotations

from dataclasses import replace

_FIXED_KINDS = frozenset({
    "continuation", "plan_rules", "review_rules", "review_criteria", "deliverable_rules", "autonomy",
    "operation_boundaries",
    "readonly_handoff",
    "deletion_approval", "approved_deletion_list", "autonomous_verified_paths",
    "revision_verification", "change_review", "change_report", "in_place_facts",
    "candidate_facts", "review_feedback", "review_history", "workspace_facts",
})
_MEMORY_KINDS = frozenset({"memory", "project_memory"})
_EARLY_TRIM_KINDS = frozenset({"producer_capabilities", "measurements", "tool_calls"})
_TRIM_NOTICE = "※ 入力の上限のため、一部の資料を省略・短縮しています。"
_OMISSION = "\n…（長いため中略。全文は仕事の記録に在ります）…\n"


def _prefix(text: str, size: int, measure) -> str:
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if measure(text[:mid]) <= size:
            low = mid
        else:
            high = mid - 1
    return text[:low]


def _shorten(text: str, keep: int, measure) -> str:
    head = _prefix(text, int(keep * 0.7), measure)
    # Keep at least the requested amount, rounding outward at character boundaries.
    target = keep - measure(head)
    low, high = 0, len(text)
    while low < high:
        mid = (low + high) // 2
        if measure(text[mid:]) >= target:
            low = mid + 1
        else:
            high = mid
    tail = text[max(0, low - 1):] if target else ""
    return head + _OMISSION + tail


def fit_documents(fixed_size: int, documents: list, limit: int, *, measure) -> list | None:
    """Fit formatted documents, including their separators, into the byte budget."""
    docs = list(documents)
    def size(items):
        return fixed_size + sum(measure(f"[{d.kind}: {d.title}]\n{d.text}") + measure("\n\n") for d in items)
    if size(docs) <= limit:
        return docs
    for i in range(len(docs) - 1, -1, -1):
        if docs[i].kind in _MEMORY_KINDS:
            del docs[i]
            if size(docs) <= limit:
                return docs
    for i, doc in enumerate(docs):
        if doc.kind in _EARLY_TRIM_KINDS and measure(doc.text) > 1000:
            docs[i] = replace(doc, text=_prefix(doc.text, 1000, measure))
            if size(docs) <= limit:
                return docs
    candidates = [i for i, d in enumerate(docs) if d.kind not in _FIXED_KINDS
                  and measure(d.text) > 2000]
    def scaled(ratio):
        result = list(docs)
        for i in candidates:
            doc = docs[i]
            length = measure(doc.text)
            keep = max(2000, int(length * ratio))
            shortened = _shorten(doc.text, keep, measure)
            if measure(shortened) < length:
                result[i] = replace(doc, text=shortened)
        return result
    smallest = scaled(0)
    if size(smallest) > limit:
        return None
    low, high = 0.0, 1.0
    for _ in range(30):
        mid = (low + high) / 2
        if size(scaled(mid)) <= limit:
            low = mid
        else:
            high = mid
    return scaled(low)
