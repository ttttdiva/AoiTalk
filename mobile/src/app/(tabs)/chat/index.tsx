import { workspacePalette } from "../../../components/workspace-palette";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { jobWorkSessionOf } from "../../../features/jobs/work-session";
import AsyncStorage from "@react-native-async-storage/async-storage";
import {
  BackHandler,
  FlatList,
  Keyboard,
  RefreshControl,
  ScrollView,
  StyleSheet,
  View,
} from "react-native";
import {
  ActivityIndicator,
  Button,
  Checkbox,
  Dialog,
  Divider,
  FAB,
  IconButton,
  List,
  Menu,
  Portal,
  Snackbar,
  Text,
  TextInput,
} from "react-native-paper";
import * as Clipboard from "expo-clipboard";
import { useRouter, useFocusEffect } from "expo-router";
import { format } from "date-fns";
import { useAuth } from "../../../contexts/AuthContext";
import { useProject } from "../../../contexts/ProjectContext";
import { conversationsRepo, uploadLocalSession } from "../../../repositories";
import { chatRepo } from "../../../repositories/chat";
import { applyForegroundConversationSessions, subscribeToConversationChanges } from "../../../repositories/conversations";
import { runSync } from "../../../sync/engine";
import { scheduleSyncAfterInteractions } from "../../../lib/background-sync";
import { createCurrentCharacterSession } from "../../../features/characters/current-character";
import { characterApi } from "../../../lib/character-api";
import {
  animateNextListChange,
  areConversationListsEqual,
} from "../../../features/ui/list-transitions";
import {
  filterChatSearchResults,
  filterChatSessions,
  type ChatHistoryFilter,
} from "../../../lib/chat-session-view";
import { useReducedMotion } from "../../../features/ui/use-reduced-motion";
import { ScreenHeader } from "../../../components/screen-header";
import {
  deleteSelectedSessions,
  getVisibleSessionIds,
  retainVisibleSelection,
  toggleSessionSelection,
} from "../../../features/conversation/session-selection";
import type { ConversationSession } from "../../../types/api";
import { chatApi, type ConversationSearchResult, type GroupUserCandidate } from "../../../lib/chat-api";
import { ConversationHistoryFilter } from "../../../components/conversation-history-filter";

const CHAT_HISTORY_FILTER_KEY = "aoitalk-chat-history-status";

function isChatHistoryFilter(value: string | null): value is ChatHistoryFilter {
  return value === "all" || value === "ready" || value === "needs_attention" || value === "working";
}

