/**
 * Operations → Agent（組織と Agent の組織図画面）
 *
 * 並び: あなた → AoiDots（窓口）→ 直属（秘書・司書・統括）→ 統括の配下のチーム
 *       （タップでリーダー → メンバーを展開）→ 共有の役割 → チーム未所属
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ActivityIndicator,
  AppState,
  Pressable,
  ScrollView,
  StyleSheet,
  TextInput as NativeTextInput,
  View,
} from 'react-native';
import { useFocusEffect, useRouter } from 'expo-router';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { Button, Text } from 'react-native-paper';
import { TemporaryModelPriorityForm } from '../../../features/operations/temporary-model-priority-form';
import { useAuth } from '../../../contexts/AuthContext';
import { useProject } from '../../../contexts/ProjectContext';
import { ScreenHeader } from '../../../components/screen-header';
import { useNetworkStore } from '../../../stores/network';
import { readAgentPending, writeAgentPending, clearAgentPending } from '../../../lib/agents-pending';
import { agentIdentity } from '../../../lib/agent-identity';
import { getConfiguredApiServerFingerprint, isApiHttpError } from '../../../lib/api-client';
import {
  agentApi,
  agentError,
  agentKey,
  agentPending,
  type AgentRevision,
  type AgentTeam,
  type ModelPriorityRule,
  type PriorityCreateItem,
  type TeamRole,
} from '../../../lib/agents-api';
import {
  buildDelegateRevisionPatch,
  buildOrgTree,
  buildOwnerOptions,
  filterOrgTree,
  planTeamAssignment,
  resolveSelectedOwnerId,
  specialtyTeamMemberCount,
  type OrgAgent,
  type OrgNode,
} from '../../../features/operations/agent-org-model';
import {
  readAgentOrgSnapshot,
  writeAgentOrgSnapshot,
  type AgentOrgSnapshot,
} from '../../../features/operations/agent-org-cache';
import {
  AgentDetailSheet,
  AgentOrgCard,
  CreateAgentSheet,
  OrgLegendStrip,
  OrgSectionHeader,
  OwnerFrontDeskSection,
  OwnerPickerBar,
  TeamAccordionCard,
  TeamAssignSheet,
  TreeBranchItem,
  useOrgPalette,
} from '../../../features/operations/agent-org-components';

/** 並列数を制限しながら各 Agent の最新 revision を取得する。 */
async function pooled<T>(tasks: (() => Promise<T>)[], limit = 6): Promise<T[]> {
  const results: T[] = new Array(tasks.length);
  let next = 0;
  await Promise.all(
    Array.from({ length: Math.min(limit, tasks.length) }, async () => {
      while (next < tasks.length) {
        const index = next++;
        results[index] = await tasks[index]();
      }
    }),
  );
  return results;
}

type SyncState = 'idle' | 'loading' | 'ready' | 'offline' | 'stale';

type LoadedContext = {
  server: string;
  identity: string;
  scope: string;
};


