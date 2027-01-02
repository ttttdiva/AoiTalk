import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ActivityIndicator,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { Button } from "react-native-paper";
import * as FileSystem from "expo-file-system/legacy";
import * as Sharing from "expo-sharing";
import { useRouter } from "expo-router";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { ApiHttpError } from "../../../lib/api-client";
import {
  jobsApi,
  loadJobAudit,
  type ConversationEntry,
  type ConversationParticipant,
  type ConversationSignal,
  type Job,
  type JobConversation,
} from "../../../lib/jobs-api";
import { goBackOrReplace } from "../../../lib/navigation";
import { useNetworkStore } from "../../../stores/network";
import { Question } from "../jobs-panel";
import { ConversationTimelineNodes, HighlightText } from "./conversation-bubbles";
import { ConversationDetailSheet } from "./conversation-detail-sheet";
import {
  buildTimelineTree,
  collectAncestorChildIds,
  CONV_COLORS,
  formatDurationShortMinutes,
  formatJstDateTime,
  formatWaitingDuration,
  type ConversationFilter,
} from "./types";

const ACTIVE_STATUSES = new Set(["queued", "running", "waiting_human", "waiting_child"]);
const AUTO_RETRY_MS = 5000;
const AUTO_RETRY_MAX = 10;
const ACTIVE_REFRESH_MS = 15000;

const FILTER_OPTIONS: { id: ConversationFilter; label: string }[] = [
  { id: "all", label: "すべて" },
  { id: "human", label: "人が関わる所" },
  { id: "judge", label: "判定と差し戻し" },
  { id: "route", label: "担当の交代" },
];

function statusColor(status: string): string {
  if (status === "failed") return CONV_COLORS.red;
  if (status === "succeeded") return CONV_COLORS.green;
  if (status === "waiting_human") return CONV_COLORS.yellow;
  if (status === "running") return CONV_COLORS.blue;
  if (status === "waiting_child") return CONV_COLORS.mauve;
  return CONV_COLORS.ov;
}

type LoadErrorKind = "none" | "offline" | "not_found" | "failed";

