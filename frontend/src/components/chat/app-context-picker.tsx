"use client";

import { useCallback, useEffect, useState, type RefObject } from "react";
import { Loader2, X } from "lucide-react";
import { toast } from "sonner";
import { AppSelect } from "@/components/ui/app-select";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent } from "@/components/ui/popover";
import { appsApi, type AppSummary, type AppTarget } from "@/lib/apps-api";

export type ChatAppContextSelection = {
  appId: string;
  appName: string;
  targetId: string;
  targetKey: string;
  targetDisplayName: string;
};

type AppContextPickerProps = {
  value: ChatAppContextSelection | null;
  projectId?: string | null;
  onChange: (value: ChatAppContextSelection | null) => void;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** popoverの表示位置を合わせる要素（通常はツールメニューの＋ボタン） */
  anchorRef?: RefObject<HTMLElement | null>;
};

type AppsResult = { key: string; apps: AppSummary[] };
type TargetsResult = { key: string; targets: AppTarget[] };

const NO_APPS: AppSummary[] = [];
const NO_TARGETS: AppTarget[] = [];

export function AppContextPicker({
  value,
  projectId,
  onChange,
  open,
  onOpenChange,
  anchorRef,
}: AppContextPickerProps) {
  const isOpen = Boolean(open);
  // 開くたびにApp一覧を取り直す。close→openの遷移を render 中に検知して
  // epoch を進め、request key へ含める（前回値との比較による state 調整）。
  const [openEpoch, setOpenEpoch] = useState(0);
  const [wasOpen, setWasOpen] = useState(isOpen);
  if (isOpen !== wasOpen) {
    setWasOpen(isOpen);
    if (isOpen) setOpenEpoch((epoch) => epoch + 1);
  }
  const appsRequestKey = `${openEpoch}\u0000${projectId ?? ""}`;
  const [appsResult, setAppsResult] = useState<AppsResult | null>(null);
  const apps = appsResult?.apps ?? NO_APPS;
  // 読み込み中かどうかは「現在のrequest keyの結果がまだ届いていない」ことから導出する。
  const loading = isOpen && appsResult?.key !== appsRequestKey;

  useEffect(() => {
    if (!isOpen) return;
    let cancelled = false;
    void (async () => {
      let nextApps: AppSummary[] | null = null;
      try {
        const response = await appsApi.list(projectId || undefined);
        nextApps = response.apps || [];
      } catch (error) {
        toast.error(error instanceof Error ? error.message : "App一覧の取得に失敗しました");
      }
      if (cancelled) return;
      // 失敗時は直前の一覧を残したまま「読み込み完了」にする。
      setAppsResult((previous) => ({
        key: appsRequestKey,
        apps: nextApps ?? previous?.apps ?? NO_APPS,
      }));
    })();
    return () => {
      cancelled = true;
    };
  }, [appsRequestKey, isOpen, projectId]);

  const fetchTargets = useCallback(async (appId: string): Promise<AppTarget[]> => {
    try {
      const response = await appsApi.getTargets(appId, projectId || undefined);
      return response.targets || [];
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Target一覧の取得に失敗しました");
      return [];
    }
  }, [projectId]);

  const targetsAppId = value?.appId ?? "";
  const targetsRequestKey = `${targetsAppId}\u0000${projectId ?? ""}`;
  const [targetsResult, setTargetsResult] = useState<TargetsResult | null>(null);
  // App選択ハンドラ内でTargetを先読みしている間だけ立てるフラグ。
  const [selectingApp, setSelectingApp] = useState(false);
  const targets = targetsResult?.targets ?? NO_TARGETS;
  const targetsLoading =
    selectingApp || (Boolean(targetsAppId) && targetsResult?.key !== targetsRequestKey);

  useEffect(() => {
    if (!targetsAppId) return;
    let cancelled = false;
    void fetchTargets(targetsAppId).then((nextTargets) => {
      if (cancelled) return;
      setTargetsResult({ key: targetsRequestKey, targets: nextTargets });
    });
    return () => {
      cancelled = true;
    };
  }, [fetchTargets, targetsAppId, targetsRequestKey]);

  const handleAppChange = async (appId: string) => {
    if (!appId) {
      setTargetsResult(null);
      onChange(null);
      return;
    }
    const app = apps.find((item) => item.id === appId);
    setSelectingApp(true);
    const nextTargets = await fetchTargets(appId);
    setSelectingApp(false);
    const selected = nextTargets.find((target) => target.target_key === app?.default_target_key) || nextTargets[0];
    if (!app || !selected) {
      onChange(null);
      return;
    }
    onChange({
      appId: app.id,
      appName: app.name,
      targetId: selected.id,
      targetKey: selected.target_key,
      targetDisplayName: selected.display_name,
    });
  };

  const handleTargetChange = (targetId: string) => {
    if (!value) return;
    const target = targets.find((item) => item.id === targetId);
    if (!target) return;
    onChange({
      ...value,
      targetId: target.id,
      targetKey: target.target_key,
      targetDisplayName: target.display_name,
    });
  };

  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverContent
        side="top"
        align="start"
        anchor={anchorRef}
        className="w-80 space-y-3"
      >
        <div>
          <p className="text-sm font-medium">App context</p>
          <p className="text-xs text-muted-foreground">編集・build・test対象のAppとTargetを選択します。</p>
        </div>
        {loading ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" />Appを読み込み中</div>
        ) : (
          <AppSelect
            value={value?.appId || ""}
            onValueChange={(next) => void handleAppChange(next)}
            placeholder="Appを選択"
            className="w-full justify-between"
          >
            <option value="">Appを選択</option>
            {apps.map((app) => <option key={app.id} value={app.id}>{app.name}</option>)}
          </AppSelect>
        )}
        {value && (
          <>
            {targetsLoading ? (
              <div className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" />Targetを読み込み中</div>
            ) : (
              <AppSelect
                value={value.targetId}
                onValueChange={handleTargetChange}
                placeholder="Targetを選択"
                className="w-full justify-between"
              >
                {targets.map((target) => <option key={target.id} value={target.id}>{target.display_name} · {target.target_key}</option>)}
              </AppSelect>
            )}
            <div className="flex items-center justify-between rounded-md border bg-muted/30 px-2 py-1.5 text-xs">
              <span className="truncate">App: {value.appName} / {value.targetKey}</span>
              <Button type="button" variant="ghost" size="icon" className="size-6" onClick={() => onChange(null)} aria-label="App contextを解除"><X className="size-3" /></Button>
            </div>
          </>
        )}
      </PopoverContent>
    </Popover>
  );
}
