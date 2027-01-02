"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { pyFetch } from "./llm-model-section-types";
import { describeSettingsSaveError } from "@/components/settings/settings-connection";

/** `compact` renders the map panel's small button; the default is the settings card version. */
export function GptDotsStatus({ compact = false }: { compact?: boolean } = {}) {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState("");
  const check = async () => {
    setBusy(true); setResult("");
    try {
      const response = await pyFetch<{ ok: boolean; message: string }>("/settings", { method: "PATCH", body: JSON.stringify({ key: "gpt_dots.test", value: true }) });
      setResult(response.message);
    } catch (error) { setResult(describeSettingsSaveError(error, "Slack の接続を確認できませんでした。")); }
    finally { setBusy(false); }
  };
  if (compact) return <span className="am-inline-action" aria-label="GPT dots の Slack 状態">
    <button type="button" className="tb-btn" disabled={busy} onClick={() => void check()}>{busy ? "確かめています…" : "接続を確かめる"}</button>
    {result && <span role="status" className="hint">{result}</span>}
  </span>;
  return <div className="w-full space-y-1 rounded bg-muted/40 p-2 text-xs" aria-label="GPT dots の Slack 状態">
    <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => void check()}>接続を確かめる</Button>
    {result && <p role="status">{result}</p>}
  </div>;
}
