"use client";

import { Button } from "@/components/ui/button";

/**
 * Shown instead of a model preview when the version's stored files are gone. Nothing is requested for such a
 * version; every use/save control is disabled until the package is imported again.
 */
export function PlaybackUnavailable({ message }: { message: string }) {
  return (
    <section aria-label="再生設定" className="min-w-0 space-y-3">
      <header className="space-y-1">
        <p className="text-sm font-semibold">再生設定</p>
      </header>
      <div
        role="alert"
        className="space-y-1 rounded-lg border border-destructive/40 p-3 text-sm"
      >
        <p className="font-medium">この版は再生できません</p>
        <p className="text-xs text-muted-foreground">{message}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button type="button" size="sm" disabled>
          再生設定を保存
        </Button>
        <Button type="button" size="sm" variant="outline" disabled>
          変更を取り消す
        </Button>
        <Button type="button" size="sm" variant="ghost" disabled>
          モデルの初期値に戻す
        </Button>
      </div>
    </section>
  );
}