export default function AgentOrgScreen() {
  const palette = useOrgPalette();
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const { user } = useAuth();
  const { selectedProjectId, selectedSpaceId } = useProject();
  const networkConnected = useNetworkStore((state) => state.connected !== false);

  const scope = `${user?.user_id}:${selectedProjectId}:${selectedSpaceId}`;

  const [snapshot, setSnapshot] = useState<AgentOrgSnapshot | null>(null);
  const [loadedContext, setLoadedContext] = useState<LoadedContext | null>(null);
  const [syncState, setSyncState] = useState<SyncState>('loading');
  const [selectedOwnerId, setSelectedOwnerId] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [openTeams, setOpenTeams] = useState<Record<string, boolean>>({});
  const [inactiveOpen, setInactiveOpen] = useState(false);

  // ボトムシート状態
  const [detailAgentId, setDetailAgentId] = useState<string | null>(null);
  const [assignAgentId, setAssignAgentId] = useState<string | null>(null);
  const [sheetBusy, setSheetBusy] = useState(false);
  const [clearingPriorityId, setClearingPriorityId] = useState<string | null>(null);
  const [creatingPriority, setCreatingPriority] = useState(false);
  const [sheetFeedback, setSheetFeedback] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  // 新しい Agent を作るシート状態（べき等性・未確認再試行ロジックを継承）
  const [createOpen, setCreateOpen] = useState(false);
  const [createName, setCreateName] = useState('');
  const [createMessage, setCreateMessage] = useState('');
  const [createBusy, setCreateBusy] = useState(false);

  const key = useRef(agentKey());
  const epoch = useRef(0);
  const loadVersion = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const activeRef = useRef(false);
  const pending = useRef<string | null>(null);
  const pendingContext = useRef<string | null>(null);
  const currentScope = useRef(scope);
  currentScope.current = scope;
  const pendingScope = useRef(scope);
  const lastScopeKey = useRef<string | null>(null);
  const toastTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const hasAutoOpenedFirstTeam = useRef(false);

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    if (toastTimer.current) clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToast(null), 3000);
  }, []);

  useEffect(() => {
    return () => {
      if (toastTimer.current) clearTimeout(toastTimer.current);
    };
  }, []);

  const fetchAndSync = useCallback(async () => {
    if (!activeRef.current) return;
    ++loadVersion.current;
    const rev = loadVersion.current;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    let server: string;
    let identity: string;
    try {
      [server, identity] = await Promise.all([
        getConfiguredApiServerFingerprint(),
        agentIdentity(),
      ]);
    } catch {
      if (rev === loadVersion.current && activeRef.current) {
        setSyncState(networkConnected ? 'stale' : 'offline');
      }
      return;
    }

    if (rev !== loadVersion.current || !activeRef.current || controller.signal.aborted) return;

    const scopeServerKey = `${scope}:${server}:${identity}`;
    if (lastScopeKey.current !== scopeServerKey) {
      lastScopeKey.current = scopeServerKey;
      setSnapshot(null);
      setLoadedContext(null);
      setSelectedOwnerId(null);
      setDetailAgentId(null);
      setAssignAgentId(null);
    }

    // 1. まず同一スコープ・同一サーバーのローカルキャッシュを表示（オフラインでも空画面にしない）
    const cached = await readAgentOrgSnapshot(server, identity);
    if (rev !== loadVersion.current || !activeRef.current || controller.signal.aborted) return;
    if (cached) {
      setSnapshot(cached);
      setLoadedContext({ server, identity, scope });
    }

    // 未確認の新規作成ペンディング確認
    const createContext = `create:${scope}:${server}:${identity}`;
    if (!pending.current) {
      const pendingRecord = await readAgentPending(createContext);
      if (rev === loadVersion.current && activeRef.current) {
        const saved =
          agentPending.get(createContext) ??
          (pendingRecord?.kind === 'create'
            ? { key: pendingRecord.key, payload: pendingRecord.name }
            : undefined);
        if (saved) {
          pending.current = saved.payload;
          pendingContext.current = createContext;
          key.current = saved.key;
          setCreateName(saved.payload);
          setCreateMessage('前回の作成結果を確認してください。同じ内容で再試行できます。');
        }
      }
    }

    if (!networkConnected) {
      setSyncState('offline');
      return;
    }

    setSyncState(cached ? 'ready' : 'loading');

    try {
      const [list, teamsRes, catalog, modelCatalog, orgSettings, usersRes, prioritiesRes] = await Promise.all([
        agentApi.list(server, controller.signal, 200),
        agentApi.teams(server, controller.signal).catch(() => ({ teams: [] as AgentTeam[] })),
        agentApi.catalog(server, controller.signal),
        agentApi.models(server, controller.signal).catch(() => null),
        agentApi.orgSettings(server, controller.signal).catch(() => null),
        agentApi.users(server, controller.signal, 200).catch(() => ({ users: [] })),
        agentApi.modelPriorities(server, controller.signal).catch(() => ({ rules: [] as ModelPriorityRule[] })),
      ]);

      if (rev !== loadVersion.current || !activeRef.current || controller.signal.aborted) return;
      if (server !== (await getConfiguredApiServerFingerprint())) return;
      if (identity !== (await agentIdentity())) return;

      const live = list.agents.filter((a) => a.state !== 'retired');
      const revisions = await pooled(
        live.map((agent) => async (): Promise<AgentRevision | null> => {
          try {
            const res = await agentApi.revisions(server, agent.id, controller.signal, 1);
            return res.revisions[0] ?? null;
          } catch {
            return null;
          }
        }),
        6,
      );

      if (rev !== loadVersion.current || !activeRef.current || controller.signal.aborted) return;

      const revById = new Map<string, AgentRevision | null>(
        live.map((agent, index) => [agent.id, revisions[index] ?? null]),
      );
      const nextAgents: OrgAgent[] = list.agents.map((agent) => ({
        ...agent,
        revision: revById.get(agent.id) ?? null,
      }));
      const usersMap = Object.fromEntries(
        (Array.isArray(usersRes?.users) ? usersRes.users : [])
          .filter((item) => item && typeof item.id === 'string' && item.id.trim().length > 0)
          .map((item) => [
            String(item.id).trim(),
            (item.display_name || item.username || '持ち主').trim() || '持ち主',
          ]),
      );
      const nextSnapshot: AgentOrgSnapshot = {
        agents: nextAgents,
        teams: teamsRes.teams ?? [],
        canManage: Boolean(catalog.can_manage),
        savedAt: new Date().toISOString(),
        users: usersMap,
        modelCatalog: modelCatalog ?? null,
        specialtyTeamCount: specialtyTeamMemberCount(orgSettings),
        supervisorPreview: orgSettings?.settings?.job_team?.auto_routes?.plan?.standard?.[0] ?? null,
        modelPriorities: Array.isArray(prioritiesRes?.rules) ? prioritiesRes.rules : [],
        modelLedger: orgSettings?.settings?.job_team?.model_ledger ?? [],
        modelProviders: orgSettings?.settings?.job_team?.providers ?? [],
      };

      setSnapshot(nextSnapshot);
      setLoadedContext({ server, identity, scope });
      setSyncState('ready');
      await writeAgentOrgSnapshot(server, identity, nextSnapshot);
    } catch {
      if (rev !== loadVersion.current || !activeRef.current || controller.signal.aborted) return;
      // 生のエラーは一切表示しない。キャッシュの有無にかかわらず落ち着いた状態にする。
      setSyncState(useNetworkStore.getState().connected === false ? 'offline' : 'stale');
    }
  }, [networkConnected, scope]);

  useFocusEffect(
    useCallback(() => {
      ++epoch.current;
      activeRef.current = true;
      setCreateBusy(false);
      setSheetBusy(false);
      if (pendingScope.current !== scope) {
        pendingScope.current = scope;
        pending.current = null;
        pendingContext.current = null;
        key.current = agentKey();
        setCreateName('');
        setCreateMessage('');
      }
      void fetchAndSync();

      const subscription = AppState.addEventListener('change', (state) => {
        if (state === 'active') {
          activeRef.current = true;
          void fetchAndSync();
        } else {
          activeRef.current = false;
          abortRef.current?.abort();
        }
      });

      return () => {
        ++epoch.current;
        activeRef.current = false;
        abortRef.current?.abort();
        subscription.remove();
      };
    }, [fetchAndSync, scope]),
  );

  const owners = useMemo(
    () =>
      buildOwnerOptions(
        snapshot?.agents ?? [],
        user?.user_id,
        snapshot?.users ?? {},
        user?.username,
      ),
    [snapshot?.agents, snapshot?.users, user?.user_id, user?.username],
  );
  const activeOwnerId = useMemo(
    () => resolveSelectedOwnerId(selectedOwnerId, user?.user_id, owners),
    [selectedOwnerId, user?.user_id, owners],
  );
  const isMine = Boolean(user?.user_id) && activeOwnerId === user?.user_id;
  const ownerDisplayLabel = isMine
    ? 'あなた（持ち主）'
    : snapshot?.users?.[activeOwnerId] || '持ち主';

  const tree = useMemo(
    () =>
      buildOrgTree(activeOwnerId ? snapshot?.agents ?? [] : [], activeOwnerId ? snapshot?.teams ?? [] : [], {
        ownerId: activeOwnerId,
        isMine,
        catalog: snapshot?.modelCatalog ?? null,
        specialtyTeamCount: snapshot?.specialtyTeamCount ?? null,
        supervisorPreview: snapshot?.supervisorPreview ?? null,
      }),
    [snapshot, activeOwnerId, isMine],
  );

  // 初回ロード時、先頭チームを 1 つ開いて構造がすぐ読めるようにする（モック準拠）
  useEffect(() => {
    if (!hasAutoOpenedFirstTeam.current && tree.teams.length > 0) {
      hasAutoOpenedFirstTeam.current = true;
      setOpenTeams({ [tree.teams[0].id]: true });
    }
  }, [tree.teams]);

  const filteredTree = useMemo(() => filterOrgTree(tree, query), [tree, query]);

  const detailNode = detailAgentId ? tree.nodesById[detailAgentId] ?? null : null;
  const assignNode = assignAgentId ? tree.nodesById[assignAgentId] ?? null : null;
  const canManage = Boolean(snapshot?.canManage);
  const canManageOwn = canManage && isMine;
  const modelPriorities = useMemo(
    () => (isMine ? snapshot?.modelPriorities ?? [] : []),
    [isMine, snapshot?.modelPriorities],
  );

  const handleCreatePriority = useCallback(async (rules: PriorityCreateItem[]) => {
    if (!loadedContext || !networkConnected || creatingPriority || !isMine) return;
    setCreatingPriority(true);
    try {
      const result = await agentApi.createModelPriorities(loadedContext.server, rules);
      const keys = new Set(result.rules.map(rule => `${rule.ledger_id}:${rule.use}`));
      if (currentScope.current !== loadedContext.scope) return;
      setSnapshot(current => {
        if (!current) return current;
        const next = { ...current, modelPriorities: [...result.rules, ...(current.modelPriorities ?? []).filter(rule => !keys.has(`${rule.ledger_id}:${rule.use}`) && !result.rules.some(saved => saved.id === rule.id))] };
        void writeAgentOrgSnapshot(loadedContext.server, loadedContext.identity, next);
        return next;
      });
      showToast(`期間限定の優先指示を ${result.rules.length} 件登録しました`);
    } catch {
      showToast('優先指示を登録できませんでした。再読み込みして保存状態を確認してください');
    } finally { setCreatingPriority(false); }
  }, [loadedContext, networkConnected, creatingPriority, isMine, showToast]);

  const handleClearPriorities = useCallback(
    async (rules: ModelPriorityRule[]) => {
      if (!loadedContext || !networkConnected || clearingPriorityId || !isMine || !rules.length) return;
      setClearingPriorityId(rules[0].id);
      try {
        const results = await Promise.allSettled(rules.map(rule => agentApi.deleteModelPriority(loadedContext.server, rule.id)));
        if (currentScope.current !== loadedContext.scope) return;
        const removed = new Set(rules.filter((_, i) => results[i].status === 'fulfilled').map(rule => rule.id));
        setSnapshot(current => {
          if (!current) return current;
          const next: AgentOrgSnapshot = { ...current, modelPriorities: (current.modelPriorities ?? []).filter(rule => !removed.has(rule.id)) };
          void writeAgentOrgSnapshot(loadedContext.server, loadedContext.identity, next);
          return next;
        });
        showToast(removed.size === rules.length ? `${removed.size}件の優先指示を解除しました` : '一部の優先指示を解除できませんでした');
      } finally { setClearingPriorityId(null); }
    }, [clearingPriorityId, loadedContext, networkConnected, isMine, showToast],
  );

  const handleSelectOwner = useCallback((nextOwnerId: string) => {
    setSelectedOwnerId(nextOwnerId);
    setDetailAgentId(null);
    setAssignAgentId(null);
    setSheetFeedback(null);
  }, []);

  const toggleTeam = useCallback((teamId: string) => {
    setOpenTeams((prev) => ({ ...prev, [teamId]: !prev[teamId] }));
  }, []);

  const handleSelectAgent = useCallback((node: OrgNode) => {
    setSheetFeedback(null);
    setAssignAgentId(null);
    setDetailAgentId(node.id);
  }, []);

  const handleOpenTeamAssign = useCallback((node: OrgNode) => {
    setSheetFeedback(null);
    setDetailAgentId(null);
    setAssignAgentId(node.id);
  }, []);

  const handleOpenDetailPage = useCallback(
    (agentId: string) => {
      setDetailAgentId(null);
      router.push({ pathname: '/operations/agents/[agentId]', params: { agentId } });
    },
    [router],
  );

  const handleAssignTeam = useCallback(
    async (node: OrgNode, targetTeamId: string | null, role: TeamRole) => {
      if (sheetBusy || !snapshot || !loadedContext || loadedContext.scope !== scope || !isMine) return;
      const steps = planTeamAssignment(node.id, targetTeamId, role, snapshot.teams);
      if (steps.length === 0) {
        setAssignAgentId(null);
        return;
      }

      const v = epoch.current;
      setSheetBusy(true);
      setSheetFeedback(null);
      try {
        const server = await getConfiguredApiServerFingerprint();
        if (v !== epoch.current || currentScope.current !== scope || server !== loadedContext.server) {
          setSheetFeedback('接続先または範囲が変わりました。再読み込みしてください。');
          return;
        }
        const identity = await agentIdentity();
        if (identity !== loadedContext.identity) return;

        for (const step of steps) {
          await agentApi.patchTeam(server, step.teamId, step.body);
        }

        if (v !== epoch.current) return;
        const targetTeam = targetTeamId ? snapshot.teams.find((t) => t.id === targetTeamId) : null;
        if (targetTeamId) {
          setOpenTeams((prev) => ({ ...prev, [targetTeamId]: true }));
        }
        setAssignAgentId(null);
        showToast(
          targetTeam
            ? `${node.name} を「${targetTeam.name}」チームに入れました`
            : `${node.name} を未所属へ戻しました`,
        );
        void fetchAndSync();
      } catch (e) {
        if (v === epoch.current) {
          setSheetFeedback(agentError(e));
        }
      } finally {
        if (v === epoch.current) setSheetBusy(false);
      }
    },
    [fetchAndSync, isMine, loadedContext, scope, sheetBusy, showToast, snapshot],
  );

  const handleToggleDelegate = useCallback(
    async (source: OrgNode, targetId: string, enable: boolean) => {
      if (sheetBusy || !snapshot || !loadedContext || loadedContext.scope !== scope) return;
      const plan = buildDelegateRevisionPatch(source, targetId, enable, tree, agentKey());
      if (!plan.ok) {
        setSheetFeedback(plan.message);
        return;
      }

      const v = epoch.current;
      setSheetBusy(true);
      setSheetFeedback(null);
      try {
        const server = await getConfiguredApiServerFingerprint();
        if (v !== epoch.current || currentScope.current !== scope || server !== loadedContext.server) {
          setSheetFeedback('接続先または範囲が変わりました。再読み込みしてください。');
          return;
        }
        const identity = await agentIdentity();
        if (identity !== loadedContext.identity) return;

        await agentApi.patchRevision(server, source.id, plan.body);

        if (v !== epoch.current) return;
        showToast(plan.message);
        void fetchAndSync();
      } catch (e) {
        if (v === epoch.current) {
          setSheetFeedback(agentError(e));
        }
      } finally {
        if (v === epoch.current) setSheetBusy(false);
      }
    },
    [fetchAndSync, loadedContext, scope, sheetBusy, showToast, snapshot, tree],
  );

  const handleCreateAgent = useCallback(async () => {
    if (!createName.trim() || createBusy || !canManageOwn || !loadedContext || loadedContext.scope !== scope) {
      return;
    }
    const v = epoch.current;
    setCreateBusy(true);
    setCreateMessage('');
    try {
      const server = await getConfiguredApiServerFingerprint();
      if (v !== epoch.current || currentScope.current !== scope || server !== loadedContext.server) {
        setCreateMessage('接続先または範囲が変わりました。再読み込みしてください。');
        return;
      }
      const identity = await agentIdentity();
      if (identity !== loadedContext.identity) return;

      const context = `create:${scope}:${server}:${identity}`;
      const stored = agentPending.get(context);
      if (stored) {
        pending.current = stored.payload;
        key.current = stored.key;
      }
      if (pendingContext.current && pendingContext.current !== context) {
        setCreateMessage('別の範囲で作成結果が未確認です。元の範囲で確認してください。');
        return;
      }
      const value = createName.trim();
      if (pending.current && pending.current !== value) {
        setCreateMessage('前回の作成結果が不明です。同じ名前で再試行して確認してください。');
        return;
      }

      pending.current = value;
      pendingContext.current = context;
      await writeAgentPending(context, { kind: 'create', key: key.current, name: value });
      if (
        v !== epoch.current ||
        currentScope.current !== scope ||
        server !== (await getConfiguredApiServerFingerprint()) ||
        identity !== (await agentIdentity())
      ) {
        return;
      }
      agentPending.set(context, { key: key.current, payload: value });

      const result = await agentApi.create(server, value, key.current);
      if (
        v !== epoch.current ||
        currentScope.current !== scope ||
        server !== (await getConfiguredApiServerFingerprint()) ||
        identity !== (await agentIdentity())
      ) {
        return;
      }
      await clearAgentPending(context, key.current);
      agentPending.delete(context);
      pending.current = null;
      pendingContext.current = null;
      key.current = agentKey();
      setCreateName('');
      setCreateOpen(false);
      router.push({ pathname: '/operations/agents/[agentId]', params: { agentId: result.agent.id } });
    } catch (e) {
      if (v === epoch.current) {
        if (
          isApiHttpError(e) &&
          e.status >= 400 &&
          e.status < 500 &&
          e.status !== 408 &&
          e.status !== 429 &&
          pendingContext.current
        ) {
          await clearAgentPending(pendingContext.current, key.current);
          agentPending.delete(pendingContext.current);
          pending.current = null;
          pendingContext.current = null;
          key.current = agentKey();
        }
        setCreateMessage(agentError(e));
      }
    } finally {
      if (v === epoch.current) setCreateBusy(false);
    }
  }, [canManageOwn, createBusy, createName, loadedContext, router, scope]);

  const hasAnyOrgContent =
    Boolean(filteredTree.frontDesk) ||
    filteredTree.directStaff.length > 0 ||
    filteredTree.teams.length > 0 ||
    filteredTree.sharedRoles.length > 0 ||
    filteredTree.unassigned.length > 0 ||
    filteredTree.inactive.length > 0;

  return (
    <View style={[styles.screen, { backgroundColor: palette.bg }]}>
      <ScreenHeader
        title="組織と Agent"
        subtitle="組織図 · 共有 API 同期"
        onBack={() => router.back()}
        right={
          <Button compact onPress={() => void fetchAndSync()} accessibilityLabel="組織図を再読み込み">
            更新
          </Button>
        }
      />

      <View style={styles.controlsBar}>
        <View style={styles.searchRow}>
          <NativeTextInput
            value={query}
            onChangeText={setQuery}
            placeholder="Agent やチームを検索…"
            placeholderTextColor={palette.muted}
            accessibilityLabel="Agent やチームを検索"
            style={[
              styles.searchInput,
              {
                backgroundColor: palette.surface,
                borderColor: palette.border,
                color: palette.text,
              },
            ]}
          />
          {canManageOwn ? (
            <Pressable
              onPress={() => setCreateOpen(true)}
              accessibilityRole="button"
              accessibilityLabel="新しい Agent を作る"
              style={({ pressed }) => [
                styles.addBtn,
                {
                  backgroundColor: palette.primaryBg,
                  borderColor: palette.primary,
                  opacity: pressed ? 0.78 : 1,
                },
              ]}
            >
              <Text style={[styles.addBtnText, { color: palette.primary }]}>＋ 作成</Text>
            </Pressable>
          ) : null}
        </View>
        <OwnerPickerBar
          owners={owners}
          selectedOwnerId={activeOwnerId}
          palette={palette}
          onSelectOwner={handleSelectOwner}
        />
        <OrgLegendStrip palette={palette} />
      </View>

      <ScrollView
        style={styles.scroll}
        contentContainerStyle={[
          styles.content,
          { paddingBottom: Math.max(insets.bottom, 16) + 28 },
        ]}
        keyboardShouldPersistTaps="handled"
      >
        {syncState === 'offline' || syncState === 'stale' ? (
          <View
            testID="agent-org-status-banner"
            style={[
              styles.statusCard,
              {
                backgroundColor: palette.surface,
                borderColor: palette.border,
              },
            ]}
          >
            <View style={styles.statusCopy}>
              <Text style={[styles.statusTitle, { color: palette.text }]}>
                {syncState === 'offline'
                  ? 'オフライン表示'
                  : '最新情報を確認できませんでした'}
              </Text>
              <Text style={[styles.statusDesc, { color: palette.muted }]}>
                {snapshot
                  ? '前回取得した組織図を表示しています。接続が戻ったら再読み込みできます。'
                  : '接続後に再読み込みすると、最新の組織図を表示します。'}
              </Text>
            </View>
            <Button compact mode="outlined" onPress={() => void fetchAndSync()}>
              再読み込み
            </Button>
          </View>
        ) : null}

        {syncState === 'loading' && !snapshot ? (
          <View style={styles.loadingCard} testID="agent-org-loading">
            <ActivityIndicator color={palette.primary} />
            <Text style={[styles.loadingText, { color: palette.muted }]}>組織図を読み込んでいます…</Text>
          </View>
        ) : null}

        {!snapshot && (syncState === 'offline' || syncState === 'stale') ? (
          <View
            testID="agent-org-offline-guide"
            style={[
              styles.offlineGuide,
              {
                backgroundColor: palette.surface,
                borderColor: palette.border,
              },
            ]}
          >
            <Text style={[styles.offlineGuideTitle, { color: palette.text }]}>組織の構成</Text>
            <Text style={[styles.offlineGuideLine, { color: palette.muted }]}>
              あなた ⇅ AoiDots（窓口）
            </Text>
            <Text style={[styles.offlineGuideLine, { color: palette.muted }]}>
              └ 直属（秘書・司書・統括）
            </Text>
            <Text style={[styles.offlineGuideLine, { color: palette.muted }]}>
              　└ 統括の配下のチーム（リーダー → メンバー）
            </Text>
            <Text style={[styles.offlineGuideLine, { color: palette.muted }]}>
              　└ 共有の役割・チーム未所属
            </Text>
          </View>
        ) : null}

        {snapshot && !hasAnyOrgContent ? (
          <View style={[styles.emptyBox, { backgroundColor: palette.surface, borderColor: palette.border }]}>
            <Text style={[styles.emptyText, { color: palette.muted }]}>
              {query.trim()
                ? '検索条件に一致する Agent やチームはありません。'
                : 'この持ち主の Agent はありません。'}
            </Text>
          </View>
        ) : null}

        {filteredTree.frontDesk ? (
          <OwnerFrontDeskSection
            frontDesk={filteredTree.frontDesk}
            ownerLabel={ownerDisplayLabel}
            palette={palette}
            onSelectAgent={handleSelectAgent}
          />
        ) : null}

        {isMine && (Boolean(snapshot?.modelLedger?.length) || modelPriorities.length > 0) ? (
          <View style={styles.sectionBlock} testID={modelPriorities.length ? "agent-org-model-priorities-section" : undefined}>
            <TemporaryModelPriorityForm ledger={snapshot?.modelLedger ?? []} providers={snapshot?.modelProviders ?? []} priorities={modelPriorities}
              busy={creatingPriority || Boolean(clearingPriorityId) || !networkConnected || !loadedContext}
              onCreate={rules => void handleCreatePriority(rules)} onClear={rules => void handleClearPriorities(rules)} />
          </View>
        ) : null}

        {filteredTree.directStaff.length > 0 ? (
          <View style={styles.sectionBlock} testID="agent-org-direct-section">
            <OrgSectionHeader
              title={`AoiDots 直属（${filteredTree.directStaff.length} 役）`}
              note="会話と仕事の両方を見る"
              palette={palette}
            />
            <View style={styles.branchList}>
              {filteredTree.directStaff.map((staff, index) => (
                <TreeBranchItem
                  key={staff.id}
                  color={palette.primary}
                  isLast={index === filteredTree.directStaff.length - 1}
                >
                  <AgentOrgCard
                    node={staff}
                    palette={palette}
                    variant={staff.directRole === 'commander' ? 'commander' : 'default'}
                    onPress={() => handleSelectAgent(staff)}
                  />
                </TreeBranchItem>
              ))}
            </View>
          </View>
        ) : null}

        {filteredTree.teams.length > 0 ? (
          <View style={styles.sectionBlock} testID="agent-org-teams-section">
            <OrgSectionHeader
              title={`統括の配下 — ${filteredTree.teams.length} チーム`}
              note="タップで展開"
              palette={palette}
            />
            <View style={styles.branchList}>
              {filteredTree.teams.map((team, index) => {
                const expanded = Boolean(openTeams[team.id]) || Boolean(query.trim());
                return (
                  <TreeBranchItem
                    key={team.id}
                    color={palette.slate}
                    isLast={index === filteredTree.teams.length - 1}
                  >
                    <TeamAccordionCard
                      team={team}
                      expanded={expanded}
                      palette={palette}
                      onToggle={() => toggleTeam(team.id)}
                      onSelectAgent={handleSelectAgent}
                    />
                  </TreeBranchItem>
                );
              })}
            </View>
          </View>
        ) : null}

        {filteredTree.sharedRoles.length > 0 ? (
          <View style={styles.sectionBlock} testID="agent-org-shared-section">
            <OrgSectionHeader
              title="共有の役割（複数チームから参照）"
              note={`${filteredTree.sharedRoles.length} 名`}
              palette={palette}
            />
            <View style={styles.cardList}>
              {filteredTree.sharedRoles.map((sharedNode) => (
                <AgentOrgCard
                  key={sharedNode.id}
                  node={sharedNode}
                  palette={palette}
                  onPress={() => handleSelectAgent(sharedNode)}
                />
              ))}
            </View>
          </View>
        ) : null}

        {snapshot ? (
          <View style={styles.sectionBlock} testID="agent-org-unassigned-section">
            <OrgSectionHeader
              title="チーム未所属"
              note={`${filteredTree.unassigned.length} 件`}
              palette={palette}
            />
            <View
              style={[
                styles.unassignedTray,
                {
                  borderColor: palette.slate,
                  backgroundColor: palette.dark ? '#171926' : '#eef2f6',
                },
              ]}
            >
              {filteredTree.unassigned.length > 0 ? (
                filteredTree.unassigned.map((item) => (
                  <View key={item.id} style={styles.unassignedItem}>
                    <AgentOrgCard
                      node={item}
                      palette={palette}
                      onPress={() => handleSelectAgent(item)}
                    />
                    {canManageOwn ? (
                      <Pressable
                        onPress={() => handleOpenTeamAssign(item)}
                        accessibilityRole="button"
                        accessibilityLabel={`${item.name}をチームへ入れる`}
                        style={({ pressed }) => [
                          styles.moveBtn,
                          {
                            borderColor: palette.primary,
                            backgroundColor: palette.primaryBg,
                            opacity: pressed ? 0.78 : 1,
                          },
                        ]}
                      >
                        <Text style={[styles.moveBtnText, { color: palette.primary }]}>
                          チームへ入れる（タップで選択）
                        </Text>
                      </Pressable>
                    ) : null}
                  </View>
                ))
              ) : (
                <Text style={[styles.unassignedEmpty, { color: palette.muted }]}>
                  未所属の Agent はありません
                </Text>
              )}
            </View>
          </View>
        ) : null}

        {filteredTree.inactive.length > 0 ? (
          <View style={styles.sectionBlock} testID="agent-org-inactive-section">
            <Pressable
              onPress={() => setInactiveOpen((prev) => !prev)}
              accessibilityRole="button"
              accessibilityState={{ expanded: inactiveOpen || Boolean(query.trim()) }}
              style={styles.inactiveToggle}
            >
              <Text style={[styles.sectionTitle, { color: palette.muted }]}>
                {inactiveOpen || query.trim() ? '▾' : '▸'} 停止中・下書き（{filteredTree.inactive.length} 件）
              </Text>
            </Pressable>
            {inactiveOpen || query.trim() ? (
              <View style={styles.cardList}>
                {filteredTree.inactive.map((inactiveNode) => (
                  <AgentOrgCard
                    key={inactiveNode.id}
                    node={inactiveNode}
                    palette={palette}
                    onPress={() => handleSelectAgent(inactiveNode)}
                  />
                ))}
              </View>
            ) : null}
          </View>
        ) : null}

        {snapshot && !canManage ? (
          <Text style={[styles.permissionNote, { color: palette.muted }]}>
            組織の編集や新しい Agent の作成には管理者権限が必要です。
          </Text>
        ) : null}
      </ScrollView>

      {toast ? (
        <View pointerEvents="none" style={[styles.toastWrap, { bottom: Math.max(insets.bottom, 12) + 12 }]}>
          <View style={styles.toastBubble}>
            <Text style={styles.toastText}>{toast}</Text>
          </View>
        </View>
      ) : null}

      <AgentDetailSheet
        node={detailNode}
        tree={tree}
        canManage={canManage}
        canManageTeam={canManageOwn}
        busy={sheetBusy}
        feedback={sheetFeedback}
        palette={palette}
        onClose={() => {
          setDetailAgentId(null);
          setSheetFeedback(null);
        }}
        onOpenDetail={handleOpenDetailPage}
        onOpenTeamAssign={handleOpenTeamAssign}
        onToggleDelegate={(src, targetId, enable) => void handleToggleDelegate(src, targetId, enable)}
      />

      <TeamAssignSheet
        node={assignNode}
        teams={tree.teams}
        busy={sheetBusy}
        feedback={sheetFeedback}
        palette={palette}
        onClose={() => {
          setAssignAgentId(null);
          setSheetFeedback(null);
        }}
        onAssign={(targetNode, teamId, role) => void handleAssignTeam(targetNode, teamId, role)}
      />

      <CreateAgentSheet
        visible={createOpen}
        name={createName}
        busy={createBusy}
        message={createMessage}
        palette={palette}
        onChangeName={setCreateName}
        onCreate={() => void handleCreateAgent()}
        onClose={() => setCreateOpen(false)}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
    width: '100%',
    overflow: 'hidden',
  },
  controlsBar: {
    paddingHorizontal: 12,
    paddingTop: 8,
    paddingBottom: 6,
    gap: 8,
  },
  searchRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    minWidth: 0,
  },
  searchInput: {
    flex: 1,
    minWidth: 0,
    height: 38,
    borderRadius: 19,
    borderWidth: 1,
    paddingHorizontal: 14,
    fontSize: 13,
  },
  addBtn: {
    height: 38,
    paddingHorizontal: 12,
    borderRadius: 19,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
    flexShrink: 0,
  },
  addBtnText: {
    fontSize: 12.5,
    fontWeight: '700',
  },
  scroll: {
    flex: 1,
    width: '100%',
  },
  content: {
    paddingHorizontal: 12,
    paddingTop: 6,
    gap: 14,
  },
  statusCard: {
    borderWidth: 1,
    borderRadius: 12,
    padding: 10,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
    flexWrap: 'wrap',
  },
  statusCopy: {
    flex: 1,
    minWidth: 180,
    gap: 2,
  },
  statusTitle: {
    fontSize: 12.5,
    fontWeight: '700',
  },
  statusDesc: {
    fontSize: 11.5,
    lineHeight: 16,
  },
  loadingCard: {
    paddingVertical: 28,
    alignItems: 'center',
    gap: 10,
  },
  loadingText: {
    fontSize: 12.5,
  },
  offlineGuide: {
    borderWidth: 1,
    borderStyle: 'dashed',
    borderRadius: 14,
    padding: 14,
    gap: 6,
  },
  offlineGuideTitle: {
    fontSize: 13.5,
    fontWeight: '700',
    marginBottom: 2,
  },
  offlineGuideLine: {
    fontSize: 12.5,
    lineHeight: 19,
  },
  emptyBox: {
    borderWidth: 1,
    borderRadius: 12,
    padding: 16,
    alignItems: 'center',
  },
  emptyText: {
    fontSize: 12.5,
  },
  sectionBlock: {
    gap: 8,
    width: '100%',
    minWidth: 0,
  },
  branchList: {
    gap: 9,
    width: '100%',
    minWidth: 0,
  },
  cardList: {
    gap: 8,
    width: '100%',
    minWidth: 0,
  },
  unassignedTray: {
    borderWidth: 1.5,
    borderStyle: 'dashed',
    borderRadius: 14,
    padding: 10,
    gap: 10,
  },
  unassignedItem: {
    gap: 7,
  },
  moveBtn: {
    height: 36,
    borderRadius: 9,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
  },
  moveBtnText: {
    fontSize: 12.5,
    fontWeight: '700',
  },
  unassignedEmpty: {
    textAlign: 'center',
    fontSize: 12,
    paddingVertical: 8,
  },
  inactiveToggle: {
    paddingVertical: 4,
    paddingHorizontal: 2,
  },
  permissionNote: {
    fontSize: 11.5,
    textAlign: 'center',
    paddingVertical: 4,
  },
  toastWrap: {
    position: 'absolute',
    left: 16,
    right: 16,
    alignItems: 'center',
  },
  toastBubble: {
    backgroundColor: '#1e293b',
    borderRadius: 10,
    paddingVertical: 9,
    paddingHorizontal: 14,
    maxWidth: '100%',
  },
  toastText: {
    color: '#ffffff',
    fontSize: 12,
    textAlign: 'center',
  },
  sectionTitle: {
    fontSize: 11.5,
    fontWeight: '700',
  },

});
