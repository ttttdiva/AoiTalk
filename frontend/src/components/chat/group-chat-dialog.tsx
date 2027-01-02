"use client";

import { useState, useEffect, useCallback, useRef } from "react";
import useSWR from "swr";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Checkbox } from "@/components/ui/checkbox";
import { Bot, Loader2, Users } from "lucide-react";

interface CharacterInfo {
  id: string;
  name: string;
  slug: string;
  character_type: string;
  is_enabled: boolean;
}

interface UserInfo {
  id: string;
  username: string;
  display_name?: string | null;
  /** Project付きの場合のみ意味を持つ。Projectなしでは常に true。 */
  eligible: boolean;
  ineligible_reason?: string | null;
}

interface GroupChatDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreateGroup: (
    characterNames: string[],
    projectId?: string,
    userIds?: string[],
  ) => Promise<void>;
  projectId?: string;
}

// グループチャット参加候補は Project ACL の境界内だけを返すため、
// Project ごとにキャッシュを分離する。
const GROUP_CHAT_PARTICIPANTS_SWR_KEY = "chat/group-chat-participants";

const PARTICIPANT_PAGE_SIZE = 200;
const PARTICIPANT_MAX_PAGES = 50;

type GroupChatParticipants = {
  characters: CharacterInfo[];
  users: UserInfo[];
  total: number;
  has_more: boolean;
  project_readable: boolean;
};

const EMPTY_CHARACTERS: CharacterInfo[] = [];
const EMPTY_USERS: UserInfo[] = [];

async function pyFetch<T = unknown>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const res = await fetch(`/api/python-proxy${path}`, {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...init?.headers },
    ...init,
  });
  if (!res.ok) throw new Error(`API Error: ${res.status}`);
  return res.json();
}

type UserCandidatesPage = {
  users: UserInfo[];
  total: number;
  has_more: boolean;
  project_readable: boolean;
};

// 参加候補（有効なキャラクター + 招待可能ユーザー）を取得する。
// ユーザー候補は全ページを取得する（limit/offset で追加読込し、
// has_more が false になるまで続ける）。取得失敗は catch で空配列へ
// 潰さず、呼び出し元へ伝えてエラー表示＋再試行できるようにする。
// キャラクター取得だけは従来どおり空配列へフォールバックする。
async function fetchGroupChatParticipants(
  projectId?: string,
): Promise<GroupChatParticipants> {
  const projectQuery = projectId
    ? `project_id=${encodeURIComponent(projectId)}`
    : "";
  const [characterData, firstPage] = await Promise.all([
    pyFetch<{ success: boolean; characters: CharacterInfo[] }>(
      "/characters/manage",
    ).catch(() => ({ success: false, characters: [] })),
    pyFetch<UserCandidatesPage>(
      `/conversations/participants/users?${projectQuery ? `${projectQuery}&` : ""}limit=${PARTICIPANT_PAGE_SIZE}&offset=0`,
    ),
  ]);
  const users = [...(firstPage.users || [])];
  let hasMore = firstPage.has_more;
  let pages = 1;
  while (hasMore && pages < PARTICIPANT_MAX_PAGES) {
    const page = await pyFetch<UserCandidatesPage>(
      `/conversations/participants/users?${projectQuery ? `${projectQuery}&` : ""}limit=${PARTICIPANT_PAGE_SIZE}&offset=${users.length}`,
    );
    users.push(...(page.users || []));
    hasMore = page.has_more;
    pages += 1;
  }
  return {
    characters: (characterData.characters || []).filter((c) => c.is_enabled),
    users,
    total: firstPage.total ?? users.length,
    has_more: hasMore,
    project_readable: firstPage.project_readable ?? true,
  };
}

