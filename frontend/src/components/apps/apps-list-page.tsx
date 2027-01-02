"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { useSWRConfig } from "swr";
import { toast } from "sonner";
import { ArrowLeft, Loader2 } from "lucide-react";
import { Button, buttonVariants } from "@/components/ui/button";
import { HelpPopover } from "@/components/ui/help-popover";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { RepositoryList } from "@/components/apps/repository-list";
import { appsApi } from "@/lib/apps-api";

export function AppsListPage() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const originProjectId = searchParams.get("project_id") || "";
  const showCreate = searchParams.get("create") === "1";
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [description, setDescription] = useState("");
  const [creating, setCreating] = useState(false);
  const { mutate } = useSWRConfig();

  const createApp = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!name.trim()) return;
    setCreating(true);
    try {
      const result = await appsApi.create({
        name: name.trim(),
        slug: slug.trim() || undefined,
        description: description.trim(),
        origin_project_id: originProjectId || null,
      });
      toast.success("Appを作成しました");
      const cacheRefreshes = await Promise.allSettled([
        mutate("/apps/workspace"),
        originProjectId ? mutate(`/apps/workspace?project_id=${encodeURIComponent(originProjectId)}`) : Promise.resolve(),
      ]);
      if (cacheRefreshes.some((result) => result.status === "rejected")) {
        toast.warning("Appは作成済みですが、一覧の更新に失敗しました。画面を再読み込みすると反映されます。");
      }
      const target = result.app.targets?.find((item) => item.target_key === result.app.default_target_key) || result.app.targets?.[0];
      const chatParams = new URLSearchParams({ app_id: result.app.id });
      if (originProjectId) chatParams.set("project_id", originProjectId);
      if (target) chatParams.set("app_target_id", target.id);
      router.push(`/chat?${chatParams.toString()}`);
    } catch (createError) {
      toast.error(createError instanceof Error ? createError.message : "Appの作成に失敗しました");
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className={showCreate ? "flex min-h-full w-full items-start justify-center bg-background p-4 md:p-6" : "min-h-full w-full bg-background"}>
      {showCreate ? (
        <section className="w-full max-w-2xl min-w-0">
          <header className="mb-5 flex flex-wrap items-center justify-between gap-2 border-b border-border pb-3">
            <h1 className="flex items-center gap-2 text-lg font-semibold">
              新しいApp
              <HelpPopover label="新しいApp">
                <p>用途と使い方をまとめて管理するAppを作成します。</p>
                {originProjectId && <p>作成後はTarget、ファイル、README、実行履歴を設定できます。</p>}
              </HelpPopover>
            </h1>
            <Link href={originProjectId ? "/apps?project_id=" + encodeURIComponent(originProjectId) : "/apps"} className={buttonVariants({ variant: "ghost", size: "sm" })}><ArrowLeft className="size-3.5" /> 戻る</Link>
          </header>
          <form className="grid gap-4" onSubmit={createApp} aria-busy={creating}>
                <div className="space-y-1.5">
                  <Label htmlFor="app-name">App名</Label>
                  <Input id="app-name" value={name} onChange={(event) => setName(event.target.value)} placeholder="例：申請ファイル変換" required autoFocus />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="app-slug">識別子（任意）</Label>
                  <Input id="app-slug" value={slug} onChange={(event) => setSlug(event.target.value)} placeholder="request-file-converter" />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="app-description">用途</Label>
                  <Textarea id="app-description" value={description} onChange={(event) => setDescription(event.target.value)} placeholder="何を自動化するAppか" rows={4} />
                </div>
                <div className="flex justify-end gap-2 border-t border-border pt-3">
                  <Button type="button" variant="ghost" onClick={() => router.replace(originProjectId ? `/apps?project_id=${encodeURIComponent(originProjectId)}` : "/apps")}>キャンセル</Button>
                  <Button type="submit" disabled={creating || !name.trim()}>{creating && <Loader2 className="size-3.5 animate-spin" />} {creating ? "作成中…" : "Appを作成"}</Button>
                </div>
          </form>
        </section>
      ) : (
        <RepositoryList />
      )}
    </div>
  );
}
