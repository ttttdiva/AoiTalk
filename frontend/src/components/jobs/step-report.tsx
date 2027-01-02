"use client";

import { formatBytes } from "@/lib/utils";
import { ownerJobText, stripInternalIds } from "@/lib/job-display";

const labels: Record<string, string> = { answer: "回答", summary: "要約", text: "本文", change_result: "結果", nothing_to_change_reason: "変更不要の理由", checked_scope: "確認した範囲", deletion_candidates: "削除候補", kept: "残したもの", held: "保留", counts: "件数", deleted: "削除したもの", failed: "失敗", verification: "事後確認", path: "パス", evidence_path: "根拠のコピー", matched_destination_path: "一致した保存先", size: "サイズ", size_bytes: "サイズ", reason: "理由" };
const label = (key: string) => labels[key] ?? (/^[\u3040-\u30ff\u3400-\u9fff]/.test(key) ? key : "詳細");
const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value);
const bytes = (value: unknown) => typeof value === "number" ? value === 0 ? "0 B" : formatBytes(value) : "—";

export function parseOutput(text: unknown): Record<string, unknown> | null {
  if (typeof text !== "string") return null;
  const raw = text.trim().replace(/^```(?:json)?\s*\n/i, "").replace(/\n```\s*$/, "");
  try { const value: unknown = JSON.parse(raw); return object(value) ? value : null; } catch { return null; }
}

function Value({ value, name, depth }: { value: unknown; name: string; depth: number }) {
  if (value === null || value === undefined) return <>—</>;
  if (typeof value === "string") {
    if (name === "sha256") return <span title={value}>{value.slice(0, 12)}{value.length > 12 ? "…" : ""}</span>;
    const text = ownerJobText(name === "change_result" ? ({ changed: "変更した", nothing_to_change: "変更不要" } as Record<string, string>)[value] ?? value : value);
    return text.length > 180 ? <details><summary className="cursor-pointer break-all">{text.slice(0, 180)}…</summary><span className="whitespace-pre-wrap break-all">{text}</span></details> : <span className="whitespace-pre-wrap break-all">{text}</span>;
  }
  if (typeof value === "number" && (name === "size" || name === "size_bytes")) return <>{bytes(value)}</>;
  if (typeof value !== "object") return <>{String(value)}</>;
  if (depth > 6) return <>詳細は成果物を確認してください</>;
  if (Array.isArray(value)) {
    if (!value.length) return <>なし</>;
    const rows = value.filter(object);
    const keys = rows.length ? Object.keys(rows[0]) : [];
    if (rows.length === value.length && keys.length && rows.every(row => Object.keys(row).length === keys.length && keys.every(key => key in row))) return <div className="max-w-full overflow-x-auto"><table className="min-w-[36rem] text-left text-xs"><thead><tr>{keys.map(key => <th className="pr-3 align-top" key={key}>{label(key)}</th>)}</tr></thead><tbody>{rows.map((row, i) => <tr key={i}>{keys.map(key => <td className="pr-3 align-top" key={key}><Value value={row[key]} name={key} depth={depth + 1} /></td>)}</tr>)}</tbody></table></div>;
    return <ul className="list-inside list-disc">{value.map((item, i) => <li key={i}><Value value={item} name={name} depth={depth + 1} /></li>)}</ul>;
  }
  return <dl className="grid min-w-0 grid-cols-[minmax(0,35%)_minmax(0,1fr)] gap-x-2 gap-y-1">{Object.entries(value).map(([key, item]) => <div className="contents" key={key}><dt className="min-w-0 break-all text-muted-foreground">{label(key)}</dt><dd className="min-w-0"><Value value={item} name={key} depth={depth + 1} /></dd></div>)}</dl>;
}

export function StepReport({ data }: { data: Record<string, unknown>; raw?: string }) {
  return <div className="min-w-0 max-w-full space-y-1 overflow-hidden text-xs"><Value value={stripInternalIds(data)} name="" depth={0} /></div>;
}

export function MeasuredFacts({ value }: { value: unknown }) {
  if (!object(value)) return null;
  const scopes = ([['write', '書き込み先'], ['read', '読み取り先']] as const).filter(([key]) => object(value[key]));
  const approvalDetails = object(value.approval) ? value.approval : null;
  const approval = approvalDetails && object(approvalDetails.counts) ? approvalDetails.counts : null;
  const modified = Array.isArray(approvalDetails?.unapproved_modified) ? approvalDetails.unapproved_modified : [];
  const excluded = Array.isArray(value.excluded_directories) ? value.excluded_directories.filter((name): name is string => typeof name === 'string') : [];
  return <section className="min-w-0 max-w-full space-y-1 overflow-hidden text-xs" aria-label="確認結果"><p className="font-medium">確認結果</p>{scopes.length > 0 && <div className="max-w-full overflow-x-auto"><table className="text-left"><thead><tr><th className="pr-2">範囲</th><th className="pr-2">操作</th><th className="pr-2">件数</th><th>サイズ</th></tr></thead><tbody>{scopes.flatMap(([key, scope]) => {
    const part = value[key] as Record<string, unknown>; const counts = object(part.counts) ? part.counts : {}; const sizes = object(part.bytes) ? part.bytes : {};
    return ([['deleted', '削除'], ['added', '追加'], ['modified', '変更']] as const).map(([kind, text]) => <tr key={`${key}-${kind}`}><td className="pr-2">{scope}</td><td className="pr-2">{text}</td><td className="pr-2">{typeof counts[kind] === 'number' ? counts[kind] as number : '—'}</td><td>{bytes(sizes[kind])}</td></tr>);
  })}</tbody></table></div>}{!scopes.length && !approval && !modified.length && !excluded.length && <p>測定は未実施です</p>}{approval && <table className="text-left"><tbody>{([['deleted', '承認どおり削除'], ['remaining', '承認されたのに残っている'], ['violations', '承認外の削除・読み取り専用領域の削除・変更'], ['unapproved_modified', '承認の一覧に無い変更']] as const).map(([key, text]) => <tr key={key}><th className="pr-2 font-normal">{text}</th><td>{typeof approval[key] === 'number' ? approval[key] as number : '—'} 件</td></tr>)}</tbody></table>}{modified.length > 0 && <details><summary className="cursor-pointer">承認の一覧に無い変更の一覧</summary><ul className="list-inside list-disc">{modified.map((item, index) => <li className="break-all" key={index}>{object(item) && typeof item.absolute_path === "string" ? item.absolute_path : typeof item === "string" ? item : "不明"}</li>)}</ul></details>}{excluded.length > 0 && <p className="break-words text-muted-foreground">実測から除外: {excluded.join("、")}</p>}</section>;
}
