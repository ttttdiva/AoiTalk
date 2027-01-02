"use client";

import { useState } from "react";
import useSWR from "swr";
import { Brain } from "lucide-react";
import { ScopedMemoryManager } from "@/components/memory/scoped-memory-manager";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { memoryApi, type MemoryMaintenanceSettings } from "@/lib/ecc-api";
import { useProject } from "@/contexts/project-context";
import { SettingsInlineNotice } from "./settings-connection";
import { SettingsDisclosure, SettingsToggleField } from "./settings-disclosure";
import { describeSettingsSaveError } from "@/components/settings/settings-connection";

const reasonLabels: Record<string, string> = {
  expired: "期限切れ", superseded: "新しい記憶に置き換え済み", duplicate: "重複",
  scope_closed: "終わった Task の記憶", stale: "長く使われていない",
};

function MemoryMaintenance({ isAdmin }: { isAdmin: boolean }) {
  const { data, error, mutate } = useSWR("memory-maintenance", memoryApi.getMaintenance, { revalidateOnFocus: false });
  const [draft, setDraft] = useState<MemoryMaintenanceSettings | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [actionError, setActionError] = useState("");
  const settings = draft ?? data?.settings;
  const valid = settings && Number.isInteger(settings.stale_days) && settings.stale_days >= 7 && settings.stale_days <= 3650
    && Number.isInteger(settings.grace_days) && settings.grace_days >= 0 && settings.grace_days <= 365;

  function change(patch: Partial<MemoryMaintenanceSettings>) {
    if (settings) setDraft({ ...settings, ...patch });
    setMessage("");
  }

  async function action(operation: () => Promise<unknown>, success: string, saved = false) {
    setBusy(true);
    setActionError("");
    setMessage("");
    try {
      await operation();
      await mutate();
      if (saved) setDraft(null);
      setMessage(success);
    } catch (err) {
      setActionError(describeSettingsSaveError(err, "操作に失敗しました"));
    } finally {
      setBusy(false);
    }
  }

  const last = data?.last_run;
  const summary = last?.summary;
  const forgotten = summary?.forgotten;
  return (
    <section className="mt-6 space-y-3 border-t pt-4" aria-labelledby="memory-maintenance-heading">
      <h3 id="memory-maintenance-heading" className="text-sm font-semibold">記憶の自動整理</h3>
      {error ? <SettingsInlineNotice action={{ label: "再読み込み", onClick: () => void mutate() }}>記憶の自動整理を読み込めませんでした。</SettingsInlineNotice> : !settings ? <p className="text-sm">読み込み中...</p> : <>
        <SettingsToggleField label="不要な記憶を定期的に整理する" checked={settings.enabled} disabled={!isAdmin || busy} onCheckedChange={(value) => change({ enabled: value })} />
        <div className="space-y-1"><Label htmlFor="maintenance-stale">使われない記憶を整理するまでの日数</Label>
          <Input id="maintenance-stale" className="w-32" type="number" min={7} max={3650} value={Number.isNaN(settings.stale_days) ? "" : settings.stale_days} disabled={!isAdmin || busy} onChange={(event) => change({ stale_days: event.target.valueAsNumber })} />
        </div>
        <div className="space-y-1"><Label htmlFor="maintenance-grace">完全に削除するまでの猶予（日）</Label>
          <Input id="maintenance-grace" className="w-32" type="number" min={0} max={365} value={Number.isNaN(settings.grace_days) ? "" : settings.grace_days} disabled={!isAdmin || busy} onChange={(event) => change({ grace_days: event.target.valueAsNumber })} />
        </div>
        {isAdmin && <Button size="sm" disabled={busy || !draft || !valid} onClick={() => void action(() => memoryApi.updateMaintenance(settings), "設定を保存しました", true)}>保存</Button>}
        <div className="space-y-2 text-sm">
          <p>直近の実行: {last && summary && forgotten ? `${new Date(last.finished_at ?? last.started_at).toLocaleString("ja-JP")} に整理: 削除予定 ${Object.values(forgotten).reduce((a, b) => a + b, 0)} 件（期限切れ ${forgotten.expired}・置き換え済み ${forgotten.superseded}・重複 ${forgotten.duplicate}・終わった Task ${forgotten.scope_closed}・使われていない ${forgotten.stale}）、完全に削除 ${summary.purged} 件、エージェントの学び ${summary.agent_memories_deleted} 件` : "まだ実行されていません"}</p>
          {isAdmin && <Button size="sm" variant="outline" disabled={busy} onClick={() => void action(() => memoryApi.runMaintenance(false), "整理が完了しました")}>今すぐ整理する</Button>}
          <h4 className="font-medium">削除予定の記憶</h4>
          {data?.pending.length ? <ul className="space-y-2">{data.pending.map((item) => <li key={item.id} className="flex flex-wrap items-center gap-2">
            <span>{item.excerpt}（{reasonLabels[item.reason.replace(/^maintenance_/, "")] ?? item.reason}、完全に削除される日: {new Date(item.purge_at).toLocaleDateString("ja-JP")}）</span>
            {item.restorable ? <Button size="sm" variant="outline" disabled={busy} onClick={() => void action(() => memoryApi.restoreMaintenance(item.id), "記憶を戻しました")}>戻す</Button> : <span className="text-xs text-muted-foreground">戻せません</span>}
          </li>)}</ul> : <p>削除予定の記憶はありません</p>}
        </div>
        {actionError && <p role="alert" className="text-sm text-destructive">{actionError}</p>}
        {message && <p role="status" className="text-sm">{message}</p>}
      </>}
    </section>
  );
}

export function MemorySection({ isAdmin = false }: { isAdmin?: boolean }) {
  const [expanded, setExpanded] = useState(false);
  const { selectedProject } = useProject();

  return (
    <SettingsDisclosure
      title="メモリ"
      icon={<Brain className="size-4" />}
      id="memory"
      targetId="memory"
      open={expanded}
      onOpenChange={setExpanded}
    >
      <MemoryMaintenance isAdmin={isAdmin} />
      <ScopedMemoryManager
        projectId={selectedProject?.source === "remote" ? undefined : selectedProject?.id}
        projectName={selectedProject?.name}
      />
    </SettingsDisclosure>
  );
}