export function GroupChatDialog({
  open,
  onOpenChange,
  onCreateGroup,
  projectId,
}: GroupChatDialogProps) {
  const [selectedSlugs, setSelectedSlugs] = useState<Set<string>>(new Set());
  const [selectedUsers, setSelectedUsers] = useState<Set<string>>(new Set());
  const [creating, setCreating] = useState(false);
  const creatingRef = useRef(false);
  const [createError, setCreateError] = useState<string | null>(null);
  // ユーザーの明示操作でのみ Project を外す。黙って外すことはしない。
  const [projectDetached, setProjectDetached] = useState(false);
  // Project付きでの作成失敗（actor read-only等）。失敗後に行き止まりに
  // せず、同じ選択のままProjectを外して作成できる導線を示す。
  const [createFailedWithProject, setCreateFailedWithProject] =
    useState(false);
  const effectiveProjectId = projectDetached ? undefined : projectId;

  // 取得・キャッシュ・重複排除は SWR に委譲する。自動 revalidation は全て無効化し、
  // 従来どおり「ダイアログを開くたびに再取得」する挙動は下の useEffect の mutate で駆動する。
  const participantsKey = `${GROUP_CHAT_PARTICIPANTS_SWR_KEY}:${effectiveProjectId || "none"}`;
  const { data, error, isValidating, mutate } = useSWR<GroupChatParticipants>(
    participantsKey,
    () => fetchGroupChatParticipants(effectiveProjectId),
    {
      revalidateOnMount: false,
      revalidateOnFocus: false,
      revalidateOnReconnect: false,
      revalidateIfStale: false,
      keepPreviousData: true,
      dedupingInterval: 0,
    },
  );

  const characters = data?.characters ?? EMPTY_CHARACTERS;
  const users = data?.users ?? EMPTY_USERS;
  const fetchError = error as Error | undefined;
  // 取得中はローディング表示。開くたびに mutate で再取得するため isValidating を使う
  // （初回・再開いずれも取得完了までスピナーを出す従来挙動を維持）。
  const loading = isValidating;

  // ダイアログが開いたときに選択・エラー状態をリセットする。
  // propsの変化に応じたstateのリセットはrender時に行う
  // （effect内でのsetStateは react-hooks/set-state-in-effect で禁止）。
  const [prevOpen, setPrevOpen] = useState(open);
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open) {
      setSelectedSlugs(new Set());
      setSelectedUsers(new Set());
      setCreateError(null);
      setCreateFailedWithProject(false);
      setProjectDetached(false);
    }
  }

  useEffect(() => {
    if (!open) return;
    void mutate();
  }, [open, mutate]);

  // Projectの付け外しでキーが変わったときも再取得する
  // （revalidateOnMount を無効化しているため、キー変更だけでは
  // 再取得されない）。選択はリセットしない。
  useEffect(() => {
    if (!open) return;
    void mutate();
  }, [participantsKey, open, mutate]);

  const toggleCharacter = useCallback((slug: string) => {
    setSelectedSlugs((prev) => {
      const next = new Set(prev);
      if (next.has(slug)) {
        next.delete(slug);
      } else {
        next.add(slug);
      }
      return next;
    });
  }, []);

  const toggleUser = useCallback((id: string) => {
    setSelectedUsers((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const detachProject = useCallback(() => {
    setProjectDetached(true);
    setCreateFailedWithProject(false);
  }, []);

  const handleCreate = useCallback(async () => {
    const selectedCount = selectedSlugs.size + selectedUsers.size;
    if (selectedCount < 1 || creatingRef.current) return;
    creatingRef.current = true;
    setCreating(true);
    setCreateError(null);
    try {
      await onCreateGroup(
        Array.from(selectedSlugs),
        effectiveProjectId,
        Array.from(selectedUsers),
      );
      // 成功時だけ閉じる。失敗時は選択を保持したまま理由を表示する。
      onOpenChange(false);
    } catch (err) {
      console.error("グループチャット作成失敗:", err);
      setCreateError(
        err instanceof Error && err.message
          ? err.message
          : "グループチャットの作成に失敗しました",
      );
      if (effectiveProjectId !== undefined) {
        setCreateFailedWithProject(true);
      }
    } finally {
      creatingRef.current = false;
      setCreating(false);
    }
  }, [
    selectedSlugs,
    selectedUsers,
    effectiveProjectId,
    onCreateGroup,
    onOpenChange,
  ]);

  const selectedCount = selectedSlugs.size + selectedUsers.size;
  // Project付きのままでは送信できない選択（readのみ・権限なし）。
  const ineligibleSelected = users.filter(
    (user) => selectedUsers.has(user.id) && user.eligible === false,
  );
  const hasIneligibleSelection =
    effectiveProjectId !== undefined && ineligibleSelected.length > 0;
  const projectUnreadable =
    effectiveProjectId !== undefined && data !== undefined && data.project_readable === false;
  const createDisabled =
    selectedCount < 1 ||
    creating ||
    hasIneligibleSelection ||
    projectUnreadable;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Users className="size-4" />
            グループチャットを作成
          </DialogTitle>
        </DialogHeader>

        <div className="space-y-3">
          <div>
            <Label className="text-xs text-muted-foreground">
              自分以外に参加させるユーザー、AIキャラクターを選択してください
            </Label>
          </div>

          {projectDetached && projectId !== undefined && (
            <div className="rounded-md border p-2.5 text-xs">
              Projectなしで作成します（選択は保持しています）。
              <Button
                variant="link"
                size="sm"
                className="h-auto p-0 pl-1 text-xs"
                onClick={() => setProjectDetached(false)}
              >
                Project付きに戻す
              </Button>
            </div>
          )}

          {projectUnreadable && (
            <div className="space-y-1 rounded-md border p-2.5 text-xs">
              <p>このProjectの情報を確認できませんでした。</p>
              <Button
                variant="outline"
                size="sm"
                onClick={detachProject}
              >
                Projectを外して開始
              </Button>
            </div>
          )}

          {hasIneligibleSelection && (
            <div className="space-y-1 rounded-md border p-2.5 text-xs">
              <p>
                選択中の
                {ineligibleSelected
                  .slice(0, 3)
                  .map((user) => user.display_name || user.username)
                  .join("、")}
                {ineligibleSelected.length > 3
                  ? ` ほか${ineligibleSelected.length - 3}名`
                  : ""}
                はこのProjectでは送信できません
                {ineligibleSelected[0]?.ineligible_reason
                  ? `（${ineligibleSelected[0].ineligible_reason}）`
                  : ""}
                。
              </p>
              <Button
                variant="outline"
                size="sm"
                onClick={detachProject}
              >
                Projectを外して開始
              </Button>
            </div>
          )}

          {createFailedWithProject && effectiveProjectId !== undefined && (
            <div className="space-y-1 rounded-md border p-2.5 text-xs">
              <p>
                Project付きでの作成に失敗しました。Projectを外して作成することもできます（選択は保持しています）。
              </p>
              <Button
                variant="outline"
                size="sm"
                onClick={detachProject}
              >
                Projectを外して開始
              </Button>
            </div>
          )}

          {fetchError && !data ? (
            <div className="space-y-2 rounded-md border p-2.5 text-xs">
              <p>参加候補の取得に失敗しました（{fetchError.message}）。</p>
              <Button
                variant="outline"
                size="sm"
                onClick={() => void mutate()}
              >
                再試行
              </Button>
            </div>
          ) : loading ? (
            <div className="flex items-center gap-2 py-4 text-sm text-muted-foreground">
              <Loader2 className="size-3 animate-spin" />
              参加候補を取得中...
            </div>
          ) : (
            <div className="max-h-80 space-y-4 overflow-auto pr-1">
              <section className="space-y-2">
                <div className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
                  <Users className="size-3.5" />
                  ユーザー
                  {data !== undefined && data.total > 0 && (
                    <span className="font-normal">
                      （全{data.total}件中{users.length}件表示）
                    </span>
                  )}
                </div>
                {users.length === 0 ? (
                  <p className="text-xs text-muted-foreground">招待可能なユーザーがいません</p>
                ) : (
                  users.map((user) => (
                    <label
                      key={user.id}
                      className="flex cursor-pointer items-center gap-3 rounded-md border p-2.5 transition-colors hover:bg-muted/50"
                    >
                      <Checkbox
                        checked={selectedUsers.has(user.id)}
                        onCheckedChange={() => toggleUser(user.id)}
                      />
                      <div className="min-w-0 flex-1">
                        <div className="text-sm font-medium">
                          {user.display_name || user.username}
                        </div>
                        <div className="text-xs text-muted-foreground">
                          {user.username}
                        </div>
                        {user.eligible === false &&
                          user.ineligible_reason && (
                            <div className="text-xs text-muted-foreground">
                              {user.ineligible_reason}
                            </div>
                          )}
                      </div>
                    </label>
                  ))
                )}
              </section>

              <section className="space-y-2">
                <div className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
                  <Bot className="size-3.5" />
                  AIキャラクター
                </div>
                {characters.length === 0 ? (
                  <p className="text-xs text-muted-foreground">有効なキャラクターがありません</p>
                ) : (
                  characters.map((char) => (
                    <label
                      key={char.id}
                      className="flex cursor-pointer items-center gap-3 rounded-md border p-2.5 transition-colors hover:bg-muted/50"
                    >
                      <Checkbox
                        checked={selectedSlugs.has(char.slug)}
                        onCheckedChange={() => toggleCharacter(char.slug)}
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <span className="text-sm font-medium">{char.name}</span>
                          <Badge variant="outline" className="text-[10px]">
                            {char.character_type}
                          </Badge>
                        </div>
                        <div className="text-xs text-muted-foreground">
                          {char.slug}
                        </div>
                      </div>
                    </label>
                  ))
                )}
              </section>

            </div>
          )}

          {selectedCount > 0 && (
            <div className="flex flex-wrap gap-1">
              {Array.from(selectedSlugs).map((slug) => {
                const char = characters.find((c) => c.slug === slug);
                return (
                  <Badge key={slug} variant="secondary" className="text-xs">
                    {char?.name || slug}
                  </Badge>
                );
              })}
              {Array.from(selectedUsers).map((id) => {
                const user = users.find((u) => u.id === id);
                return (
                  <Badge key={id} variant="secondary" className="text-xs">
                    {user?.display_name || user?.username || id}
                  </Badge>
                );
              })}
            </div>
          )}

          {createError && (
            <p className="text-xs text-destructive">
              作成に失敗しました：{createError}
            </p>
          )}

          <div className="flex justify-end gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => onOpenChange(false)}
            >
              キャンセル
            </Button>
            <Button
              size="sm"
              onClick={handleCreate}
              disabled={createDisabled}
            >
              {creating && <Loader2 className="size-3 animate-spin mr-1" />}
              作成（{selectedCount + 1}名）
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
