"use client";

import { useCallback, useEffect, useState } from "react";
import { ReadOnlyBadge } from "@/components/ui/semantic-status";
import { SettingRow, SettingSwitch, SettingsSectionHeader } from "./aoidots-settings-parts";
import { getAoiDotsFastshSettings, patchAoiDotsFastshSettings, type AoiDotsFastshSettings as FastshSettingsResponse } from "@/lib/aoidots-api";

export function AoiDotsFastshSettings() {
  const [data, setData] = useState<FastshSettingsResponse | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    setBusy(true);
    setError("");
    try { setData(await getAoiDotsFastshSettings()); }
    catch (e) { setError(e instanceof Error ? e.message : "設定を取得できませんでした"); }
    finally { setBusy(false); }
  }, []);
  useEffect(() => { const timer = window.setTimeout(() => void load(), 0); return () => window.clearTimeout(timer); }, [load]);

  async function change(enabled: boolean) {
    setBusy(true);
    setError("");
    setNotice("");
    try { setData(await patchAoiDotsFastshSettings(enabled)); setNotice("保存しました"); }
    catch (e) { setError(e instanceof Error ? e.message : "保存できませんでした"); }
    finally { setBusy(false); }
  }

  const locked = data ? !data.can_edit || data.env_override !== null : true;
  return <section className="text-sm" aria-labelledby="aoidots-fastsh-heading">
    <SettingsSectionHeader id="aoidots-fastsh-heading" title="fastsh" help="AoiDots の対応する処理で fastsh を使用します。既定では有効です。変更は即時に保存されます。"
      status={data ? <>
        <span className={data.enabled ? "text-foreground" : ""}>現在の設定: {data.enabled ? "有効" : "無効"} · {data.available ? "検出済み" : "未検出"}{data.version ? ` · ${data.version}` : ""}</span>
        <span aria-hidden="true">·</span><span>即時保存</span>
      </> : null} />
    {error && <div role="alert" className="pb-2 text-destructive">{error} {!data && <button type="button" className="underline" onClick={() => void load()}>再取得</button>}</div>}
    {!data ? <p className="text-muted-foreground">{busy ? "読み込み中…" : "設定を取得できません"}</p> : <div className="max-w-3xl border-y border-border-subtle">
      <SettingRow label="fastsh を使用" note={locked ? [data.env_override !== null ? `環境変数により${data.env_override ? "有効" : "無効"}に固定されています。` : "", !data.can_edit ? "変更には管理者権限が必要です（読み取り専用）。" : ""].filter(Boolean).join(" ") : undefined}>
        {busy ? <span role="status" className="text-xs text-muted-foreground">保存中…</span> : notice ? <span role="status" className="text-xs text-muted-foreground">{notice}</span> : null}
        {locked && <ReadOnlyBadge>{data.env_override !== null ? "環境変数で固定" : "読み取り専用"}</ReadOnlyBadge>}
        <SettingSwitch label="fastsh を使用" checked={data.configured_enabled} disabled={busy || locked} text={data.configured_enabled ? "オン" : "オフ"} onClick={() => void change(!data.configured_enabled)} />
      </SettingRow>
    </div>}
  </section>;
}
