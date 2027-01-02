"""受注した開発案件の「変更範囲」を、制作開始前の基準から実測する。

独立 QA が「このファイルは変更しない」といった条件を判定するには、制作が始まる前の source の状態（基準）と、
いまの状態の差が要る。担当の自己申告は根拠にしない。

* ``take_baseline``: 制作前のファイル一覧・sha256・本文を基準として保存する（何度呼んでも最初の基準を上書きしない）。
* ``measure``: いまの source との差（追加・変更・削除・不変のファイルと差分）を返す。

ここは標準ライブラリだけの関数（DB・ネットワークなし）。
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from src.jobs.types import ContextDocument

#: 成果ではない、依存・キャッシュ・ビルド生成物のディレクトリ（ハッシュ・基準・差分に入れない）。
EXCLUDED_DIRS = frozenset({
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "dist", "build", ".next", "out", "target", "coverage", ".tox", ".aoitalk", ".gradle", ".dart_tool",
})
_IGNORED_SUFFIXES = (".pyc", ".pyo", ".log")

MANIFEST_NAME = "manifest.json"
FILES_DIR = "files"
MAX_FILES = 5000
#: 基準に内容を写すテキストファイルの上限（1 ファイル）と、基準全体の上限。超えたら sha256 だけ残す（差分は出せない）。
MAX_COPY_BYTES = 512 * 1024
MAX_BASELINE_BYTES = 24 * 1024 * 1024
#: 実測の証拠に載せる差分の上限（1 ファイル・全体）と、不変ファイルの列挙の上限。
MAX_DIFF_CHARS_PER_FILE = 5000
MAX_DIFF_CHARS_TOTAL = 18000
MAX_LISTED = 60
_FIT_NOTE = "\n…（証拠の大きさの上限で省略）"

SCOPE_RULE = (
    "以下は、制作が始まる前の source（基準）と、いまの source を、システムが実測して比べた結果です。担当の自己申告ではなく、"
    "確認済みの事実として扱ってください（追加・変更・削除したファイルと各 sha256、変更ファイルの差分、変更されていないファイルの sha256）。"
    "「このファイルは変更しない」「変更は〇〇のみ」といった条件は、この実測で判定してください（変更されていないファイルは"
    "『変更されていないファイル』に、基準と同じ sha256 で載っています）。担当が成果の本文で述べた変更・内容を、この実測と照合して判定し、"
    "実測と食い違う記載は差し戻してください。差分に載っている内容そのものを「担当の申告だから確認できない」と差し戻さないでください。"
    "この実測に載らない条件（実行環境・外部サービスの状態・口頭の約束など）は、測定手段が無い条件です。差し戻さず、"
    "unverified に {condition, reason} として挙げ、summary にも「未検証」と書いてください。"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(path: Path) -> str | None:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _is_text(data: bytes) -> bool:
    return b"\0" not in data[:4096]


def iter_source_files(root: Path) -> Iterable[tuple[str, Path]]:
    """``(root からの相対パス, 実パス)``。依存・生成物を除き、決定的な順序で返す。"""

    root = Path(root)
    for current, directories, names in os.walk(root):
        directories[:] = sorted(name for name in directories if name not in EXCLUDED_DIRS)
        for name in sorted(names):
            if name.endswith(_IGNORED_SUFFIXES):
                continue
            path = Path(current) / name
            yield path.relative_to(root).as_posix(), path


def snapshot(root: Path) -> dict[str, dict[str, Any]]:
    """``{相対パス: {"sha256", "size"}}``。読めないファイルは sha256 を ``None`` にして残す。"""

    files: dict[str, dict[str, Any]] = {}
    for relative, path in iter_source_files(root):
        if len(files) >= MAX_FILES:
            break
        try:
            size = path.stat().st_size
        except OSError:
            size = None
        files[relative] = {"sha256": _sha256(path), "size": size}
    return files


def _baseline_manifest(baseline_dir: Path) -> dict[str, Any] | None:
    try:
        value = json.loads((Path(baseline_dir) / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and isinstance(value.get("files"), dict) else None


def take_baseline(root: Path, baseline_dir: Path, *, job_id: str, stage: str) -> dict[str, Any]:
    """制作が始まる前の source を基準として保存し、manifest を返す。すでに基準があれば、それをそのまま返す。

    基準は決定的に・一度だけ記録する（再試行・修正の Attempt で、制作後の状態を基準にしてしまわない）。
    ``stage`` は記録した工程（``preflight`` が通常。それ以外は制作の前に基準が無かったときの補い）。
    """

    baseline_dir = Path(baseline_dir)
    existing = _baseline_manifest(baseline_dir)
    if existing is not None:
        return existing
    root = Path(root)
    files = snapshot(root)
    copied_bytes = 0
    truncated = len(files) >= MAX_FILES
    staging = baseline_dir.with_name(baseline_dir.name + ".partial")
    shutil.rmtree(staging, ignore_errors=True)
    (staging / FILES_DIR).mkdir(parents=True, exist_ok=True)
    for relative, info in files.items():
        info["copied"] = False
        size = info.get("size")
        if info.get("sha256") is None or size is None or size > MAX_COPY_BYTES or copied_bytes + size > MAX_BASELINE_BYTES:
            continue
        try:
            data = (root / relative).read_bytes()
        except OSError:
            continue
        if not _is_text(data) or hashlib.sha256(data).hexdigest() != info["sha256"]:
            continue
        target = staging / FILES_DIR / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        info["copied"] = True
        copied_bytes += len(data)
    digest = hashlib.sha256(json.dumps(
        {relative: info["sha256"] for relative, info in files.items()}, sort_keys=True).encode("utf-8")).hexdigest()
    manifest = {"version": 1, "job_id": str(job_id), "stage": stage, "taken_at": _now(), "tree_sha256": digest,
                "truncated": truncated, "files": files}
    (staging / MANIFEST_NAME).write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    try:
        os.replace(staging, baseline_dir)
    except OSError:
        # 同時に別の呼び出しが先に作った。先にできた基準を採用する。
        shutil.rmtree(staging, ignore_errors=True)
        existing = _baseline_manifest(baseline_dir)
        if existing is None:
            raise
        return existing
    return manifest


def _diff(before: str, after: str, path: str) -> str:
    lines = difflib.unified_diff(before.splitlines(), after.splitlines(), fromfile=f"a/{path}", tofile=f"b/{path}", lineterm="", n=2)
    return "\n".join(lines)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n…（{len(text) - limit} 文字を省略）"


def measure(root: Path, baseline_dir: Path) -> dict[str, Any]:
    """いまの source を基準と比べた実測。基準が無ければ ``available=False``（比べられない。推測しない）。"""

    manifest = _baseline_manifest(baseline_dir)
    if manifest is None:
        return {"available": False, "reason": "baseline_missing"}
    root = Path(root)
    before: dict[str, Mapping[str, Any]] = manifest["files"]
    after = snapshot(root)
    added, modified, deleted, unchanged = [], [], [], []
    remaining_total = MAX_DIFF_CHARS_TOTAL
    for relative in sorted(set(before) | set(after)):
        old, new = before.get(relative), after.get(relative)
        if old is None:
            entry: dict[str, Any] = {"path": relative, "sha256": new["sha256"], "size": new["size"]}
            data = _read_text(root / relative)
            if data is not None and remaining_total > 0:
                entry["content"] = _clip(data, min(MAX_DIFF_CHARS_PER_FILE, remaining_total))
                remaining_total -= len(entry["content"])
            added.append(entry)
        elif new is None:
            deleted.append({"path": relative, "before_sha256": old.get("sha256")})
        elif old.get("sha256") != new.get("sha256"):
            entry = {"path": relative, "before_sha256": old.get("sha256"), "after_sha256": new["sha256"], "size": new["size"]}
            previous = _read_baseline_text(baseline_dir, relative) if old.get("copied") else None
            current = _read_text(root / relative)
            if previous is not None and current is not None and remaining_total > 0:
                text = _clip(_diff(previous, current, relative), min(MAX_DIFF_CHARS_PER_FILE, remaining_total))
                entry["diff"] = text
                remaining_total -= len(text)
            elif previous is None:
                entry["diff_unavailable"] = "基準の内容を保存していません（大きいファイルまたはバイナリ）"
            modified.append(entry)
        else:
            unchanged.append({"path": relative, "sha256": old.get("sha256")})
    return {
        "available": True, "baseline_taken_at": manifest.get("taken_at"), "baseline_stage": manifest.get("stage"),
        "baseline_tree_sha256": manifest.get("tree_sha256"), "baseline_files": len(before), "current_files": len(after),
        "truncated": bool(manifest.get("truncated")) or len(after) >= MAX_FILES,
        "added": added, "modified": modified, "deleted": deleted, "unchanged": unchanged,
        "changed_paths": [entry["path"] for entry in (*added, *modified)] + [entry["path"] for entry in deleted],
    }


def _read_text(path: Path) -> str | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return data.decode("utf-8", "replace") if _is_text(data) else None


def _read_baseline_text(baseline_dir: Path, relative: str) -> str | None:
    return _read_text(Path(baseline_dir) / FILES_DIR / relative)


def _prioritized(unchanged: list[Mapping[str, Any]], scope: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """変更しないと指定されたファイルを先頭にした、変更されていないファイルの並び（上限で切られても証拠に残る）。"""

    names = {str(path) for path in (scope.get("constraints") or {}).get("protected") or []}
    first = [entry for entry in unchanged if entry["path"] in names or any(entry["path"].endswith("/" + name) for name in names)]
    return first + [entry for entry in unchanged if entry not in first]


#: 証拠 artifact（JSON。Job の artifact は 64 KiB まで）へ入れる、変更されていないファイルの最大件数。
MAX_EVIDENCE_UNCHANGED = 150


def evidence_payload(scope: Mapping[str, Any]) -> dict[str, Any]:
    """証拠 artifact（JSON）へ入れる形。差分は上限つき、変更されていないファイルは sha256 だけで上限つき（全体は件数とツリー sha256）。"""

    if not scope.get("available"):
        return {"available": False, "reason": scope.get("reason")}
    payload = {key: scope[key] for key in ("available", "baseline_taken_at", "baseline_stage", "baseline_tree_sha256",
                                           "baseline_files", "current_files", "truncated", "added", "modified", "deleted",
                                           "changed_paths", "constraints", "violations") if key in scope}
    unchanged = _prioritized(list(scope.get("unchanged") or []), scope)
    payload["unchanged_count"] = len(unchanged)
    payload["unchanged"] = unchanged[:MAX_EVIDENCE_UNCHANGED]
    return payload


def fit_evidence(evidence: dict[str, Any], limit_bytes: int) -> dict[str, Any]:
    """証拠 JSON（``build/test`` の結果と ``change_scope``）を、``limit_bytes``（UTF-8）に収める。

    切り詰める順: コマンド出力の末尾 → 差分・追加ファイルの内容 → 変更されていないファイルの列挙。
    変更したファイルの一覧・各 sha256・違反・変更しないと指定されたファイルの sha256 は最後まで残す。
    """

    def size() -> int:
        return len(json.dumps(evidence, ensure_ascii=False, sort_keys=True).encode("utf-8"))

    if size() <= limit_bytes:
        return evidence
    for item in evidence.get("commands") or []:
        item["output_tail"] = str(item.get("output_tail") or "")[-500:]
    scope = evidence.get("change_scope") if isinstance(evidence.get("change_scope"), dict) else None
    if size() <= limit_bytes or scope is None:
        return evidence
    for limit in (1500, 400, 0):
        for entry in scope.get("modified") or []:
            if isinstance(entry.get("diff"), str):
                if limit:
                    entry["diff"] = entry["diff"][:limit] + _FIT_NOTE
                else:
                    entry.pop("diff", None)
                    entry["diff_unavailable"] = "証拠の大きさの上限で省略しました（sha256 は上の通り）"
        for entry in scope.get("added") or []:
            if isinstance(entry.get("content"), str):
                if limit:
                    entry["content"] = entry["content"][:limit]
                else:
                    entry.pop("content", None)
        if size() <= limit_bytes:
            return evidence
    unchanged = scope.get("unchanged") or []
    for keep in (60, 10):
        scope["unchanged"] = unchanged[:keep]
        if size() <= limit_bytes:
            break
    return evidence


def scope_summary(scope: Mapping[str, Any]) -> str:
    """レビューへ渡す実測の本文（Markdown）。"""

    if not scope.get("available"):
        return ("## 変更範囲の実測（基準なし）\n- 制作開始前の基準を記録できていないため、変更範囲は実測できていません"
                f"（{scope.get('reason')}）。ファイルが変更されていないことは、この証拠からは判定できません（未検証）。")
    lines = [
        "## 変更範囲の実測（制作開始前の基準との比較）",
        f"- 基準: {scope.get('baseline_taken_at')}（{scope.get('baseline_stage')} で記録。ファイル {scope.get('baseline_files')} 件、"
        f"ツリー sha256 {str(scope.get('baseline_tree_sha256'))[:16]}…）／いま: ファイル {scope.get('current_files')} 件",
    ]
    if scope.get("truncated"):
        lines.append(f"- 注意: ファイル数が上限（{MAX_FILES}）を超えたため、一部は実測に含まれていません。")
    changed = scope.get("changed_paths") or []
    lines.append("- 変更したファイル: " + (("、".join(changed[:MAX_LISTED]) + (f" ほか{len(changed) - MAX_LISTED}件" if len(changed) > MAX_LISTED else "")) if changed else "なし"))
    for entry in scope.get("added") or []:
        lines.append(f"### 追加: {entry['path']}（sha256 {entry['sha256']}、{entry['size']} バイト）")
        if entry.get("content") is not None:
            lines.append("```\n" + entry["content"] + "\n```")
    for entry in scope.get("modified") or []:
        lines.append(f"### 変更: {entry['path']}（sha256 {entry.get('before_sha256')} → {entry.get('after_sha256')}）")
        if entry.get("diff"):
            lines.append("```diff\n" + entry["diff"] + "\n```")
        elif entry.get("diff_unavailable"):
            lines.append(f"（差分なし: {entry['diff_unavailable']}）")
    for entry in scope.get("deleted") or []:
        lines.append(f"### 削除: {entry['path']}（基準の sha256 {entry.get('before_sha256')}）")
    unchanged = _prioritized(list(scope.get("unchanged") or []), scope)
    lines.append(f"### 変更されていないファイル（{scope.get('unchanged_count', len(unchanged))} 件。基準と同じ sha256）")
    for entry in unchanged[:MAX_LISTED]:
        lines.append(f"- {entry['path']} sha256 {entry['sha256']}")
    total = int(scope.get("unchanged_count", len(unchanged)))
    if total > MAX_LISTED:
        lines.append(f"- ほか {total - MAX_LISTED} 件（変更されていないことは、基準のツリー sha256 と変更ファイルの一覧から分かる）")
    return "\n".join(lines)


def scope_document(scope: Mapping[str, Any]) -> ContextDocument:
    return ContextDocument("change_scope", "変更範囲の実測（制作開始前の基準との比較。システムが実測）",
                           SCOPE_RULE + "\n\n" + scope_summary(scope))


# --------------------------------------------------------------------------- #
# 変更してよい範囲・してはいけないファイル（依頼から読む）
# --------------------------------------------------------------------------- #

def change_constraints(declaration: Any, *, source_text: str) -> dict[str, Any] | None:
    """Validate model-declared file constraints against exact quoted source.

    No request prose is interpreted here. None means the declaration is
    absent or invalid, not that the original request has no constraints.
    """
    from pathlib import PurePosixPath, PureWindowsPath
    if not isinstance(declaration, Mapping) or set(declaration) != {"protected", "allowed_only"}:
        return None
    result: dict[str, Any] = {"protected": [], "allowed_only": [], "evidence": []}
    for key in ("protected", "allowed_only"):
        rows = declaration[key]
        if not isinstance(rows, list) or len(rows) > 20:
            return None
        for row in rows:
            if not isinstance(row, Mapping) or set(row) != {"path", "evidence"}:
                return None
            path, evidence = row["path"], row["evidence"]
            if not isinstance(path, str) or not isinstance(evidence, str):
                return None
            if not path or len(path) > 512 or not evidence or len(evidence) > 2000:
                return None
            if path not in evidence or evidence not in source_text:
                return None
            relative = path.replace(chr(92), "/")
            parts = PurePosixPath(relative).parts
            if (not parts or any(part == ".." for part in parts)
                    or PurePosixPath(relative).is_absolute()
                    or PureWindowsPath(path).drive
                    or any(ord(char) < 32 for char in path)):
                return None
            if relative not in result[key]:
                result[key].append(relative)
            if evidence not in result["evidence"]:
                result["evidence"].append(evidence)
    return result


def constraint_violations(scope: Mapping[str, Any], constraints: Mapping[str, Any]) -> list[dict[str, str]]:
    """実測が、依頼の変更範囲（変更禁止・許可の範囲）に反しているか。反していれば ``[{"path", "reason"}]``。

    基準が無い（実測できない）ときは判定しない（空）。それは差し戻しではなく「未検証」。
    """

    if not scope.get("available"):
        return []
    violations: list[dict[str, str]] = []
    protected = {str(path) for path in constraints.get("protected") or []}
    allowed = {str(path) for path in constraints.get("allowed_only") or []}

    def matches(path: str, names: set[str]) -> bool:
        return path in names or any(path.endswith("/" + name) for name in names)

    for kind, entries in (("modified", scope.get("modified") or []), ("deleted", scope.get("deleted") or [])):
        for entry in entries:
            path = entry["path"]
            if matches(path, protected):
                violations.append({"path": path, "reason": "変更しないと指定されたファイルが" + ("変更されました" if kind == "modified" else "削除されました")})
            elif allowed and not matches(path, allowed):
                violations.append({"path": path, "reason": f"変更してよいのは {', '.join(sorted(allowed))} のみと指定されていますが、既存のファイルが"
                                   + ("変更されました" if kind == "modified" else "削除されました")})
    return violations


__all__ = [
    "EXCLUDED_DIRS",
    "SCOPE_RULE",
    "change_constraints",
    "constraint_violations",
    "evidence_payload",
    "fit_evidence",
    "iter_source_files",
    "measure",
    "scope_document",
    "scope_summary",
    "snapshot",
    "take_baseline",
]