export default function ChatListScreen() {
  const router = useRouter();
  const { isAuthenticated, user } = useAuth();
  const { selectedProjectId } = useProject();
  const reduceMotion = useReducedMotion();
  const reduceMotionRef = useRef(reduceMotion);
  reduceMotionRef.current = reduceMotion;
  const [sessions, setSessions] = useState<ConversationSession[]>([]);
  const [loadedScope, setLoadedScope] = useState<string | null>(null);
  const [errorScope, setErrorScope] = useState<string | null>(null);
  const scope = JSON.stringify([isAuthenticated, user?.user_id ?? null, selectedProjectId]);
  const scopeRef = useRef(scope);
  scopeRef.current = scope;
  const [refreshing, setRefreshing] = useState(false);
  const [selectionMode, setSelectionMode] = useState(false);
  const [selectedSessionIds, setSelectedSessionIds] = useState<Set<string>>(new Set());
  const [deleteTargets, setDeleteTargets] = useState<string[]>([]);
  const [deleting, setDeleting] = useState(false);
  const deletingRef = useRef(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleteNotice, setDeleteNotice] = useState<string | null>(null);
  const selectionEpochRef = useRef(0);
  const searchRequestRef = useRef(0);
  const [syncTarget, setSyncTarget] = useState<ConversationSession | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [syncError, setSyncError] = useState<string | null>(null);
  const [actionTarget, setActionTarget] =
    useState<ConversationSession | null>(null);
  const [renameTarget, setRenameTarget] =
    useState<ConversationSession | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [renaming, setRenaming] = useState(false);
  const [renameError, setRenameError] = useState<string | null>(null);
  const [copiedNotice, setCopiedNotice] = useState(false);
  const [pinNotice, setPinNotice] = useState<string | null>(null);
  const [searchVisible, setSearchVisible] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<ConversationSearchResult[]>([]);
  const [searching, setSearching] = useState(false);
  const [historyFilter, setHistoryFilter] = useState<ChatHistoryFilter>("all");
  const historyFilterChangedRef = useRef(false);
  const creatingChatRef = useRef(false);
  const [creatingChat, setCreatingChat] = useState(false);
  const [createChatError, setCreateChatError] = useState<string | null>(null);
  const [groupPickerVisible, setGroupPickerVisible] = useState(false);
  const [groupPickerLoading, setGroupPickerLoading] = useState(false);
  const [groupPickerError, setGroupPickerError] = useState<string | null>(null);
  const [groupCharacters, setGroupCharacters] = useState<string[]>([]);
  const [groupSelectedCharacters, setGroupSelectedCharacters] = useState<string[]>([]);
  const [groupCreating, setGroupCreating] = useState(false);
  const groupCreatingRef = useRef(false);
  const [groupUsers, setGroupUsers] = useState<GroupUserCandidate[]>([]);
  const [groupSelectedUsers, setGroupSelectedUsers] = useState<string[]>([]);
  const [groupTotalUsers, setGroupTotalUsers] = useState(0);
  const [groupProjectReadable, setGroupProjectReadable] = useState(true);
  const [groupProjectDetached, setGroupProjectDetached] = useState(false);
  // Project付きでの作成失敗（actor read-only等）。失敗後に行き止まりに
  // せず、同じ選択のままProjectを外して作成できる導線を示す。
  const [groupCreateFailedWithProject, setGroupCreateFailedWithProject] =
    useState(false);
  const loadRequestRef = useRef(0);
  const invitationRefreshInFlight = useRef(false);
  const focusedRef = useRef(false);
  const screenEpochRef = useRef(0);
  const reloadAfterDeleteRef = useRef(false);
  const syncTaskRef = useRef<(() => void) | null>(null);
  const longPressedSessionIdRef = useRef<string | null>(null);

  const showingSearch = searchVisible && Boolean(searchQuery.trim());
  useEffect(() => {
    let mounted = true;
    void AsyncStorage.getItem(CHAT_HISTORY_FILTER_KEY).then((saved) => {
      if (mounted && !historyFilterChangedRef.current && isChatHistoryFilter(saved)) {
        setHistoryFilter(saved);
      }
    }).catch(() => undefined);
    return () => { mounted = false; };
  }, []);
  const changeHistoryFilter = useCallback((value: ChatHistoryFilter) => {
    historyFilterChangedRef.current = true;
    setHistoryFilter(value);
    void AsyncStorage.setItem(CHAT_HISTORY_FILTER_KEY, value).catch(() => undefined);
  }, []);
  const filteredSessions = useMemo(
    () => filterChatSessions(loadedScope === scope ? sessions : [], historyFilter),
    [historyFilter, sessions, loadedScope, scope],
  );
  const filteredSearchResults = useMemo(
    () => filterChatSearchResults(searchResults, historyFilter),
    [historyFilter, searchResults],
  );
  const listData: Array<ConversationSession | ConversationSearchResult> =
    loadedScope !== scope ? [] : showingSearch ? filteredSearchResults : filteredSessions;
  const visibleSessionIds = useMemo(() => getVisibleSessionIds(listData), [listData]);
  const selectedCount = visibleSessionIds.filter((id) => selectedSessionIds.has(id)).length;
  const allSelected = visibleSessionIds.length > 0 && selectedCount === visibleSessionIds.length;

  const clearSelection = useCallback(() => {
    selectionEpochRef.current += 1;
    setSelectionMode(false);
    setSelectedSessionIds(new Set());
    setDeleteTargets([]);
    setDeleteError(null);
    longPressedSessionIdRef.current = null;
  }, []);

  useEffect(() => {
    clearSelection();
    setSessions([]);
    setLoadedScope(null);
    setErrorScope(null);
  }, [scope, clearSelection]);

  useEffect(() => {
    if (deleting) return;
    setSelectedSessionIds((current) => retainVisibleSelection(current, visibleSessionIds));
    setDeleteTargets((current) => {
      const visible = new Set(visibleSessionIds);
      const next = current.filter((id) => visible.has(id));
      return next.length === current.length ? current : next;
    });
  }, [visibleSessionIds, deleting]);

  useEffect(() => {
    if (!selectionMode) return;
    const subscription = BackHandler.addEventListener("hardwareBackPress", () => {
      if (deletingRef.current) return true;
      if (deleteTargets.length > 0) setDeleteTargets([]);
      else clearSelection();
      return true;
    });
    return () => subscription.remove();
  }, [selectionMode, deleteTargets.length, clearSelection]);

  useEffect(() => {
    if (!actionTarget) return;
    const subscription = BackHandler.addEventListener("hardwareBackPress", () => {
      setActionTarget(null);
      return true;
    });
    return () => subscription.remove();
  }, [actionTarget]);

  const loadSessions = useCallback(
    async (options?: { forceRefresh?: boolean; localOnly?: boolean }) => {
      if (!focusedRef.current) return;
      if (deletingRef.current) {
        reloadAfterDeleteRef.current = true;
        return;
      }
      const requestId = ++loadRequestRef.current;
      syncTaskRef.current?.();
      syncTaskRef.current = null;

      const applyList = (list: ConversationSession[]) => {
        if (requestId !== loadRequestRef.current || scopeRef.current !== scope) return;
        setErrorScope(null);
        setLoadedScope(scope);
        setSessions((previous) => {
          if (areConversationListsEqual(previous, list)) return previous;
          animateNextListChange(reduceMotionRef.current);
          return list;
        });
      };
      const applyError = () => {
        if (requestId === loadRequestRef.current && scopeRef.current === scope) {
          setErrorScope(scope);
        }
      };

      if (options?.forceRefresh) {
        try {
          const list = await conversationsRepo.listSessions(
            selectedProjectId,
            options,
          );
          applyList(list);
        } catch {
          applyError();
        }
        if (requestId !== loadRequestRef.current) return;
        // Chat一覧の明示更新をDocs等の全体sync完了待ちにしない。
        // 会話一覧は上で直接更新し、残りの同期は操作後にバックグラウンドで収束させる。
        syncTaskRef.current = scheduleSyncAfterInteractions(async () => {
          if (requestId !== loadRequestRef.current) return;
          try {
            applyList(await conversationsRepo.listSessionsLocal(selectedProjectId));
          } catch {
            applyError();
          }
        });
        return;
      }

      let localSessions: ConversationSession[] | null = null;
      try {
        localSessions = await conversationsRepo.listSessionsLocal(selectedProjectId);
        applyList(localSessions);
      } catch {
        applyError();
      }
      if (requestId !== loadRequestRef.current) return;

      if (options?.localOnly) return;

      // 初回/再ログイン直後などSQLiteが空のときは、重いDocs同期を含むrunSyncに
      // 会話一覧表示を依存させない。listSessionsはlocalが空の場合だけ
      // /api/conversationsを直接取得するため、通常のlocal-first表示は維持される。
      if (localSessions?.length === 0) {
        try {
          applyList(await conversationsRepo.listSessions(selectedProjectId));
        } catch {
          // Offline/未認証では空のローカル一覧をそのまま表示する。
        }
        if (requestId !== loadRequestRef.current) return;
      }

      if (localSessions?.length && !invitationRefreshInFlight.current) {
        // A new invitation has no existing local row to update. Refresh in
        // the background without waiting for unrelated global sync tasks.
        invitationRefreshInFlight.current = true;
        void conversationsRepo.listSessions(selectedProjectId, { forceRefresh: true })
          .then(applyList)
          .catch(() => { /* Keep the local list available offline. */ })
          .finally(() => { invitationRefreshInFlight.current = false; });
      }

      syncTaskRef.current = scheduleSyncAfterInteractions(async () => {
        if (requestId !== loadRequestRef.current) return;
        try {
          applyList(await conversationsRepo.listSessionsLocal(selectedProjectId));
        } catch {
          applyError();
        }
      });
    },
    [selectedProjectId, scope],
  );
  const loadSessionsRef = useRef(loadSessions);
  loadSessionsRef.current = loadSessions;

  useFocusEffect(
    useCallback(() => {
      focusedRef.current = true;
      // Drawer pin changes do not change route focus. Repository notifications
      // only reread SQLite; they must never start another remote refresh/sync.
      const unsubscribe = subscribeToConversationChanges(() => {
        void loadSessions({ localOnly: true });
      });
      void loadSessions();
      let active = true;
      // Membership invitations do not yet have a push event. Poll only while
      // this screen is focused; repository checks connectivity and token.
      const interval = setInterval(() => {
        if (!active || deletingRef.current || invitationRefreshInFlight.current) return;
        invitationRefreshInFlight.current = true;
        void conversationsRepo.listSessions(selectedProjectId, { forceRefresh: true })
          .then(() => { if (active) void loadSessions({ localOnly: true }); })
          .catch(() => { /* Keep the local history while offline. */ })
          .finally(() => { invitationRefreshInFlight.current = false; });
      }, 30_000);
      return () => {
        active = false;
        clearInterval(interval);
        unsubscribe();
        focusedRef.current = false;
        screenEpochRef.current += 1;
        loadRequestRef.current += 1;
        searchRequestRef.current += 1;
        setSearchVisible(false);
        setSearchQuery("");
        setSearchResults([]);
        setSearching(false);
        setActionTarget(null);
        setRenameTarget(null);
        setSyncTarget(null);
        setGroupPickerVisible(false);
        syncTaskRef.current?.();
        syncTaskRef.current = null;
        clearSelection();
      };
    }, [loadSessions, clearSelection, selectedProjectId]),
  );

  const onRefresh = async () => {
    if (selectionMode || deletingRef.current || deleteTargets.length > 0) return;
    setRefreshing(true);
    // pull-to-refresh は明示操作なのでフル取得する。
    await loadSessions({ forceRefresh: true });
    setRefreshing(false);
  };

  const handleSync = async () => {
    if (!syncTarget || deletingRef.current) return;
    const screenEpoch = screenEpochRef.current;
    setSyncing(true);
    setSyncError(null);
    try {
      await uploadLocalSession(syncTarget.id);
      if (!focusedRef.current || screenEpoch !== screenEpochRef.current) return;
      setSyncTarget(null);
      // 同期直後はサーバーの最新（message_count 等）を反映するためフル取得する。
      await loadSessions({ forceRefresh: true });
    } catch (error) {
      setSyncError(
        error instanceof Error ? error.message : "サーバー同期に失敗しました。",
      );
    } finally {
      setSyncing(false);
    }
  };

  const createRegularChat = useCallback(async () => {
    if (creatingChatRef.current) return;

    creatingChatRef.current = true;
    setCreatingChat(true);
    setCreateChatError(null);

    try {
      const session = await createCurrentCharacterSession(selectedProjectId, {
        localFirst: true,
        userId: user?.user_id,
      });

      setSessions((previous) => [
        session,
        ...previous.filter((item) => item.id !== session.id),
      ]);

      router.push({
        pathname: "/(tabs)/chat/[sessionId]",
        params: {
          sessionId: session.id,
          ...(selectedProjectId ? { projectId: selectedProjectId } : {}),
        },
      });
    } catch (error) {
      setCreateChatError(
        error instanceof Error
          ? error.message
          : "チャットを開始できませんでした。",
      );
    } finally {
      creatingChatRef.current = false;
      setCreatingChat(false);
    }
  }, [router, selectedProjectId]);

  const reloadGroupUsers = useCallback((projectId: string | null) => {
    setGroupPickerLoading(true);
    setGroupPickerError(null);
    void chatApi
      .listGroupUserCandidates(projectId)
      .then((candidates) => {
        setGroupUsers(candidates.users);
        setGroupTotalUsers(candidates.total);
        setGroupProjectReadable(candidates.project_readable);
      })
      .catch((error) =>
        setGroupPickerError(
          error instanceof Error
            ? error.message
            : "ユーザー候補を取得できませんでした。",
        ),
      )
      .finally(() => setGroupPickerLoading(false));
  }, []);

  const detachGroupProject = useCallback(() => {
    setGroupProjectDetached(true);
    setGroupCreateFailedWithProject(false);
    reloadGroupUsers(null);
  }, [reloadGroupUsers]);

  const attachGroupProject = useCallback(() => {
    setGroupProjectDetached(false);
    reloadGroupUsers(selectedProjectId ?? null);
  }, [reloadGroupUsers, selectedProjectId]);

  const openGroupPicker = useCallback(() => {
    if (!isAuthenticated) {
      setCreateChatError("グループチャットにはログインが必要です。");
      return;
    }
    setGroupPickerVisible(true);
    setGroupPickerLoading(true);
    setGroupPickerError(null);
    setGroupCharacters([]);
    setGroupSelectedCharacters([]);
    setGroupUsers([]);
    setGroupSelectedUsers([]);
    setGroupProjectDetached(false);
    setGroupCreateFailedWithProject(false);
    setGroupTotalUsers(0);
    setGroupProjectReadable(true);
    const loadCharacters = characterApi
      .list()
      .catch(() => characterApi.getOfflineList(false))
      .then((characters) => {
        const slugs = Array.from(
          new Set(
            characters
              .filter((character) => character.is_enabled !== false)
              .map((character) => character.slug?.trim())
              .filter((slug): slug is string => Boolean(slug)),
          ),
        );
        setGroupCharacters(slugs);
      })
      .catch((error) =>
        setGroupPickerError(
          error instanceof Error
            ? error.message
            : "キャラクター一覧を取得できませんでした。",
        ),
      );
    const loadUsers = chatApi
      .listGroupUserCandidates(selectedProjectId ?? null)
      .then((candidates) => {
        setGroupUsers(candidates.users);
        setGroupTotalUsers(candidates.total);
        setGroupProjectReadable(candidates.project_readable);
      })
      .catch((error) =>
        setGroupPickerError(
          error instanceof Error
            ? error.message
            : "ユーザー候補を取得できませんでした。",
        ),
      );
    void Promise.all([loadCharacters, loadUsers]).finally(() =>
      setGroupPickerLoading(false),
    );
  }, [isAuthenticated, selectedProjectId]);

  const createGroupChat = useCallback(async () => {
    if (groupCreatingRef.current) return;
    const selectedCharacters = Array.from(
      new Set(
        groupSelectedCharacters.map((item) => item.trim()).filter(Boolean),
      ),
    );
    const selectedUsers = Array.from(
      new Set(groupSelectedUsers.map((item) => item.trim()).filter(Boolean)),
    );
    if (!isAuthenticated) {
      setGroupPickerError("グループチャットにはログインが必要です。");
      return;
    }
    // 自分が自動参加するため、自分+招待1名で2名になる。
    if (selectedCharacters.length + selectedUsers.length < 1) {
      setGroupPickerError(
        "グループチャットには自分以外に1人以上の参加者が必要です。キャラクターまたはユーザーを選択してください。",
      );
      return;
    }
    const effectiveProjectId = groupProjectDetached
      ? null
      : (selectedProjectId ?? null);
    if (effectiveProjectId) {
      const ineligible = groupUsers.filter(
        (user) =>
          selectedUsers.includes(user.id) && user.eligible === false,
      );
      if (ineligible.length > 0) {
        setGroupPickerError(
          `選択中の${ineligible[0].display_name || ineligible[0].username}はこのProjectでは送信できません。Projectを外して開始してください。`,
        );
        return;
      }
    }

    groupCreatingRef.current = true;
    setGroupCreating(true);
    setGroupPickerError(null);
    try {
      const result = await chatApi.createGroupSession(
        selectedCharacters,
        effectiveProjectId,
        selectedUsers,
      );
      await applyForegroundConversationSessions([result.session]);
      setSessions((previous) => [
        result.session,
        ...previous.filter((item) => item.id !== result.session.id),
      ]);
      setGroupPickerVisible(false);
      router.push({
        pathname: "/(tabs)/chat/[sessionId]",
        params: {
          sessionId: result.session.id,
          ...(selectedProjectId ? { projectId: selectedProjectId } : {}),
        },
      });
    } catch (error) {
      setGroupPickerError(
        error instanceof Error ? error.message : "グループチャットの作成に失敗しました。",
      );
      if (effectiveProjectId) {
        setGroupCreateFailedWithProject(true);
      }
    } finally {
      groupCreatingRef.current = false;
      setGroupCreating(false);
    }
  }, [
    groupSelectedCharacters,
    groupSelectedUsers,
    groupUsers,
    groupProjectDetached,
    isAuthenticated,
    router,
    selectedProjectId,
  ]);

  const handleDelete = async () => {
    if (deletingRef.current || !focusedRef.current) return;
    const visible = new Set(visibleSessionIds);
    const targets = deleteTargets.filter((id) => visible.has(id));
    if (targets.length === 0) {
      setDeleteTargets([]);
      return;
    }
    deletingRef.current = true;
    setDeleting(true);
    setDeleteError(null);
    setDeleteNotice(null);
    const selectionEpoch = selectionEpochRef.current;
    // 削除前に開始した一覧/検索の応答で、削除済み行を復活させない。
    loadRequestRef.current += 1;
    searchRequestRef.current += 1;
    syncTaskRef.current?.();
    syncTaskRef.current = null;
    setRefreshing(false);
    setSearching(false);
    try {
      const { deletedIds, failedIds } = await deleteSelectedSessions(
        targets,
        (id) => conversationsRepo.deleteSession(id),
      );
      if (deletedIds.length > 0) {
        void runSync().catch(() => {
          // The durable outbox keeps server deletes pending until connectivity returns.
        });
      }
      const deleted = new Set(deletedIds);
      setSessions((current) => current.filter((session) => !deleted.has(session.id)));
      setSearchResults((current) => current.filter((item) => !deleted.has(item.session_id)));
      // 画面移動やスコープ変更後に、古い選択モードを再表示しない。
      if (selectionEpoch !== selectionEpochRef.current) return;
      setDeleteTargets([]);
      if (failedIds.length > 0) {
        setSelectionMode(true);
        setSelectedSessionIds(new Set(failedIds));
        setDeleteError(
          `${deletedIds.length}件削除しました。${failedIds.length}件を削除できませんでした。選択を残しています。もう一度お試しください。`,
        );
      } else {
        clearSelection();
        setDeleteNotice(`${deletedIds.length}件の会話を削除しました。`);
      }
    } finally {
      deletingRef.current = false;
      setDeleting(false);
      if (reloadAfterDeleteRef.current && focusedRef.current) {
        reloadAfterDeleteRef.current = false;
        void loadSessionsRef.current();
      }
    }
  };

  const handleCopySessionId = async () => {
    if (!actionTarget) return;
    await Clipboard.setStringAsync(actionTarget.id);
    setActionTarget(null);
    setCopiedNotice(true);
  };

  const handleTogglePin = async () => {
    if (!actionTarget) return;
    const target = actionTarget;
    const nextPinned = !target.is_pinned;
    setActionTarget(null);
    try {
      await conversationsRepo.setSessionPinned(target.id, nextPinned);
      const list = await conversationsRepo.listSessionsLocal(selectedProjectId);
      if (focusedRef.current) {
        animateNextListChange(reduceMotionRef.current);
        setSessions(list);
      }
      setPinNotice(
        nextPinned ? "会話をピン留めしました" : "ピン留めを解除しました",
      );
      void runSync()
        .then(() => {
          if (focusedRef.current) void loadSessionsRef.current();
        })
        .catch(() => {
          // The outbox keeps the mutation pending until connectivity returns.
        });
    } catch (error) {
      setPinNotice(
        error instanceof Error
          ? error.message
          : "ピン状態を更新できませんでした。",
      );
    }
  };

  const openRename = () => {
    if (!actionTarget) return;
    setRenameTarget(actionTarget);
    setRenameDraft(actionTarget.title || "");
    setRenameError(null);
    setActionTarget(null);
  };

  const handleRename = async () => {
    if (!renameTarget) return;
    const title = renameDraft.trim();
    if (!title) {
      setRenameError("タイトルを入力してください。");
      return;
    }
    setRenaming(true);
    setRenameError(null);
    try {
      await conversationsRepo.updateTitle(renameTarget.id, title, {
        requireServerSuccess: true,
      });
      setSessions((previous) =>
        previous.map((session) =>
          session.id === renameTarget.id ? { ...session, title } : session,
        ),
      );
      setRenameTarget(null);
    } catch (error) {
      setRenameError(
        error instanceof Error ? error.message : "タイトルの更新に失敗しました。",
      );
    } finally {
      setRenaming(false);
    }
  };

  useEffect(() => {
    const query = searchQuery.trim();
    const requestId = ++searchRequestRef.current;
    if (!focusedRef.current || !searchVisible || !query) {
      setSearchResults([]);
      setSearching(false);
      return;
    }
    let cancelled = false;
    setSearchResults([]);
    setSearching(true);
    const timer = setTimeout(() => {
      void chatRepo
        .search(query, selectedProjectId, 50)
        .then((results) => {
          if (!cancelled && requestId === searchRequestRef.current) setSearchResults(results.slice(0, 50));
        })
        .catch(() => {
          if (!cancelled && requestId === searchRequestRef.current) setSearchResults([]);
        })
        .finally(() => {
          if (!cancelled && requestId === searchRequestRef.current) setSearching(false);
        });
    }, 180);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [searchQuery, searchVisible, selectedProjectId]);

  const startSelection = (sessionId: string) => {
    if (deletingRef.current) return;
    longPressedSessionIdRef.current = sessionId;
    Keyboard.dismiss();
    setActionTarget(null);
    setDeleteNotice(null);
    setSelectionMode(true);
    setSelectedSessionIds((current) => new Set(current).add(sessionId));
  };

  const markSessionOpened = (sessionId: string) => {
    void conversationsRepo.markSessionRead?.(sessionId);
    // The server projection defines ready as an unread completed response.
    // Keep an active ready filter coherent while the durable read request and
    // its follow-up sync are still in flight.
    setSessions((current) => current.map((session) =>
      session.id === sessionId && session.history_status === "ready"
        ? { ...session, history_status: "idle", is_unread: false }
        : session,
    ));
    setSearchResults((current) => current.map((result) =>
      result.session_id === sessionId && result.history_status === "ready"
        ? { ...result, history_status: "idle" }
        : result,
    ));
  };

  const pressSession = (sessionId: string) => {
    if (deletingRef.current) return;
    // 長押しと同じジェスチャーのpressだけを無視し、次のpressInで解除する。
    if (longPressedSessionIdRef.current === sessionId) {
      longPressedSessionIdRef.current = null;
      return;
    }
    if (selectionMode) {
      setSelectedSessionIds((current) => toggleSessionSelection(current, sessionId));
      return;
    }
    if (showingSearch) {
      setSearchVisible(false);
      setSearchQuery("");
    }
    markSessionOpened(sessionId);
    router.push(`/(tabs)/chat/${sessionId}`);
  };

  const selectionCheckbox = (sessionId: string) => (
    <View
      style={styles.selectionIndicator}
      pointerEvents="none"
      importantForAccessibility="no-hide-descendants"
      accessibilityElementsHidden
    >
      <Checkbox.Android
        status={selectedSessionIds.has(sessionId) ? "checked" : "unchecked"}
        color="#c4b5fd"
        uncheckedColor={workspacePalette.muted}
        disabled={deleting}
      />
    </View>
  );

  const sessionInteraction = (sessionId: string) => ({
    onPressIn: () => { longPressedSessionIdRef.current = null; },
    onPress: () => pressSession(sessionId),
    onLongPress: () => startSelection(sessionId),
    delayLongPress: 280,
    disabled: deleting,
    accessibilityRole: selectionMode ? "checkbox" as const : "button" as const,
    accessibilityState: {
      disabled: deleting,
      ...(selectionMode ? { checked: selectedSessionIds.has(sessionId) } : {}),
    },
    accessibilityHint: selectionMode
      ? "タップして選択を切り替えます"
      : "タップして会話を開きます。長押しで複数選択できます",
  });

  const renderSessionActions = (item: ConversationSession) => {
    const localOnly = item.user_id === "" || item.is_local_only === true;
    const menuVisible = actionTarget?.id === item.id;
    const anchor = (
      <IconButton
        icon="dots-vertical"
        iconColor={workspacePalette.muted}
        size={22}
        accessibilityLabel={`${item.title || "無題の会話"}の操作`}
        onPress={(event) => {
          event?.stopPropagation();
          setActionTarget(item);
        }}
      />
    );

    if (!menuVisible) return anchor;

    return (
      <Menu
        testID={`session-actions-menu-${item.id}`}
        visible
        onDismiss={() => {
          setActionTarget((current) => current?.id === item.id ? null : current);
        }}
        anchor={anchor}
        contentStyle={styles.actionMenuContent}
      >
        <Menu.Item
          title="タイトルを編集"
          leadingIcon="pencil-outline"
          onPress={openRename}
        />
        <Menu.Item
          title={item.is_pinned ? "ピン留めを解除" : "ピン留め"}
          leadingIcon={item.is_pinned ? "pin-off-outline" : "pin-outline"}
          disabled={localOnly}
          onPress={() => void handleTogglePin()}
        />
        {localOnly ? (
          <Text style={styles.actionMenuHint}>サーバー同期後に利用できます</Text>
        ) : null}
        <Menu.Item
          title="セッションIDをコピー"
          leadingIcon="content-copy"
          onPress={() => void handleCopySessionId()}
        />
        {localOnly ? (
          <Menu.Item
            title="サーバーへ同期"
            leadingIcon="cloud-upload-outline"
            onPress={() => {
              setSyncTarget(item);
              setActionTarget(null);
            }}
          />
        ) : null}
        <Menu.Item
          title="削除"
          titleStyle={styles.dangerText}
          leadingIcon="delete-outline"
          onPress={() => {
            setDeleteTargets([item.id]);
            setActionTarget(null);
          }}
        />
      </Menu>
    );
  };

  const renderSearchItem = ({ item }: { item: ConversationSearchResult }) => (
    <List.Item
      {...sessionInteraction(item.session_id)}
      testID={`chat-search-result-${item.id}`}
      title={item.title || "無題の会話"}
      description={`${item.snippet}${item.character_name ? ` · ${item.character_name}` : ""}`}
      left={(props) => selectionMode
        ? selectionCheckbox(item.session_id)
        : (
          <List.Icon
            {...props}
            icon={
              item.history_status === "ready"
                ? "check-circle-outline"
                : item.history_status === "needs_attention"
                  ? "alert-circle-outline"
                  : item.is_pinned
                    ? "pin"
                    : "text-search"
            }
            color={
              item.history_status === "needs_attention"
                ? "#f9a8d4"
                : item.history_status === "ready"
                  ? "#89dceb"
                  : item.is_pinned
                    ? "#c4b5fd"
                    : "#89b4fa"
            }
          />
        )}
      style={[styles.listItem, selectionMode && selectedSessionIds.has(item.session_id) && styles.selectedItem]}
    />
  );

  const renderItem = ({ item }: { item: ConversationSession }) => (
    <List.Item
      {...sessionInteraction(item.id)}
      testID={`chat-session-${item.id}`}
      title={`${jobWorkSessionOf(item) ? "[作業] " : ""}${item.title || "New conversation"}`}
      titleStyle={styles.sessionTitle}
      description={
        item.last_activity
          ? `${format(new Date(item.last_activity), "MM/dd HH:mm")} | ${item.message_count} messages`
          : `${item.message_count} messages`
      }
      descriptionStyle={styles.sessionDesc}
      left={(props) => selectionMode
        ? selectionCheckbox(item.id)
        : (
          <List.Icon
            {...props}
            icon={
              item.history_status === "ready"
                ? "check-circle-outline"
                : item.history_status === "needs_attention"
                  ? "alert-circle-outline"
                  : item.is_pinned
                    ? "pin"
                    : "chat"
            }
            color={
              item.history_status === "needs_attention"
                ? "#f9a8d4"
                : item.history_status === "ready"
                  ? "#89dceb"
                  : item.is_pinned
                    ? "#c4b5fd"
                    : "#7c3aed"
            }
          />
        )}
      right={selectionMode ? undefined : () => renderSessionActions(item)}
      style={[styles.listItem, selectionMode && selectedSessionIds.has(item.id) && styles.selectedItem]}
    />
  );

  const groupSelectedTotal =
    groupSelectedCharacters.length + groupSelectedUsers.length;
  // 自分が自動参加するため、自分+招待1名で2名になる。
  const groupCanCreate = groupSelectedTotal >= 1;
  const groupEffectiveProjectId = groupProjectDetached
    ? null
    : (selectedProjectId ?? null);
  const groupIneligibleSelected = groupUsers.filter(
    (user) => groupSelectedUsers.includes(user.id) && user.eligible === false,
  );
  const groupHasIneligibleSelection =
    groupEffectiveProjectId !== null && groupIneligibleSelected.length > 0;
  const groupProjectUnreadable =
    groupEffectiveProjectId !== null && !groupProjectReadable;

  return (
    <View style={styles.container}>
      <ScreenHeader
        title={selectionMode ? `${selectedCount}件選択` : "Chat"}
        subtitle={selectionMode && showingSearch ? `検索結果の${visibleSessionIds.length}件の会話が対象` : undefined}
        showMenu={!selectionMode && !deleting}
        showSettings={!selectionMode && !deleting}
        right={selectionMode ? (
          <IconButton
            icon="close"
            iconColor={workspacePalette.text}
            style={styles.headerIconButton}
            accessibilityLabel="複数選択を終了"
            disabled={deleting}
            onPress={() => { if (!deletingRef.current) clearSelection(); }}
          />
        ) : (
          <View style={styles.headerActions}>
            <ConversationHistoryFilter
              value={historyFilter}
              onChange={changeHistoryFilter}
              disabled={deleting}
            />
            <IconButton
              icon="account-multiple-plus-outline"
              iconColor={workspacePalette.text}
              style={styles.headerIconButton}
              accessibilityLabel="新規グループチャット"
              disabled={!isAuthenticated || deleting}
              onPress={openGroupPicker}
            />
            <IconButton
              icon={searchVisible ? "magnify-close" : "magnify"}
              iconColor={workspacePalette.text}
              style={styles.headerIconButton}
              accessibilityLabel="会話を検索"
              disabled={deleting}
              onPress={() => {
                setSearchVisible((visible) => !visible);
                if (searchVisible) setSearchQuery("");
              }}
            />
          </View>
        )}
      />
      {selectionMode ? (
        <View style={styles.selectionToolbar}>
          <Checkbox.Item
            label={allSelected ? "全選択を解除" : "全選択"}
            accessibilityLabel={allSelected ? "全選択を解除" : "全選択"}
            status={allSelected ? "checked" : selectedCount > 0 ? "indeterminate" : "unchecked"}
            mode="android"
            position="leading"
            color="#c4b5fd"
            uncheckedColor={workspacePalette.muted}
            labelStyle={styles.sessionTitle}
            style={styles.selectAll}
            disabled={deleting || visibleSessionIds.length === 0}
            onPress={() => {
              if (!deletingRef.current) setSelectedSessionIds(allSelected ? new Set() : new Set(visibleSessionIds));
            }}
          />
          <Button
            icon="delete-outline"
            textColor="#f38ba8"
            accessibilityLabel="選択した会話を削除"
            disabled={deleting || selectedCount === 0}
            loading={deleting}
            onPress={() => setDeleteTargets(visibleSessionIds.filter((id) => selectedSessionIds.has(id)))}
          >
            削除
          </Button>
        </View>
      ) : null}
      {deleteError ? (
        <Text style={styles.deleteError} accessibilityRole="alert">{deleteError}</Text>
      ) : null}
      {searchVisible ? (
        <TextInput
          value={searchQuery}
          onChangeText={setSearchQuery}
          mode="flat"
          dense
          autoFocus
          placeholder="会話を検索（最大50件）"
          disabled={selectionMode || deleting || deleteTargets.length > 0}
          style={styles.searchInput}
        />
      ) : null}

      <FlatList<ConversationSession | ConversationSearchResult>
        testID="chat-list"
        data={listData}
        extraData={{ selectionMode, selectedSessionIds, deleting }}
        keyExtractor={(item) => item.id}
        renderItem={({ item }) =>
          "session_id" in item
            ? renderSearchItem({ item })
            : renderItem({ item })
        }
        ItemSeparatorComponent={() => <Divider style={styles.divider} />}
        refreshControl={selectionMode || deleting || deleteTargets.length > 0 ? undefined : (
          <RefreshControl
            refreshing={refreshing}
            onRefresh={onRefresh}
            tintColor="#7c3aed"
          />
        )}
        ListEmptyComponent={loadedScope !== scope && errorScope === scope ? (
          <View style={styles.empty}>
            <Text style={styles.emptyText}>会話一覧を読み込めませんでした。</Text>
            <Button onPress={() => { setErrorScope(null); void loadSessions(); }}>再試行</Button>
          </View>
        ) : loadedScope !== scope ? (
          <View style={styles.empty}>
            <ActivityIndicator color="#7c3aed" />
            <Text style={styles.emptyText}>読み込み中…</Text>
          </View>
        ) : (
          <View style={styles.empty}>
            <Text style={styles.emptyText}>
              {searching
                ? "検索中…"
                : searchVisible && searchQuery.trim()
                  ? historyFilter === "all" ? "検索結果はありません。" : "この状態の検索結果はありません。"
                  : historyFilter !== "all"
                    ? "この状態の会話はありません。"
                  : "No conversations yet."}
            </Text>
            <Text style={styles.emptySubtext}>
              {historyFilter !== "all" && !(searchVisible && searchQuery.trim())
                ? "履歴フィルターを変更してください。"
                : "Create a session to start chatting."}
            </Text>
          </View>
        )}
        contentContainerStyle={
          listData.length === 0 ? styles.emptyContainer : undefined
        }
      />

      {!selectionMode && !deleting ? (
        <FAB
          icon="plus"
          style={styles.fab}
          onPress={() => void createRegularChat()}
          disabled={creatingChat}
          loading={creatingChat}
          color={workspacePalette.text}
          accessibilityLabel="新しいチャット"
        />
      ) : null}

      <Portal>
        <Dialog
          visible={groupPickerVisible}
          onDismiss={() => {
            if (!groupPickerLoading && !groupCreating) {
              setGroupPickerVisible(false);
            }
          }}
          style={styles.dialog}
        >
          <Dialog.Title style={styles.dialogTitle}>Group Chat</Dialog.Title>
          <Dialog.ScrollArea>
            <ScrollView contentContainerStyle={styles.groupDialogContent}>
              <Text style={styles.dialogText}>
                参加するユーザー、AIキャラクターを選択してください。自分も自動で参加します。
              </Text>
              {groupProjectDetached && selectedProjectId ? (
                <Text style={styles.dialogText}>
                  Projectなしで作成します（選択は保持しています）。
                </Text>
              ) : null}
              {groupProjectDetached && selectedProjectId ? (
                <Button onPress={attachGroupProject} disabled={groupCreating}>
                  Project付きに戻す
                </Button>
              ) : null}
              {groupProjectUnreadable ? (
                <Text style={styles.dialogText}>
                  このProjectの情報を確認できませんでした。
                </Text>
              ) : null}
              {groupProjectUnreadable ? (
                <Button onPress={detachGroupProject} disabled={groupCreating}>
                  Projectを外して開始
                </Button>
              ) : null}
              {groupHasIneligibleSelection ? (
                <Text style={styles.dialogText}>
                  選択中の
                  {groupIneligibleSelected
                    .slice(0, 3)
                    .map((user) => user.display_name || user.username)
                    .join("、")}
                  はこのProjectでは送信できません
                  {groupIneligibleSelected[0]?.ineligible_reason
                    ? `（${groupIneligibleSelected[0].ineligible_reason}）`
                    : ""}
                  。
                </Text>
              ) : null}
              {groupHasIneligibleSelection ? (
                <Button onPress={detachGroupProject} disabled={groupCreating}>
                  Projectを外して開始
                </Button>
              ) : null}
              {groupCreateFailedWithProject &&
              groupEffectiveProjectId !== null ? (
                <Text style={styles.dialogText}>
                  Project付きでの作成に失敗しました。Projectを外して作成することもできます（選択は保持しています）。
                </Text>
              ) : null}
              {groupCreateFailedWithProject &&
              groupEffectiveProjectId !== null ? (
                <Button onPress={detachGroupProject} disabled={groupCreating}>
                  Projectを外して開始
                </Button>
              ) : null}
              {groupPickerLoading ? (
                <Text style={styles.dialogText}>読み込み中…</Text>
              ) : null}
              {groupPickerError ? (
                <Text style={styles.groupErrorText}>{groupPickerError}</Text>
              ) : null}
              {!groupPickerLoading && groupCharacters.length === 0 ? (
                <Text style={styles.dialogText}>
                  利用可能なキャラクターがありません。
                </Text>
              ) : null}
              {!groupPickerLoading
                ? groupCharacters.map((slug) => {
                    const selected = groupSelectedCharacters.includes(slug);
                    return (
                      <Button
                        key={slug}
                        mode={selected ? "contained" : "outlined"}
                        buttonColor={selected ? "#7c3aed" : undefined}
                        textColor={workspacePalette.text}
                        style={styles.groupCharacterButton}
                        onPress={() =>
                          setGroupSelectedCharacters((current) =>
                            selected
                              ? current.filter((item) => item !== slug)
                              : [...current, slug],
                          )
                        }
                        disabled={groupCreating}
                      >
                        {slug}
                      </Button>
                    );
                  })
                : null}
              {!groupPickerLoading && groupTotalUsers > 0 ? (
                <Text style={styles.dialogText}>
                  ユーザー（全{groupTotalUsers}件中{groupUsers.length}件表示）
                </Text>
              ) : null}
              {!groupPickerLoading && groupUsers.length === 0 ? (
                <Text style={styles.dialogText}>
                  招待可能なユーザーがいません。
                </Text>
              ) : null}
              {!groupPickerLoading
                ? groupUsers.map((user) => {
                    const selected = groupSelectedUsers.includes(user.id);
                    return (
                      <View key={user.id} style={styles.groupUserRow}>
                        <Button
                          mode={selected ? "contained" : "outlined"}
                          buttonColor={selected ? "#7c3aed" : undefined}
                          textColor={workspacePalette.text}
                          style={styles.groupCharacterButton}
                          onPress={() =>
                            setGroupSelectedUsers((current) =>
                              selected
                                ? current.filter((item) => item !== user.id)
                                : [...current, user.id],
                            )
                          }
                          disabled={groupCreating}
                        >
                          {user.display_name || user.username}
                        </Button>
                        <Text style={styles.dialogText}>
                          @{user.username}
                          {user.eligible === false && user.ineligible_reason
                            ? `（${user.ineligible_reason}）`
                            : ""}
                        </Text>
                      </View>
                    );
                  })
                : null}
            </ScrollView>
          </Dialog.ScrollArea>
          <Dialog.Actions>
            <Button
              onPress={() => setGroupPickerVisible(false)}
              disabled={groupPickerLoading || groupCreating}
            >
              閉じる
            </Button>
            <Button
              onPress={() => void createGroupChat()}
              loading={groupCreating}
              disabled={
                groupPickerLoading ||
                groupCreating ||
                !groupCanCreate ||
                groupHasIneligibleSelection ||
                groupProjectUnreadable
              }
            >
              作成
            </Button>
          </Dialog.Actions>
        </Dialog>

        <Dialog
          visible={!!renameTarget}
          onDismiss={() => {
            if (!renaming) setRenameTarget(null);
          }}
          style={styles.dialog}
        >
          <Dialog.Title style={styles.dialogTitle}>
            セッションタイトルを変更
          </Dialog.Title>
          <Dialog.Content>
            <TextInput
              value={renameDraft}
              onChangeText={setRenameDraft}
              mode="outlined"
              label="タイトル"
              maxLength={200}
              autoFocus
              disabled={renaming}
              onSubmitEditing={() => void handleRename()}
            />
            {renameError ? (
              <Text style={styles.renameError}>{renameError}</Text>
            ) : null}
          </Dialog.Content>
          <Dialog.Actions>
            <Button onPress={() => setRenameTarget(null)} disabled={renaming}>
              キャンセル
            </Button>
            <Button
              onPress={() => void handleRename()}
              loading={renaming}
              disabled={renaming || !renameDraft.trim()}
            >
              保存
            </Button>
          </Dialog.Actions>
        </Dialog>

        <Dialog
          visible={!!syncTarget}
          onDismiss={() => {
            if (syncing) return;
            setSyncTarget(null);
            setSyncError(null);
          }}
          style={styles.dialog}
        >
          <Dialog.Title style={styles.dialogTitle}>サーバーへ同期</Dialog.Title>
          <Dialog.Content>
            <Text style={styles.dialogText}>
              このローカルチャットをサーバーへ保存し、他の端末やログインでも
              参照できるようにします。よろしいですか？
            </Text>
            {syncing ? (
              <ActivityIndicator
                color="#7c3aed"
                style={styles.syncIndicator}
              />
            ) : null}
            {syncError ? (
              <Text style={styles.syncErrorText}>{syncError}</Text>
            ) : null}
          </Dialog.Content>
          <Dialog.Actions>
            <Button
              onPress={() => {
                setSyncTarget(null);
                setSyncError(null);
              }}
              textColor={workspacePalette.muted}
              disabled={syncing}
            >
              キャンセル
            </Button>
            <Button
              onPress={handleSync}
              textColor="#7c3aed"
              disabled={syncing}
            >
              同期
            </Button>
          </Dialog.Actions>
        </Dialog>

        <Dialog
          visible={deleteTargets.length > 0}
          dismissable={!deleting}
          onDismiss={() => {
            if (!deletingRef.current) setDeleteTargets([]);
          }}
          style={styles.dialog}
        >
          <Dialog.Title style={styles.dialogTitle}>
            {deleteTargets.length}件の会話を削除
          </Dialog.Title>
          <Dialog.Content>
            <Text style={styles.dialogText}>
              選択した{deleteTargets.length}件の会話をチャット一覧から削除します。
              サーバー上の会話は接続中のみ削除できます。ローカル専用の会話はオフラインでも削除できます。
            </Text>
          </Dialog.Content>
          <Dialog.Actions>
            <Button onPress={() => { if (!deletingRef.current) setDeleteTargets([]); }} textColor={workspacePalette.muted} disabled={deleting}>
              キャンセル
            </Button>
            <Button
              onPress={() => void handleDelete()}
              textColor="#f38ba8"
              accessibilityLabel="削除を確定"
              loading={deleting}
              disabled={deleting}
            >
              {deleting ? "削除中…" : "削除する"}
            </Button>
          </Dialog.Actions>
        </Dialog>
        <Snackbar
          visible={!!deleteNotice}
          onDismiss={() => setDeleteNotice(null)}
          duration={4000}
          style={styles.snackbar}
        >
          {deleteNotice}
        </Snackbar>
        <Snackbar
          visible={copiedNotice}
          onDismiss={() => setCopiedNotice(false)}
          duration={2200}
          style={styles.snackbar}
        >
          セッションIDをコピーしました
        </Snackbar>
        <Snackbar
          visible={!!pinNotice}
          onDismiss={() => setPinNotice(null)}
          duration={3200}
          style={styles.snackbar}
        >
          {pinNotice}
        </Snackbar>
        <Snackbar
          visible={!!createChatError}
          onDismiss={() => setCreateChatError(null)}
          duration={4000}
          style={styles.snackbar}
        >
          {createChatError}
        </Snackbar>
      </Portal>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: workspacePalette.background },
  headerActions: {
    width: "100%",
    maxWidth: "100%",
    minWidth: 0,
    minHeight: 44,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "flex-end",
    flexWrap: "wrap",
    gap: 2,
  },
  headerIconButton: { width: 44, height: 44, minWidth: 44, minHeight: 44, margin: 0 },
  searchInput: { backgroundColor: workspacePalette.surface, marginHorizontal: 12, marginBottom: 6 },
  listItem: { backgroundColor: workspacePalette.background, paddingVertical: 4 },
  selectedItem: { backgroundColor: "#302445" },
  selectionIndicator: { marginLeft: 12, justifyContent: "center" },
  selectionToolbar: {
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 8,
    backgroundColor: workspacePalette.surface,
  },
  selectAll: { flex: 1, paddingVertical: 4 },
  deleteError: { color: "#f38ba8", paddingHorizontal: 16, paddingVertical: 8 },
  sessionTitle: { color: workspacePalette.text },
  sessionDesc: { color: workspacePalette.muted, fontSize: 12 },
  divider: { backgroundColor: workspacePalette.raised },
  fab: {
    position: "absolute",
    right: 16,
    bottom: 16,
    backgroundColor: "#7c3aed",
  },
  empty: { alignItems: "center", paddingTop: 60 },
  emptyContainer: { flexGrow: 1 },
  emptyText: { color: workspacePalette.muted, fontSize: 16 },
  emptySubtext: { color: workspacePalette.dim, fontSize: 13, marginTop: 4 },
  dialog: { backgroundColor: workspacePalette.surface },
  dialogTitle: { color: workspacePalette.text },
  dialogText: { color: workspacePalette.muted },
  syncIndicator: { marginTop: 12, alignSelf: "flex-start" },
  syncErrorText: { color: "#f38ba8", fontSize: 13, marginTop: 10 },
  actionMenuContent: { backgroundColor: workspacePalette.surface },
  actionMenuHint: { color: workspacePalette.muted, fontSize: 12, paddingHorizontal: 52, paddingBottom: 8 },
  dangerText: { color: "#f38ba8" },
  renameError: { color: "#f38ba8", fontSize: 12, marginTop: 8 },
  groupDialogContent: { paddingVertical: 8, gap: 8 },
  groupCharacterButton: { marginTop: 6 },
  groupUserRow: { gap: 2 },
  groupErrorText: { color: "#f38ba8", fontSize: 13, marginTop: 8 },
  snackbar: { backgroundColor: workspacePalette.raised },
});
