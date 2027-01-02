"use client";

import { useState } from "react";
import { Check, ChevronDown, ChevronRight, Folder, Layers, Loader2, Lock, Search } from "lucide-react";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";

export type TaskProjectOption = {
  id: string;
  name: string;
  space_id?: string | null;
  source?: string;
  can_write?: boolean;
};

type SpaceOption = { id: string; name: string };

export function TaskProjectPicker({
  projectId, projects, spaces, readOnly, onMove,
}: {
  projectId: string;
  projects: TaskProjectOption[];
  spaces: SpaceOption[];
  readOnly?: boolean;
  onMove: (id: string) => Promise<boolean>;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [activeSpace, setActiveSpace] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const current = projects.find((p) => p.id === projectId);
  const currentSpace = spaces.find((s) => s.id === current?.space_id);
  const groups = spaces.map((s) => ({
    ...s, projects: projects.filter((p) => p.space_id === s.id),
  })).filter((s) => s.projects.length > 0);
  const ungrouped = projects.filter((p) => !spaces.some((s) => s.id === p.space_id));
  if (ungrouped.length) groups.push({ id: "", name: "その他", projects: ungrouped });
  const selected = groups.find((g) => g.id === activeSpace) ?? groups.find((g) => g.projects.some((p) => p.id === projectId)) ?? groups[0];
  const term = query.trim().toLocaleLowerCase();
  const visible = term
    ? groups.map((g) => ({ ...g, projects: g.projects.filter((p) => (g.name + " " + p.name).toLocaleLowerCase().includes(term)) })).filter((g) => g.projects.length)
    : selected ? [selected] : [];
  return (
    <Popover open={open} onOpenChange={(next) => {
      if (pending) return;
      setOpen(next);
      if (next) { setQuery(""); setActiveSpace(currentSpace?.id ?? ""); }
    }}>
      <PopoverTrigger disabled={readOnly} className="flex min-w-0 max-w-full items-center gap-1.5 rounded-lg border border-border/70 bg-background px-2.5 py-1.5 text-xs transition-colors hover:bg-muted disabled:opacity-70">
        <Layers className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="max-w-28 truncate text-muted-foreground">{currentSpace?.name ?? "その他"}</span>
        <ChevronRight className="size-3 shrink-0 text-muted-foreground" />
        <Folder className="size-3.5 shrink-0 text-primary" />
        <span className="min-w-0 truncate font-medium">{current?.name ?? "不明"}</span>
        <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
      </PopoverTrigger>
      <PopoverContent align="start" sideOffset={8} className="w-[min(34rem,calc(100vw-2rem))] gap-0 overflow-hidden rounded-xl p-0 shadow-xl">
        <div className="border-b border-border px-4 pb-3 pt-3">
          <div className="font-semibold">プロジェクトを変更</div>
          <p className="mt-0.5 text-xs text-muted-foreground">スペースを選択して移動先を指定</p>
          <label className="mt-3 flex items-center gap-2 rounded-lg border border-border bg-muted/30 px-3 py-2 focus-within:ring-1 focus-within:ring-ring">
            <Search className="size-4 shrink-0 text-muted-foreground" />
            <input aria-label="スペース・プロジェクトを検索" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="スペース・プロジェクトを検索" className="min-w-0 flex-1 bg-transparent text-sm outline-none" />
          </label>
        </div>
        <div className="grid min-h-0 grid-cols-[minmax(0,1fr)_minmax(0,1.65fr)]">
          <div className="max-h-[min(22rem,45vh)] overflow-y-auto border-r border-border bg-muted/25 p-2">
            <div className="px-2 pb-2 pt-1 text-[11px] font-semibold tracking-wide text-muted-foreground">スペース</div>
            {groups.map((g) => (
              <button type="button" key={g.id} disabled={pending} aria-pressed={!term && selected?.id === g.id} onClick={() => { setActiveSpace(g.id); setQuery(""); }} className={cn("flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left text-xs transition-colors hover:bg-muted", !term && selected?.id === g.id && "bg-primary/10 font-semibold text-primary")}>
                <Layers className="size-4 shrink-0" />
                <span className="min-w-0 flex-1 break-words">{g.name}</span>
                <span className="shrink-0 tabular-nums text-muted-foreground">{g.projects.length}</span>
              </button>
            ))}
          </div>
          <div className="max-h-[min(22rem,45vh)] overflow-y-auto p-2" aria-label="移動先プロジェクト">
            {visible.length === 0 && <p className="p-3 text-xs text-muted-foreground">一致するプロジェクトはありません</p>}
            {visible.map((g) => (
              <div key={g.id}>
                <div className="flex items-center gap-1.5 px-2 pb-2 pt-1 text-[11px] font-semibold text-muted-foreground">{g.name}<ChevronRight className="size-3" />プロジェクト</div>
                {g.projects.map((p) => {
                  const checked = p.id === projectId;
                  const locked = p.source === "remote" || p.can_write === false;
                  return <button type="button" key={p.id} disabled={pending || locked || checked} aria-current={checked ? "true" : undefined} onClick={async () => {
                    setPending(true);
                    try { if (await onMove(p.id)) setOpen(false); } finally { setPending(false); }
                  }} className={cn("flex w-full items-center gap-2 rounded-lg px-2.5 py-2.5 text-left text-sm hover:bg-muted disabled:cursor-default", checked && "bg-primary/10 font-medium text-primary", locked && "opacity-50")}>
                    <Folder className="size-4 shrink-0 text-muted-foreground" />
                    <span className="min-w-0 flex-1 break-words">{p.name}</span>
                    {checked ? <Check className="size-4 shrink-0" /> : locked ? <Lock className="size-3.5 shrink-0" aria-label="読み取り専用" /> : null}
                  </button>;
                })}
              </div>
            ))}
          </div>
        </div>
        <div className="flex items-center gap-2 border-t border-border px-4 py-2.5 text-xs text-muted-foreground" aria-live="polite">
          {pending ? <><Loader2 className="size-3.5 animate-spin" />移動中…</> : "子タスクも一緒に移動します"}
        </div>
      </PopoverContent>
    </Popover>
  );
}