export function JobConversationScreen({
  jobId,
  focusParam,
}: {
  jobId: string;
  focusParam?: string | null;
}) {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const online = useNetworkStore((state) => Boolean(state.connected ?? state.online));

  const [auditBusy,setAuditBusy]=useState(false);
  const [auditError,setAuditError]=useState("");
  async function exportAudit(){
    setAuditBusy(true);setAuditError("");let uri:string|null=null;
    try{if(!FileSystem.cacheDirectory||!(await Sharing.isAvailableAsync()))throw new Error("保存先を選択できません");const content=await loadJobAudit(jobId);uri=FileSystem.cacheDirectory+"aoidots-audit-"+encodeURIComponent(jobId)+".json";await FileSystem.writeAsStringAsync(uri,content);await Sharing.shareAsync(uri,{mimeType:"application/json",dialogTitle:"監査ログを保存"});}
    catch{setAuditError("監査ログを取得・保存できませんでした（所有者のみ利用可能）。");}
    finally{if(uri)await FileSystem.deleteAsync(uri,{idempotent:true}).catch(()=>{});setAuditBusy(false);}
  }
  const [data, setData] = useState<JobConversation | null>(null);
  const [loading, setLoading] = useState(true);
  const [errorKind, setErrorKind] = useState<LoadErrorKind>("none");
  const [retryCount, setRetryCount] = useState(0);

  const [filter, setFilter] = useState<ConversationFilter>("all");
  const [requestExpanded, setRequestExpanded] = useState(false);
  const [expandedChildren, setExpandedChildren] = useState<Set<string>>(() => new Set());
  const [selectedEntry, setSelectedEntry] = useState<ConversationEntry | null>(null);
  const [flashId, setFlashId] = useState<string | null>(null);

  const [liveJob, setLiveJob] = useState<Job | null>(null);
  const [liveJobError, setLiveJobError] = useState(false);
  const [approvalBusy, setApprovalBusy] = useState(false);
  const [approvalError, setApprovalError] = useState("");

  const scrollRef = useRef<ScrollView | null>(null);
  const timelineOffsetY = useRef(0);
  const targetOffsets = useRef<Map<string, number>>(new Map());
  const generationRef = useRef(0);
  const dataRef = useRef<JobConversation | null>(null);
  dataRef.current = data;
  const focusAppliedRef = useRef(false);

  const loadFull = useCallback(async () => {
    if (!jobId) return;
    if (!online) {
      setLoading(false);
      setErrorKind("offline");
      return;
    }
    const gen = ++generationRef.current;
    if (!dataRef.current) setLoading(true);
    try {
      const res = await jobsApi.conversation(jobId);
      if (gen !== generationRef.current) return;
      setData(res);
      setErrorKind("none");
      setRetryCount(0);
    } catch (err) {
      if (gen !== generationRef.current) return;
      const status =
        err instanceof ApiHttpError
          ? err.status
          : typeof (err as { status?: unknown } | null)?.status === "number"
            ? (err as { status: number }).status
            : null;
      setErrorKind(status === 404 ? "not_found" : "failed");
      if (status !== 404) {
        setRetryCount((n) => n + 1);
      }
    } finally {
      if (gen === generationRef.current) setLoading(false);
    }
  }, [jobId, online]);

  const loadDelta = useCallback(async () => {
    const current = dataRef.current;
    if (!jobId || !online) return;
    if (!current?.cursor) {
      await loadFull();
      return;
    }
    const gen = ++generationRef.current;
    try {
      const delta = await jobsApi.conversation(jobId, { after: current.cursor });
      if (gen !== generationRef.current) return;
      setData((prev) => {
        if (!prev) return delta;
        const seen = new Set(prev.entries.map((e) => e.id));
        const merged = [...prev.entries, ...delta.entries.filter((e) => !seen.has(e.id))];
        return { ...delta, entries: merged };
      });
      setErrorKind("none");
      setRetryCount(0);
    } catch {
      if (gen !== generationRef.current) return;
      setErrorKind("failed");
    }
  }, [jobId, loadFull, online]);

  // jobId 変更時の初期化
  useEffect(() => {
    setData(null);
    setSelectedEntry(null);
    setFlashId(null);
    setExpandedChildren(new Set());
    setErrorKind("none");
    setRetryCount(0);
    setLiveJob(null);
    setLiveJobError(false);
    focusAppliedRef.current = false;
    targetOffsets.current.clear();
  }, [jobId]);

  // 初回取得・オンライン復帰時の取得
  useEffect(() => {
    void loadFull();
    return () => {
      generationRef.current += 1;
    };
  }, [loadFull]);

  // 取得失敗時の自動読み直し（生のエラーを上部に積まず、時系列の中で静かに再試行）
  useEffect(() => {
    if (!online || errorKind !== "failed" || retryCount >= AUTO_RETRY_MAX) return;
    const timer = setTimeout(() => {
      void loadFull();
    }, AUTO_RETRY_MS);
    return () => clearTimeout(timer);
  }, [errorKind, loadFull, online, retryCount]);

  // 進行中の仕事は差分取得で更新
  const isActiveJob = Boolean(data && ACTIVE_STATUSES.has(data.job.status));
  useEffect(() => {
    if (!online || !isActiveJob) return;
    const timer = setInterval(() => {
      void loadDelta();
    }, ACTIVE_REFRESH_MS);
    return () => clearInterval(timer);
  }, [isActiveJob, loadDelta, online]);

  // 回答待ちの質問・承認があればライブ Job を読み込む
  const answerableQuestionEntry = useMemo(
    () => (data?.entries ?? []).find((e) => e.kind === "question" && e.question?.answerable) ?? null,
    [data],
  );
  const questionJobId = answerableQuestionEntry?.question?.job_id ?? data?.job.id ?? jobId;

  const loadLiveJob = useCallback(async () => {
    if (!answerableQuestionEntry || !online) return;
    try {
      const next = await jobsApi.get(questionJobId);
      setLiveJob(next);
      setLiveJobError(false);
    } catch {
      setLiveJobError(true);
    }
  }, [answerableQuestionEntry, online, questionJobId]);

  useEffect(() => {
    if (!answerableQuestionEntry) {
      setLiveJob(null);
      setLiveJobError(false);
      return;
    }
    void loadLiveJob();
  }, [answerableQuestionEntry, loadLiveJob]);

  const participants = useMemo(() => {
    const map = new Map<string, ConversationParticipant>();
    for (const p of data?.participants ?? []) map.set(p.key, p);
    return map;
  }, [data]);

  const entriesById = useMemo(() => {
    const map = new Map<string, ConversationEntry>();
    for (const e of data?.entries ?? []) map.set(e.id, e);
    return map;
  }, [data]);

  const timelineTree = useMemo(() => buildTimelineTree(data?.entries ?? []), [data]);

  const handleMeasureTarget = useCallback((targetId: string, y: number) => {
    targetOffsets.current.set(targetId, y);
  }, []);

  const jumpToEntry = useCallback(
    (targetId: string, entry?: ConversationEntry) => {
      if (entry && dataRef.current) {
        const ancestors = collectAncestorChildIds(dataRef.current.entries, entry.id);
        if (entry.kind === "child") ancestors.push(entry.id);
        if (ancestors.length > 0) {
          setExpandedChildren((prev) => {
            const next = new Set(prev);
            for (const id of ancestors) next.add(id);
            return next;
          });
        }
        setFlashId(entry.id);
      }
      setTimeout(() => {
        const offset = targetOffsets.current.get(targetId);
        if (offset !== undefined) {
          scrollRef.current?.scrollTo({
            y: Math.max(0, timelineOffsetY.current + offset - 12),
            animated: true,
          });
        }
      }, 40);
    },
    [],
  );

  // ?focus= または focus_entry_id の初期適用
  useEffect(() => {
    if (!data || focusAppliedRef.current) return;
    const targetKey = focusParam ? `child:${focusParam}` : data.focus_entry_id;
    if (!targetKey) return;
    const matched =
      entriesById.get(targetKey) ??
      data.entries.find((e) => e.id === focusParam || e.child?.job_id === focusParam);
    if (!matched) return;
    focusAppliedRef.current = true;
    jumpToEntry(matched.id, matched);
  }, [data, entriesById, focusParam, jumpToEntry]);

  const handleJumpSignal = useCallback(
    (sig: ConversationSignal) => {
      setFilter("all");
      const target = sig.jump_entry_id ? entriesById.get(sig.jump_entry_id) : undefined;
      const loopGroupId =
        sig.meta && typeof (sig.meta as { loop_group_id?: unknown }).loop_group_id === "string"
          ? (sig.meta as { loop_group_id: string }).loop_group_id
          : null;
      if (loopGroupId) {
        jumpToEntry(`loop:${loopGroupId}`, target);
      } else if (target) {
        jumpToEntry(target.id, target);
      }
    },
    [entriesById, jumpToEntry],
  );

  const handleToggleChild = useCallback((id: string) => {
    setExpandedChildren((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const handleApprove = async (approved: boolean) => {
    if (!liveJob || !answerableStep || approvalBusy) return;
    setApprovalBusy(true);
    setApprovalError("");
    try {
      await jobsApi.approve(liveJob.id, answerableStep.id, approved);
      await Promise.all([loadFull(), loadLiveJob()]);
    } catch {
      setApprovalError("操作できませんでした。接続を確認してください。");
    } finally {
      setApprovalBusy(false);
    }
  };

  const signals = data?.signals ?? [];
  const warnCount = signals.filter((s) => s.severity === "warn" || s.severity === "bad").length;
  const requestEntry = useMemo(
    () => (data?.entries ?? []).find((e) => e.kind === "request") ?? null,
    [data],
  );

  const metaParts = data
    ? [
        data.job.created_at ? `依頼 ${formatJstDateTime(data.job.created_at)}` : null,
        data.job.duration_ms != null ? `所要 ${formatDurationShortMinutes(data.job.duration_ms)}` : null,
        data.job.autonomy === "autonomous" ? "確認なし（自律）" : null,
        data.job.origin.label || null,
      ].filter(Boolean)
    : [];

  const answerableStep =
    answerableQuestionEntry?.question && liveJob
      ? (liveJob.steps ?? []).find((s) => s.id === answerableQuestionEntry.question?.step_id) ?? null
      : null;

  const waitingText = answerableQuestionEntry?.question?.waiting_since
    ? formatWaitingDuration(answerableQuestionEntry.question.waiting_since)
    : "";

  const headerStatusColor = data ? statusColor(data.job.status) : CONV_COLORS.ov;

  return (
    <KeyboardAvoidingView
      style={styles.screen}
      behavior={Platform.OS === "ios" ? "padding" : undefined}
      testID="job-conversation-screen"
    >
      {/* 見出し（2 行構成、モック準拠） */}
      <View
        style={[
          styles.header,
          {
            paddingTop: insets.top + 8,
            paddingLeft: insets.left + 12,
            paddingRight: insets.right + 12,
          },
        ]}
      >
        <View style={styles.headerRow}>
          <Pressable
            testID="conversation-back-button"
            accessibilityRole="button"
            accessibilityLabel="戻る"
            onPress={() => goBackOrReplace(router, "/operations")}
            style={styles.backBtn}
          >
            <Text style={styles.backGlyph}>‹</Text>
          </Pressable>
          <View style={styles.headerCopy}>
            <Text style={styles.headerTitle} numberOfLines={2}>
              {data?.job.title ?? "仕事のやり取り"}
            </Text>
            {data ? (
              <View style={styles.headerSubRow}>
                <View style={[styles.statusPill, { borderColor: headerStatusColor }]}>
                  <Text style={[styles.statusPillText, { color: headerStatusColor }]}>
                    {data.job.status_label}
                  </Text>
                </View>
                {metaParts.length > 0 ? (
                  <Text style={styles.headerMeta} numberOfLines={2}>
                    {metaParts.join(" · ")}
                  </Text>
                ) : null}
              </View>
            ) : null}
          </View>
        </View>
      </View>

      {/* 1 列スクロール領域 */}
      <ScrollView
        ref={scrollRef}
        style={styles.scroller}
        contentContainerStyle={[
          styles.scrollerContent,
          { paddingBottom: answerableQuestionEntry ? 16 : insets.bottom + 20 },
        ]}
        keyboardShouldPersistTaps="handled"
      >
        {/* 気づきチップ（横スクロール） */}
        {data && signals.length > 0 ? (
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={styles.chipsRow}
            testID="conversation-signal-chips"
          >
            {signals.map((sig) => {
              const isWarn = sig.severity === "warn" || sig.severity === "bad";
              const isOk = sig.severity === "ok";
              return (
                <Pressable
                  key={sig.id}
                  testID={`conversation-signal-chip-${sig.id}`}
                  accessibilityRole="button"
                  accessibilityLabel={`気づき: ${sig.title}`}
                  onPress={() => handleJumpSignal(sig)}
                  style={[
                    styles.chip,
                    isWarn ? styles.chipWarn : isOk ? styles.chipOk : styles.chipInfo,
                  ]}
                >
                  <Text
                    style={[
                      styles.chipText,
                      isWarn
                        ? styles.chipTextWarn
                        : isOk
                          ? styles.chipTextOk
                          : styles.chipTextInfo,
                    ]}
                  >
                    {isWarn ? "⚠ " : ""}
                    {sig.title}
                  </Text>
                </Pressable>
              );
            })}
          </ScrollView>
        ) : null}

        {/* 絞り込みチップ（横スクロール） */}
        {data ? (
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={styles.chipsRow}
            testID="conversation-filter-chips"
          >
            {FILTER_OPTIONS.map((opt) => {
              const active = filter === opt.id;
              return (
                <Pressable
                  key={opt.id}
                  testID={`conversation-filter-${opt.id}`}
                  accessibilityRole="button"
                  accessibilityState={{ selected: active }}
                  onPress={() => setFilter(opt.id)}
                  style={[styles.chip, active ? styles.chipActive : undefined]}
                >
                  <Text style={[styles.chipText, active ? styles.chipTextActive : undefined]}>
                    {opt.label}
                  </Text>
                </Pressable>
              );
            })}
            <Pressable
              testID="conversation-signal-summary-chip"
              accessibilityRole="button"
              onPress={() => {
                const first =
                  signals.find((s) => s.severity === "warn" || s.severity === "bad") ?? signals[0];
                if (first) handleJumpSignal(first);
              }}
              style={styles.chip}
            >
              <Text style={styles.chipText}>
                気づき {signals.length}
                {warnCount > 0 ? `（注意 ${warnCount}）` : ""}
              </Text>
            </Pressable>
          </ScrollView>
        ) : null}

        {data&&<View><Button compact mode="outlined" disabled={!online||auditBusy} onPress={()=>void exportAudit()}>{auditBusy?"取得中…":"監査JSONを保存"}</Button>{auditError?<Text accessibilityRole="alert">{auditError}</Text>:null}</View>}
        {/* 依頼の原文カード（タップで 2 行⇔全文） */}
        {data && data.job.goal ? (
          <Pressable
            testID="conversation-request-pin"
            accessibilityRole="button"
            accessibilityLabel="依頼の原文を開閉"
            onPress={() => setRequestExpanded((v) => !v)}
            style={styles.requestCard}
          >
            <View style={styles.requestHeaderRow}>
              <Text style={styles.requestLabel}>依頼の原文</Text>
              <Text style={styles.requestToggle}>{requestExpanded ? "畳む" : "全文"}</Text>
            </View>
            <HighlightText
              text={data.job.goal}
              mark={requestEntry?.mark}
              style={styles.requestText}
              numberOfLines={requestExpanded ? undefined : 2}
            />
          </Pressable>
        ) : null}

        {/* 時系列エリア */}
        <View
          style={styles.timeline}
          testID="conversation-timeline"
          onLayout={(ev) => {
            timelineOffsetY.current = ev.nativeEvent.layout.y;
          }}
        >
          {/* 初回読み込み中 */}
          {loading && !data ? (
            <View style={styles.stateCard} testID="conversation-loading">
              <ActivityIndicator size="small" color={CONV_COLORS.blue} />
              <Text style={styles.stateText}>やり取りを読み込んでいます…</Text>
            </View>
          ) : null}

          {/* 未取得時のオフライン・取得失敗状態（空の一覧に見せず、時系列の中に 1 つの状態として出す） */}
          {!loading && !data && errorKind === "offline" ? (
            <View style={styles.stateCard} testID="conversation-offline-state">
              <Text style={styles.stateTitle}>接続すると表示します</Text>
              <Text style={styles.stateText}>
                オフラインのため仕事のやり取りを読み込めません。接続後に自動で読み直します。
              </Text>
              <Button mode="outlined" compact onPress={() => void loadFull()}>
                今すぐ読み直す
              </Button>
            </View>
          ) : null}

          {!loading && !data && errorKind === "failed" ? (
            <View style={styles.stateCard} testID="conversation-error-state">
              <Text style={styles.stateTitle}>やり取りを読み込めませんでした</Text>
              <Text style={styles.stateText}>
                自動で読み直します。接続を確認してください。
              </Text>
              <Button mode="outlined" compact onPress={() => void loadFull()}>
                今すぐ読み直す
              </Button>
            </View>
          ) : null}

          {!loading && !data && errorKind === "not_found" ? (
            <View style={styles.stateCard} testID="conversation-not-found-state">
              <Text style={styles.stateTitle}>仕事が見つかりませんでした</Text>
              <Text style={styles.stateText}>
                削除されたか、閲覧権限がない可能性があります。
              </Text>
            </View>
          ) : null}

          {/* タイムライン本体 */}
          {data ? (
            <ConversationTimelineNodes
              nodes={timelineTree}
              participants={participants}
              selectedId={selectedEntry?.id ?? null}
              flashId={flashId}
              filter={filter}
              expandedChildren={expandedChildren}
              onToggleChild={handleToggleChild}
              onSelect={(entry) => setSelectedEntry(entry)}
              onMeasureTarget={handleMeasureTarget}
            />
          ) : null}

          {/* 取得済みデータ表示中の再接続・再読込インライン状態 */}
          {data && (!online || errorKind === "failed") ? (
            <View style={styles.inlineStatusRow} testID="conversation-stale-status">
              <Text style={styles.inlineStatusText}>
                {!online
                  ? "オフラインです。再接続すると最新の状態を読み直します。"
                  : "最新の状態を読み込めませんでした。自動で読み直します。"}
              </Text>
              <Button compact onPress={() => void loadFull()}>
                読み直す
              </Button>
            </View>
          ) : null}
        </View>
      </ScrollView>

      {/* 回答待ちの画面下固定バー（JobCard の Question を再利用） */}
      {answerableQuestionEntry ? (
        <View
          testID="conversation-answer-bar"
          style={[styles.answerBar, { paddingBottom: Math.max(insets.bottom, 10) }]}
        >
          <View style={styles.answerHeader}>
            <Text style={styles.answerBadge}>
              {answerableQuestionEntry.question?.waiting_since ? "回答待ち" + (waitingText ? " · " + waitingText : "") : "後から回答できます"}
            </Text>
          </View>
          {answerableQuestionEntry.body ? (
            <Text style={styles.answerQuestion} numberOfLines={3}>
              {answerableQuestionEntry.body}
            </Text>
          ) : null}
          {answerableQuestionEntry.question?.hidden_reason ? (
            <Text style={styles.answerReason}>
              {answerableQuestionEntry.question.hidden_reason}
            </Text>
          ) : null}

          {!online ? (
            <Text style={styles.answerNote}>接続すると回答を送信できます。</Text>
          ) : liveJob && answerableStep ? (
            answerableQuestionEntry.question?.kind === "wait_approval" ? (
              <View style={styles.approvalRow}>
                <Button
                  mode="contained"
                  compact
                  disabled={approvalBusy}
                  onPress={() => void handleApprove(true)}
                >
                  承認
                </Button>
                <Button
                  mode="outlined"
                  compact
                  disabled={approvalBusy}
                  onPress={() => void handleApprove(false)}
                >
                  却下
                </Button>
                {approvalError ? <Text style={styles.answerReason}>{approvalError}</Text> : null}
              </View>
            ) : (
              <Question
                job={liveJob}
                step={answerableStep}
                hidePrompt
                horizontalOptions
                refresh={() => {
                  void loadFull();
                  void loadLiveJob();
                }}
              />
            )
          ) : liveJobError ? (
            <View style={styles.approvalRow}>
              <Text style={styles.answerNote}>回答欄を読み込めませんでした。</Text>
              <Button compact onPress={() => void loadLiveJob()}>
                読み直す
              </Button>
            </View>
          ) : (
            <Text style={styles.answerNote}>回答欄を読み込んでいます…</Text>
          )}
        </View>
      ) : null}

      {/* 発言を押したときの下部シート */}
      <ConversationDetailSheet
        rootJobId={data?.job.id ?? jobId}
        entry={selectedEntry}
        participants={participants}
        signals={signals}
        online={online}
        onClose={() => setSelectedEntry(null)}
      />
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
    backgroundColor: CONV_COLORS.crust,
  },
  header: {
    borderBottomWidth: 1,
    borderBottomColor: CONV_COLORS.s1,
    backgroundColor: CONV_COLORS.crust,
    paddingBottom: 8,
  },
  headerRow: {
    flexDirection: "row",
    alignItems: "flex-start",
    gap: 6,
    minWidth: 0,
  },
  backBtn: {
    minWidth: 34,
    minHeight: 34,
    alignItems: "center",
    justifyContent: "center",
  },
  backGlyph: {
    color: CONV_COLORS.blue,
    fontSize: 26,
    lineHeight: 28,
    fontWeight: "600",
  },
  headerCopy: {
    flex: 1,
    minWidth: 0,
  },
  headerTitle: {
    color: CONV_COLORS.text,
    fontSize: 16,
    fontWeight: "700",
    lineHeight: 21,
    flexShrink: 1,
  },
  headerSubRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    gap: 6,
    marginTop: 4,
    minWidth: 0,
  },
  statusPill: {
    borderWidth: 1,
    borderRadius: 999,
    paddingHorizontal: 9,
    paddingVertical: 1,
  },
  statusPillText: {
    fontSize: 11.5,
    fontWeight: "600",
  },
  headerMeta: {
    color: CONV_COLORS.ov,
    fontSize: 12,
    flexShrink: 1,
    minWidth: 0,
  },
  scroller: {
    flex: 1,
  },
  scrollerContent: {
    paddingTop: 6,
  },
  chipsRow: {
    flexDirection: "row",
    gap: 6,
    paddingHorizontal: 12,
    paddingVertical: 4,
  },
  chip: {
    borderWidth: 1,
    borderColor: CONV_COLORS.s2,
    backgroundColor: CONV_COLORS.base,
    borderRadius: 999,
    paddingHorizontal: 10,
    paddingVertical: 5,
  },
  chipWarn: {
    borderColor: "rgba(249,226,175,0.6)",
    backgroundColor: "rgba(249,226,175,0.1)",
  },
  chipInfo: {
    borderColor: CONV_COLORS.s2,
  },
  chipOk: {
    borderColor: "rgba(166,227,161,0.5)",
  },
  chipActive: {
    backgroundColor: CONV_COLORS.s1,
    borderColor: CONV_COLORS.s2,
  },
  chipText: {
    color: CONV_COLORS.sub,
    fontSize: 12.5,
  },
  chipTextWarn: {
    color: CONV_COLORS.yellow,
  },
  chipTextInfo: {
    color: CONV_COLORS.blue,
  },
  chipTextOk: {
    color: CONV_COLORS.green,
  },
  chipTextActive: {
    color: CONV_COLORS.text,
    fontWeight: "600",
  },
  requestCard: {
    marginHorizontal: 12,
    marginTop: 6,
    marginBottom: 4,
    borderLeftWidth: 3,
    borderLeftColor: CONV_COLORS.teal,
    backgroundColor: CONV_COLORS.base,
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 7,
  },
  requestHeaderRow: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    marginBottom: 2,
  },
  requestLabel: {
    color: CONV_COLORS.teal,
    fontSize: 12,
    fontWeight: "700",
  },
  requestToggle: {
    color: CONV_COLORS.blue,
    fontSize: 11.5,
  },
  requestText: {
    color: CONV_COLORS.text,
    fontSize: 13,
    lineHeight: 19,
    flexShrink: 1,
  },
  timeline: {
    paddingHorizontal: 12,
    paddingTop: 6,
    gap: 8,
    minWidth: 0,
  },
  stateCard: {
    marginVertical: 20,
    backgroundColor: CONV_COLORS.base,
    borderWidth: 1,
    borderColor: CONV_COLORS.s1,
    borderRadius: 12,
    paddingHorizontal: 16,
    paddingVertical: 20,
    alignItems: "center",
    gap: 8,
  },
  stateTitle: {
    color: CONV_COLORS.text,
    fontSize: 14,
    fontWeight: "700",
    textAlign: "center",
  },
  stateText: {
    color: CONV_COLORS.sub,
    fontSize: 13,
    textAlign: "center",
    lineHeight: 19,
  },
  inlineStatusRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 6,
    backgroundColor: CONV_COLORS.base,
    borderWidth: 1,
    borderStyle: "dashed",
    borderColor: CONV_COLORS.s2,
    borderRadius: 10,
    paddingHorizontal: 10,
    paddingVertical: 6,
  },
  inlineStatusText: {
    color: CONV_COLORS.sub,
    fontSize: 12,
    flexShrink: 1,
  },
  answerBar: {
    borderTopWidth: 1,
    borderTopColor: CONV_COLORS.s1,
    backgroundColor: CONV_COLORS.base,
    paddingHorizontal: 12,
    paddingTop: 8,
    gap: 6,
  },
  answerHeader: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
  },
  answerBadge: {
    color: CONV_COLORS.yellow,
    fontSize: 12.5,
    fontWeight: "700",
  },
  answerQuestion: {
    color: CONV_COLORS.text,
    fontSize: 13,
    lineHeight: 18,
  },
  answerReason: {
    color: CONV_COLORS.red,
    fontSize: 12,
    lineHeight: 17,
  },
  answerNote: {
    color: CONV_COLORS.sub,
    fontSize: 12,
  },
  approvalRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    gap: 8,
  },
});
