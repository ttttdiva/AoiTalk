"use client";

import { useRef, useState } from "react";
import useSWR from "swr";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";

type Candidate = {
  id: string;
  username: string;
  display_name?: string | null;
  eligible: boolean;
  ineligible_reason?: string | null;
};

type CandidatePage = {
  users: Candidate[];
  has_more: boolean;
  project_readable: boolean;
};

async function loadCandidates(projectId: string | null): Promise<CandidatePage> {
  const users: Candidate[] = [];
  for (let page = 0; page < 50; page++) {
    const params = new URLSearchParams({ limit: "200", offset: String(users.length) });
    if (projectId) params.set("project_id", projectId);
    const response = await fetch(`/api/python-proxy/conversations/participants/users?${params}`, {
      credentials: "include",
    });
    if (!response.ok) throw new Error("参加候補を取得できませんでした");
    const result = (await response.json()) as CandidatePage;
    users.push(...result.users);
    if (!result.project_readable) return { users, has_more: false, project_readable: false };
    if (!result.has_more) return { users, has_more: false, project_readable: true };
    if (!result.users.length) throw new Error("参加候補の取得が途中で止まりました");
  }
  throw new Error("参加候補が多すぎるため取得できませんでした");
}

type Props = {
  sessionId: string;
  projectId: string | null;
  participantIds: string[];
  onClose: () => void;
  onInvited: () => void;
};

/** This dialog is mounted anew on each opening, so stale selections are never reused. */
export function GroupInviteDialog({ sessionId, projectId, participantIds, onClose, onInvited }: Props) {
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  // ユーザーの明示操作でのみ会話からProjectを外す。黙って外すことはしない。
  const [projectDetached, setProjectDetached] = useState(false);
  // Project付きでの招待失敗（権限変更など）。行き止まりにせず、同じ選択の
  // ままProjectを外して招待できる導線を示す。
  const [failedWithProject, setFailedWithProject] = useState(false);
  const effectiveProjectId = projectDetached ? null : projectId;
  const { data, error, isLoading, mutate } = useSWR(
    ["group-invite-candidates", sessionId, effectiveProjectId],
    () => loadCandidates(effectiveProjectId),
    { revalidateOnFocus: false },
  );
  const users = (data?.users ?? []).filter((user) => !participantIds.includes(user.id));
  // Project付きのままでは招待できない選択（読取のみ・権限なし）。
  const ineligibleSelected = users.filter((user) => selected.has(user.id) && !user.eligible);
  const hasIneligibleSelection = effectiveProjectId !== null && ineligibleSelected.length > 0;
  const projectUnreadable = effectiveProjectId !== null && data !== undefined && !data.project_readable;

  function detachProject() {
    setProjectDetached(true);
    setFailedWithProject(false);
    setSubmitError(null);
  }

  async function invite() {
    if (sendingRef.current || selected.size === 0 || !data?.project_readable || hasIneligibleSelection) return;
    sendingRef.current = true;
    setSending(true);
    setSubmitError(null);
    try {
      const response = await fetch(
        `/api/python-proxy/conversations/${encodeURIComponent(sessionId)}/participants/users`,
        {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            user_ids: Array.from(selected),
            ...(projectDetached && projectId ? { detach_project: true } : {}),
          }),
        },
      );
      if (!response.ok) throw new Error(`招待に失敗しました（${response.status}）`);
      onInvited();
      onClose();
    } catch (err) {
      setSubmitError(err instanceof Error ? err.message : "招待に失敗しました");
      if (effectiveProjectId !== null) setFailedWithProject(true);
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !sending) onClose(); }}>
      <DialogContent size="md">
        <DialogHeader><DialogTitle>ユーザーを招待</DialogTitle></DialogHeader>
        {projectDetached && projectId !== null && (
          <div className="rounded-md border p-2.5 text-xs">
            この会話からProjectを外して招待します（選択は保持しています）。
            <Button
              variant="link"
              size="sm"
              className="h-auto p-0 pl-1 text-xs"
              disabled={sending}
              onClick={() => setProjectDetached(false)}
            >
              Project付きに戻す
            </Button>
          </div>
        )}
        {projectUnreadable && (
          <div className="space-y-1 rounded-md border p-2.5 text-xs">
            <p role="alert">このProjectを確認できないため招待できません。</p>
            <Button variant="outline" size="sm" onClick={detachProject}>Projectを外して招待</Button>
          </div>
        )}
        {hasIneligibleSelection && (
          <div className="space-y-1 rounded-md border p-2.5 text-xs">
            <p>
              選択中の
              {ineligibleSelected.slice(0, 3).map((user) => user.display_name || user.username).join("、")}
              {ineligibleSelected.length > 3 ? ` ほか${ineligibleSelected.length - 3}名` : ""}
              はこのProjectでは送信できません
              {ineligibleSelected[0]?.ineligible_reason ? `（${ineligibleSelected[0].ineligible_reason}）` : ""}
              。
            </p>
            <Button variant="outline" size="sm" onClick={detachProject}>Projectを外して招待</Button>
          </div>
        )}
        {failedWithProject && effectiveProjectId !== null && (
          <div className="space-y-1 rounded-md border p-2.5 text-xs">
            <p>Project付きでの招待に失敗しました。Projectを外して招待することもできます（選択は保持しています）。</p>
            <Button variant="outline" size="sm" onClick={detachProject}>Projectを外して招待</Button>
          </div>
        )}
        {isLoading ? <p>参加候補を取得中...</p> : error ? (
          <div role="alert"><p>参加候補の取得に失敗しました。</p><Button variant="outline" onClick={() => void mutate()}>再試行</Button></div>
        ) : projectUnreadable ? null : users.length === 0 ? <p>招待可能なユーザーがいません</p> : (
          <div className="max-h-80 space-y-2 overflow-auto">
            {users.map((user) => (
              <label key={user.id} className="flex items-center gap-3 rounded-md border p-2.5">
                <Checkbox
                  checked={selected.has(user.id)}
                  disabled={sending}
                  onCheckedChange={(checked) => setSelected((previous) => {
                    const next = new Set(previous);
                    if (checked === true) next.add(user.id); else next.delete(user.id);
                    return next;
                  })}
                />
                <span><span className="block text-sm">{user.display_name || user.username}</span>
                  <span className="block text-xs text-muted-foreground">
                    {user.eligible ? user.username : user.ineligible_reason || "このProjectに参加できません"}
                  </span></span>
              </label>
            ))}
          </div>
        )}
        {submitError && <p role="alert">{submitError}</p>}
        <div className="flex justify-end gap-2">
          <Button variant="outline" disabled={sending} onClick={onClose}>キャンセル</Button>
          <Button
            disabled={sending || selected.size === 0 || !data?.project_readable || hasIneligibleSelection}
            onClick={() => void invite()}
          >
            {sending ? "招待中..." : projectDetached && projectId !== null ? "Projectを外して招待" : "招待"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
