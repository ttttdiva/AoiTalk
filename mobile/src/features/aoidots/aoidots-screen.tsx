/**
 * AoiDots の常駐会話の画面（Web の AoiDots パネルと同じ機能）。
 *
 * 会話を主領域とし、仕事・稼働履歴・実行設定は独立したタブに分ける。
 */

import React, { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  ActivityIndicator,
  FlatList,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  View,
  type NativeScrollEvent,
  type NativeSyntheticEvent,
} from "react-native";
import { Button, Dialog, Icon, IconButton, Portal, Text } from "react-native-paper";
import { useRouter } from "expo-router";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { ScreenHeader } from "../../components/screen-header";
import { ChatTextInput } from "../conversation/chat-input-theme";
import { ChatMarkdown } from "../conversation/components/ChatMarkdown";
import { goBackOrReplace } from "../../lib/navigation";
import type { AoiDotsJobSummary, AoiDotsStateSnapshot } from "../../lib/aoidots-api";
import {
  aoidotsJobStatusLabel,
  aoidotsJobStatusTone,
  isActiveAoiDotsJob,
  isTerminalAoiDotsJob,
  isReportMessage,
  type AoiDotsExternalReview,
  type AoiDotsJobTone,
  type AoiDotsLocalMessage,
  type AoiDotsStreamingMessage,
} from "./aoidots-thread-state";
import { useAoiDotsResident } from "./use-aoidots-resident";
import { AoiDotsControlPlane } from "./aoidots-control-plane";
import { AoiDotsTimeline } from "./aoidots-timeline";
import { AoiDotsContextSettings } from "./aoidots-context-settings";

const C = {
  crust: "#11111b",
  base: "#1e1e2e",
  surface: "#262637",
  s1: "#313244",
  text: "#cdd6f4",
  sub: "#a6adc8",
  ov: "#7f849c",
  primary: "#7c3aed",
  blue: "#89b4fa",
  mauve: "#cba6f7",
  green: "#a6e3a1",
  yellow: "#f9e2af",
  red: "#f38ba8",
} as const;

const TONE_COLORS: Record<AoiDotsJobTone, string> = {
  running: C.blue,
  waiting: C.yellow,
  failed: C.red,
  done: C.green,
  neutral: C.sub,
};

function formatMessageTime(value?: string | null): string | null {
  if (!value) return null;
  const timestamp = new Date(value);
  if (Number.isNaN(timestamp.getTime())) return null;
  const hours = String(timestamp.getHours()).padStart(2, "0");
  const minutes = String(timestamp.getMinutes()).padStart(2, "0");
  return `${hours}:${minutes}`;
}

function JobRow({ job }: { job: AoiDotsJobSummary }) {
  const router = useRouter();
  const color = TONE_COLORS[aoidotsJobStatusTone(job.status)];
  return (
    <View testID={`aoidots-job-item-${job.id}`} style={styles.jobRow}>
      <View style={styles.jobTitleRow}>
        <Text style={styles.jobTitle} numberOfLines={1}>{job.title}</Text>
        <Text style={[styles.jobStatus, { color, borderColor: color }]}>
          {job.management_state === "paused" ? "再開予定" : aoidotsJobStatusLabel(job.status)}
        </Text>
      </View>
      {job.assignee || job.step ? (
        <Text style={styles.jobMeta} numberOfLines={1}>
          {[job.assignee ? `担当: ${job.assignee}` : null, job.step ? `工程: ${job.step}` : null]
            .filter(Boolean)
            .join("　")}
        </Text>
      ) : null}
      {job.last_progress ? (
        <Text style={styles.jobProgress} numberOfLines={2}>{job.last_progress}</Text>
      ) : null}
      {job.waiting_question ? (
        <Text accessibilityRole="alert" style={styles.jobQuestion}>
          待っている質問: {job.waiting_question}
        </Text>
      ) : null}
      {job.unanswered_questions?.length ? <View>
        <Text style={styles.jobMeta}>{isTerminalAoiDotsJob(job.status) ? "終了後も回答できます" : "回答を待たずに進行中"} · 確認事項 {job.unanswered_questions.length}件</Text>
        <Text style={styles.jobProgress} numberOfLines={2}>{job.unanswered_questions[0].question}</Text>
        <Button compact onPress={() => router.push({ pathname: "/operations/jobs/[jobId]", params: { jobId: job.id } })}>確認事項に回答</Button>
      </View> : null}
    </View>
  );
}

function JobStatusPanel({
  snapshot,
  loading,
  error,
  online,
  onRetry,
}: {
  snapshot: AoiDotsStateSnapshot | null;
  loading: boolean;
  error: string | null;
  online: boolean;
  onRetry: () => void;
}) {
  const jobs = snapshot?.jobs ?? [];
  const activeJobs = jobs.filter((job) => isActiveAoiDotsJob(job.status) || job.management_state === "paused");
  const terminalJobs = jobs.filter((job) => isTerminalAoiDotsJob(job.status) && job.management_state !== "paused");
  const unknownJobs = jobs.filter((job) => !isActiveAoiDotsJob(job.status) && !isTerminalAoiDotsJob(job.status));
  const waitingCount = activeJobs.filter((job) => Boolean(job.waiting_question)).length;
  const unreported = snapshot?.unreported ?? [];
  return (
    <ScrollView testID="aoidots-status-strip" style={styles.list} contentContainerStyle={styles.jobPanel}
      keyboardShouldPersistTaps="handled">
      <View style={styles.stripHeader}>
        <Icon source="briefcase-outline" size={16} color={C.blue} />
        <Text style={styles.stripTitle}>進行中・待機中の仕事</Text>
        <Text testID="aoidots-status-job-count" style={styles.badge}>{activeJobs.length}件</Text>
        {waitingCount > 0 ? <Text style={[styles.badge, styles.badgeWaiting]}>質問 {waitingCount}件</Text> : null}
        {unreported.length > 0 ? <Text style={[styles.badge, styles.badgeReport]}>未報告 {unreported.length}件</Text> : null}
        <View style={styles.flexFill} />
        {loading ? <ActivityIndicator size="small" color={C.sub} accessibilityLabel="状態を読み込み中" /> : null}
      </View>
      {error ? (
        <View style={styles.stripError}>
          <Text style={styles.errorText} numberOfLines={2}>{error}</Text>
          <Button compact onPress={onRetry} disabled={!online}>再取得</Button>
        </View>
      ) : null}
      {!snapshot ? (
        <Text style={styles.stripEmpty}>{!online ? "オフラインのため仕事の状態を取得できません。" : error ? "仕事の状態を取得できませんでした。" : "状態を読み込み中…"}</Text>
      ) : <>
        {!online ? <Text style={styles.stripEmpty}>オフライン・前回取得した状態</Text> : null}
        <View testID="aoidots-active-jobs">
          {activeJobs.length === 0 ? <Text style={styles.stripEmpty}>進行中・待機中の仕事はありません。</Text> : activeJobs.map((job) => <JobRow key={job.id} job={job} />)}
        </View>
        {terminalJobs.length > 0 ? (
          <View testID="aoidots-terminal-jobs">
            <Text style={styles.jobSectionTitle}>終了済みの仕事（直近）</Text>
            {terminalJobs.map((job) => <JobRow key={job.id} job={job} />)}
          </View>
        ) : null}
        {unknownJobs.length > 0 ? (
          <View>
            <Text style={styles.jobSectionTitle}>状態未確認の仕事</Text>
            {unknownJobs.map((job) => <JobRow key={job.id} job={job} />)}
          </View>
        ) : null}
      </>}
    </ScrollView>
  );
}

function UserMessageRow({
  message,
  onRetry,
  onRestoreDraft,
}: {
  message: AoiDotsLocalMessage;
  onRetry: (clientMessageId: string) => void;
  onRestoreDraft: (clientMessageId: string) => void;
}) {
  const time = formatMessageTime(message.created_at);
  const state = message.deliveryState ?? "accepted";
  return (
    <View
      testID="aoidots-user-message"
      accessibilityLabel={`あなた: ${message.content}`}
      style={styles.userRow}
    >
      <Text style={styles.metaText}>あなた{time ? `　${time}` : ""}</Text>
      <View style={styles.userBubble}>
        <Text style={styles.userText} selectable>{message.content}</Text>
      </View>
      {state === "pending" ? <Text testID="aoidots-delivery-pending" style={styles.metaText}>送信中…</Text> : null}
      {state === "queued" ? (
        <Text testID="aoidots-delivery-queued" style={styles.queuedText}>
          未送信（接続が戻ると送信します）
        </Text>
      ) : null}
      {state === "draft" && message.client_message_id ? (
        <View style={styles.failedRow}>
          <Text testID="aoidots-delivery-draft" style={styles.metaText}>前の会話の下書き</Text>
          <Button compact onPress={() => onRestoreDraft(message.client_message_id as string)}>入力欄に戻す</Button>
        </View>
      ) : null}
      {state === "failed" ? (
        <View style={styles.failedRow}>
          <Text testID="aoidots-delivery-failed" style={styles.errorText}>
            {message.deliveryError || "送信できませんでした"}
          </Text>
          {message.client_message_id ? (
            <Button
              compact
              mode="outlined"
              testID="aoidots-retry"
              onPress={() => onRetry(message.client_message_id as string)}
            >
              再試行
            </Button>
          ) : null}
        </View>
      ) : null}
    </View>
  );
}

function AssistantMessageRow({
  message,
  jobTitle,
  onLinkPress,
  onShowRequest,
  originText,
}: {
  message: AoiDotsLocalMessage;
  jobTitle: string | null;
  onLinkPress: (href: string) => boolean;
  onShowRequest?: () => void;
  originText?: string;
}) {
  const report = isReportMessage(message);
  const label = message.action_id && message.reply_to_client_message_id ? "実行結果" : "自発報告";
  const time = formatMessageTime(message.created_at);
  return (
    <View
      testID={report ? "aoidots-report-message" : "aoidots-assistant-message"}
      accessibilityLabel={`${report ? `AoiDots の${label}` : "AoiDots"}: ${message.content}`}
      style={styles.assistantRow}
    >
      <View style={[styles.avatar, report ? styles.avatarReport : null]}>
        <Icon source={report ? "bell-ring-outline" : "robot-outline"} size={18} color={report ? C.mauve : C.blue} />
      </View>
      <View style={styles.assistantBody}>
        <View style={styles.assistantMeta}>
          <Text style={styles.assistantName}>AoiDots</Text>
          {report ? (
            <Text testID="aoidots-report-badge" style={[styles.badge, styles.badgeReport]}>{label}</Text>
          ) : null}
          {onShowRequest && originText ? (
            <Button compact onPress={onShowRequest}>
              {`元の依頼を表示「${originText.trim().replace(/\s+/g, " ").slice(0, 22)}${originText.trim().length > 22 ? "…" : ""}」`}
            </Button>
          ) : null}
          {jobTitle ? <Text style={styles.metaText} numberOfLines={1}>{jobTitle}</Text> : null}
          {time ? <Text style={styles.metaText}>{time}</Text> : null}
        </View>
        <View style={report ? styles.reportBubble : null}>
          <ChatMarkdown content={message.content} onLinkPress={onLinkPress} />
        </View>
      </View>
    </View>
  );
}

function ExternalReviewDialog({
  review,
  onDecision,
}: {
  review: AoiDotsExternalReview;
  onDecision: (requestId: string, approved: boolean, finalPayload: string) => void;
}) {
  const [payload, setPayload] = useState(review.candidatePayload);
  const [showOriginal, setShowOriginal] = useState(false);
  return (
    <Dialog visible onDismiss={() => onDecision(review.requestId, false, "")}>
      <Dialog.Title>外部サービスへの送信確認</Dialog.Title>
      <Dialog.ScrollArea style={styles.reviewScroll}>
        <ScrollView keyboardShouldPersistTaps="handled">
          <Text>{review.description}</Text>
          <Text selectable>送信先 {review.destination}</Text>
          <Text selectable>{review.action} / {review.transport}</Text>
          <Text>{review.maskingStatus === "MASKING_APPLIED" ? "マスキング済み" : "マスキング不要"}</Text>
          {review.warning ? <Text accessibilityRole="alert">{review.warning}</Text> : null}
          <Button onPress={() => setShowOriginal((shown) => !shown)}>{showOriginal ? "元の内容を閉じる" : "元の内容を表示"}</Button>
          {showOriginal ? <Text selectable>{review.originalPayload}</Text> : null}
          <ChatTextInput
            label="送信する内容"
            accessibilityLabel="送信する内容"
            mode="outlined"
            multiline
            value={payload}
            onChangeText={setPayload}
          />
        </ScrollView>
      </Dialog.ScrollArea>
      <Dialog.Actions>
        <Button onPress={() => onDecision(review.requestId, false, "")}>拒否</Button>
        <Button disabled={!payload.trim()} onPress={() => onDecision(review.requestId, true, payload)}>送信を許可</Button>
      </Dialog.Actions>
    </Dialog>
  );
}

function StreamingRow({ entry }: { entry: AoiDotsStreamingMessage }) {
  return (
    <View testID="aoidots-streaming-message" style={styles.assistantRow}>
      <View style={styles.avatar}>
        <Icon source="robot-outline" size={18} color={C.blue} />
      </View>
      <View style={styles.assistantBody}>
        <Text style={styles.assistantName}>AoiDots</Text>
        <ChatMarkdown content={entry.content} />
        <Text style={styles.metaText}>生成中…</Text>
      </View>
    </View>
  );
}

type ListItem =
  | { key: string; type: "message"; message: AoiDotsLocalMessage }
  | { key: string; type: "stream"; entry: AoiDotsStreamingMessage }
  | { key: string; type: "waiting" };

const DOC_CITATION = /^\/docs\/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i;
const CHAT_CITATION = /^\/chat\?s=([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i;
const JOB_DETAIL = /^\/operations\?tab=work&job_id=([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i;

function isAtLatest({ contentOffset, contentSize, layoutMeasurement }: NativeScrollEvent) {
  // ネイティブの座標丸めで末尾に小さな差が残ることがある。
  return contentSize.height - layoutMeasurement.height - contentOffset.y <= 2;
}

export function AoiDotsScreen() {
  const [activeTab, setActiveTab] = useState<"conversation" | "jobs" | "timeline" | "settings">("conversation");
  const [settingsOpened, setSettingsOpened] = useState(false);
  const [timelineOpened, setTimelineOpened] = useState(false);
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const resident = useAoiDotsResident();
  const activeJobCount = resident.status?.jobs.filter((job) => isActiveAoiDotsJob(job.status)).length ?? 0;
  const externalReview = resident.externalReviews[0];
  const permission = resident.permissions[0];
  const [draft, setDraft] = useState("");
  const listRef = useRef<FlatList<ListItem> | null>(null);
  const followingLatest = useRef(true);
  const dragging = useRef(false);
  const lastOffset = useRef<number | null>(null);

  useLayoutEffect(() => {
    followingLatest.current = true;
    dragging.current = false;
    lastOffset.current = null;
  }, [resident.sessionId]);

  const scrollToLatestIfFollowing = useCallback(() => {
    if (followingLatest.current) listRef.current?.scrollToEnd({ animated: false });
  }, []);

  const handleScrollBeginDrag = useCallback(({ nativeEvent }: NativeSyntheticEvent<NativeScrollEvent>) => {
    // 履歴を測り直す通知が最初の onScroll より先に届いても、ドラッグ位置を保つ。
    followingLatest.current = false;
    dragging.current = true;
    lastOffset.current = nativeEvent.contentOffset.y;
  }, []);

  const handleScroll = useCallback(({ nativeEvent }: NativeSyntheticEvent<NativeScrollEvent>) => {
    const offset = nativeEvent.contentOffset.y;
    const previous = lastOffset.current;
    lastOffset.current = offset;
    if (dragging.current || previous === null || previous === offset) return;

    if (offset < previous && !isAtLatest(nativeEvent)) followingLatest.current = false;
    if (offset > previous && isAtLatest(nativeEvent)) followingLatest.current = true;
  }, []);

  const handleScrollEndDrag = useCallback(({ nativeEvent }: NativeSyntheticEvent<NativeScrollEvent>) => {
    dragging.current = false;
    const { contentOffset, targetContentOffset, velocity } = nativeEvent;
    lastOffset.current = contentOffset.y;
    // Android の速度は指の向きなので、正の値は過去の履歴への移動を表す。
    const movingToHistory = targetContentOffset
      ? targetContentOffset.y < contentOffset.y
      : Platform.OS === "android" && (velocity?.y ?? 0) > 0;
    if (!movingToHistory && isAtLatest(nativeEvent)) followingLatest.current = true;
  }, []);

  const showRequest = useCallback((index: number) => {
    followingLatest.current = false;
    listRef.current?.scrollToIndex({ index, viewPosition: 0.25 });
  }, []);

  const items = useMemo<ListItem[]>(() => {
    const list: ListItem[] = resident.messages.map((message) => ({
      key: message.localKey,
      type: "message",
      message,
    }));
    for (const entry of resident.streaming) {
      list.push({ key: `stream:${entry.id}`, type: "stream", entry });
    }
    if (resident.awaitingReply && resident.streaming.length === 0) {
      list.push({ key: "waiting", type: "waiting" });
    }
    return list;
  }, [resident.awaitingReply, resident.messages, resident.streaming]);

  const handleSend = useCallback(() => {
    if (resident.send(draft)) {
      followingLatest.current = true;
      setDraft("");
    }
  }, [draft, resident]);

  const restoreDraft = useCallback((clientMessageId: string) => {
    const text = resident.takeDraft(clientMessageId);
    if (text) setDraft((previous) => previous.trim() ? `${previous}\n\n${text}` : text);
  }, [resident.takeDraft]);

  const connectionLabel = !resident.online
    ? "オフライン"
    : resident.wsConnected
      ? "接続中"
      : resident.sessionId
        ? "再接続中"
        : "接続を準備中";

  const openCitation = useCallback((href: string) => {
    const doc = DOC_CITATION.exec(href);
    if (doc) {
      router.push({ pathname: "/(tabs)/docs/[nodeId]", params: { nodeId: doc[1] } });
      return false;
    }
    const chat = CHAT_CITATION.exec(href);
    if (chat) {
      router.push({ pathname: "/(tabs)/chat/[sessionId]", params: { sessionId: chat[1] } });
      return false;
    }
    const job = JOB_DETAIL.exec(href);
    if (job) {
      router.push({ pathname: "/operations/resources/job/[jobId]", params: { jobId: job[1] } });
      return false;
    }
    return /^https?:\/\//i.test(href);
  }, [router]);

  const renderItem = useCallback(
    ({ item }: { item: ListItem }) => {
      if (item.type === "stream") return <StreamingRow entry={item.entry} />;
      if (item.type === "waiting") {
        return (
          <View testID="aoidots-waiting-indicator" style={styles.assistantRow}>
            <View style={styles.avatar}>
              <Icon source="robot-outline" size={18} color={C.blue} />
            </View>
            <View style={styles.waitingBubble}>
              <ActivityIndicator size="small" color={C.sub} />
              <Text style={styles.metaText}>応答を待っています…</Text>
            </View>
          </View>
        );
      }
      const message = item.message;
      if (message.role === "user") {
        return <UserMessageRow message={message} onRetry={resident.retry} onRestoreDraft={restoreDraft} />;
      }
      const jobTitle = message.job_id ? resident.jobTitleById.get(message.job_id) ?? null : null;
      const originIndex = message.reply_to_client_message_id
        ? resident.messages.findIndex((entry) => entry.role === "user" && entry.client_message_id === message.reply_to_client_message_id)
        : -1;
      return (
        <AssistantMessageRow
          message={message}
          jobTitle={jobTitle}
          onLinkPress={openCitation}
          originText={originIndex >= 0 ? resident.messages[originIndex]?.content : undefined}
          onShowRequest={originIndex >= 0 ? () => showRequest(originIndex) : undefined}
        />
      );
    },
    [openCitation, resident.jobTitleById, resident.messages, resident.retry, restoreDraft, showRequest],
  );

  const showInitialLoading = !resident.hydrated || (resident.threadLoading && items.length === 0);
  const showThreadError = Boolean(resident.threadError) && items.length === 0;

  return (
    <KeyboardAvoidingView
      testID="aoidots-screen"
      style={styles.screen}
      behavior={Platform.OS === "ios" ? "padding" : undefined}
    >
      <ScreenHeader
        title="AoiDots"
        subtitle={resident.busy ? connectionLabel + "・生成中…" : connectionLabel}
        onBack={() => goBackOrReplace(router, "/(tabs)/chat")}
        showAoiDots={false}
        compact
        right={
          <IconButton
            testID="aoidots-new-conversation"
            icon="square-edit-outline"
            size={22}
            iconColor={C.sub}
            disabled={resident.resetting || !resident.hydrated}
            onPress={() => void resident.reset()}
            accessibilityLabel="新しい会話"
            accessibilityHint="AoiDots との会話をやり直します"
          />
        }
      />
      <View style={styles.tabs} accessibilityRole="tablist">
        {([
          ["conversation", "会話"],
          ["jobs", activeJobCount ? "仕事 " + activeJobCount : "仕事"],
          ["timeline", "稼働履歴"],
          ["settings", "設定"],
        ] as const).map(([tab, label]) => (
          <Pressable key={tab} testID={"aoidots-" + tab + "-tab"} accessibilityRole="tab"
            accessibilityState={{ selected: activeTab === tab }}
            onPress={() => { if (tab === "settings") setSettingsOpened(true); if (tab === "timeline") setTimelineOpened(true); setActiveTab(tab); }}
            style={[styles.tab, activeTab === tab && styles.selectedTab]}>
            <Text numberOfLines={1} style={[styles.tabLabel, activeTab === tab && styles.selectedTabLabel]}>{label}</Text>
          </Pressable>
        ))}
      </View>
      <View style={[styles.tabBody, activeTab !== "conversation" && styles.hiddenTab]}>
      {activeTab === "conversation" && <AoiDotsControlPlane online={resident.online} />}
      {!resident.online || resident.queuedCount > 0 ? (
        <View testID={!resident.online ? "aoidots-offline-banner" : "aoidots-connection"} style={styles.connectionRow}>
          {!resident.online ? <Text style={styles.offlineText} numberOfLines={1}>オフライン・送信は接続後</Text> : null}
          {resident.queuedCount > 0 ? <Text testID="aoidots-queued-count" style={styles.queuedText}>未送信 {resident.queuedCount}件</Text> : null}
        </View>
      ) : null}
      {resident.resetError ? (
        <View accessibilityRole="alert" style={styles.errorBanner}>
          <Text style={styles.errorText}>{resident.resetError}</Text>
        </View>
      ) : null}
      {showInitialLoading ? (
        <View style={styles.centered}>
          <ActivityIndicator color={C.blue} accessibilityLabel="会話を読み込み中" />
          <Text style={styles.metaText}>会話を読み込み中…</Text>
        </View>
      ) : showThreadError ? (
        <View style={styles.centered} testID="aoidots-thread-error">
          <Text style={styles.errorTitle}>会話を開けませんでした</Text>
          <Text style={styles.errorText}>{resident.threadError}</Text>
          <Button mode="outlined" onPress={() => void resident.reloadThread()} disabled={!resident.online}>
            再読み込み
          </Button>
        </View>
      ) : (
        <FlatList
          ref={listRef}
          testID="aoidots-messages"
          style={styles.list}
          contentContainerStyle={styles.listContent}
          data={items}
          keyExtractor={(item) => item.key}
          renderItem={renderItem}
          keyboardShouldPersistTaps="handled"
          onContentSizeChange={scrollToLatestIfFollowing}
          onScrollBeginDrag={handleScrollBeginDrag}
          onScroll={handleScroll}
          onScrollEndDrag={handleScrollEndDrag}
          scrollEventThrottle={16}
          onScrollToIndexFailed={({ index, averageItemLength }) => listRef.current?.scrollToOffset({ offset: index * averageItemLength })}
          ListHeaderComponent={
            resident.threadError ? (
              <View accessibilityRole="alert" style={styles.errorBanner}>
                <Text style={styles.errorText}>{resident.threadError}</Text>
                <Button compact onPress={() => void resident.reloadThread()} disabled={!resident.online}>
                  再読み込み
                </Button>
              </View>
            ) : null
          }
          ListEmptyComponent={
            <View style={styles.emptyBox}>
              <Text style={styles.emptyText}>
                AoiDots に話しかけて会話を始めましょう。裏で進んでいる仕事の報告や質問も、この画面に届きます。
              </Text>
            </View>
          }
        />
      )}
      <View
        testID="aoidots-composer"
        style={[styles.composer, { paddingBottom: insets.bottom + 8, paddingLeft: insets.left + 8, paddingRight: insets.right + 8 }]}
      >
        <View style={styles.composerInput}>
          <ChatTextInput
            testID="aoidots-input"
            mode="outlined"
            dense
            multiline
            value={draft}
            onChangeText={setDraft}
            placeholder={resident.online ? "AoiDots に話しかける..." : "オフライン（接続後に送信します）"}
            accessibilityLabel="AoiDots へのメッセージ"
            style={styles.input}
          />
        </View>
        <IconButton
          testID="aoidots-send"
          icon={resident.online ? "send" : "send-clock"}
          mode="contained"
          containerColor={C.primary}
          iconColor="#ffffff"
          disabled={!draft.trim() || resident.resetting || !resident.hydrated}
          onPress={handleSend}
          accessibilityLabel={resident.online ? "送信" : "送信待ちに入れる"}
        />
      </View>
      <Portal>
        {externalReview && !resident.resetting ? (
          <ExternalReviewDialog key={externalReview.requestId} review={externalReview} onDecision={resident.respondExternalReview} />
        ) : permission && !resident.resetting ? (
          <Dialog visible onDismiss={() => resident.respondPermission(permission.requestId, false)}>
            <Dialog.Title>ツール実行の確認</Dialog.Title>
            <Dialog.ScrollArea style={styles.reviewScroll}>
              <ScrollView>
                <Text>{permission.description}</Text>
                <Text>{permission.toolName}</Text>
                <Text selectable>{JSON.stringify(permission.toolArgs, null, 2)}</Text>
              </ScrollView>
            </Dialog.ScrollArea>
            <Dialog.Actions>
              <Button onPress={() => resident.respondPermission(permission.requestId, false)}>拒否</Button>
              {permission.allowForSession ? (
                <Button onPress={() => resident.respondPermission(permission.requestId, true, "session")}>このセッション中は許可</Button>
              ) : null}
              <Button onPress={() => resident.respondPermission(permission.requestId, true)}>許可</Button>
            </Dialog.Actions>
          </Dialog>
        ) : null}
      </Portal>
      </View>
      {activeTab === "jobs" ? <JobStatusPanel snapshot={resident.status} loading={resident.statusLoading}
        error={resident.statusError} online={resident.online} onRetry={() => void resident.reloadStatus()} /> : null}
      {timelineOpened ? <View style={[styles.tabBody, activeTab !== "timeline" && styles.hiddenTab]}><AoiDotsTimeline active={activeTab === "timeline"} /></View> : null}
      {settingsOpened ? <View style={[styles.tabBody, activeTab !== "settings" && styles.hiddenTab]}>
        <AoiDotsContextSettings online={resident.online} header={activeTab === "settings" ? <AoiDotsControlPlane online={resident.online} variant="harnesses" /> : undefined} />
      </View> : null}
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: C.crust },
  tabs: { flexDirection: "row", borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.s1, backgroundColor: C.base },
  tab: { flex: 1, minWidth: 0, minHeight: 40, paddingHorizontal: 4, alignItems: "center", justifyContent: "center", borderBottomWidth: 2, borderBottomColor: "transparent" },
  selectedTab: { borderBottomColor: C.blue },
  tabLabel: { color: C.sub, fontSize: 13 },
  selectedTabLabel: { color: C.blue, fontWeight: "600" },
  tabBody: { flex: 1, minHeight: 0 },
  hiddenTab: { display: "none" },
  reviewScroll: { maxHeight: 360 },
  flexFill: { flex: 1 },
  connectionRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    paddingHorizontal: 14,
    paddingVertical: 4,
    backgroundColor: C.base,
  },
  offlineText: { color: C.yellow, fontSize: 11, flex: 1 },
  errorBanner: {
    marginHorizontal: 12,
    marginVertical: 6,
    padding: 8,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: C.red,
    backgroundColor: "rgba(243, 139, 168, 0.08)",
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    flexWrap: "wrap",
  },
  errorTitle: { color: C.text, fontWeight: "bold" },
  errorText: { color: C.red, fontSize: 12, flexShrink: 1 },
  jobPanel: { padding: 12, gap: 10 },
  jobSectionTitle: { color: C.sub, fontSize: 13, fontWeight: "600", marginVertical: 8 },
  stripHeader: { flexDirection: "row", alignItems: "center", gap: 6, minHeight: 40 },
  stripTitle: { color: C.text, fontSize: 13, fontWeight: "600", flexShrink: 1 },
  stripEmpty: { color: C.ov, fontSize: 12 },
  stripError: { flexDirection: "row", alignItems: "center", gap: 8 },
  badge: {
    color: C.sub,
    fontSize: 10,
    borderWidth: 1,
    borderColor: C.s1,
    borderRadius: 999,
    paddingHorizontal: 6,
    paddingVertical: 1,
    overflow: "hidden",
  },
  badgeWaiting: { color: C.yellow, borderColor: C.yellow },
  badgeReport: { color: C.mauve, borderColor: C.mauve },
  jobRow: {
    borderWidth: 1,
    borderColor: C.s1,
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 6,
    marginBottom: 6,
    backgroundColor: C.crust,
  },
  jobTitleRow: { flexDirection: "row", alignItems: "center", gap: 8 },
  jobTitle: { color: C.text, fontSize: 13, fontWeight: "600", flex: 1 },
  jobStatus: {
    fontSize: 10,
    borderWidth: 1,
    borderRadius: 999,
    paddingHorizontal: 6,
    paddingVertical: 1,
    overflow: "hidden",
  },
  jobMeta: { color: C.sub, fontSize: 11, marginTop: 2 },
  jobProgress: { color: C.ov, fontSize: 11, marginTop: 2 },
  jobQuestion: {
    color: C.yellow,
    fontSize: 11,
    marginTop: 4,
    padding: 6,
    borderRadius: 6,
    borderWidth: 1,
    borderColor: C.yellow,
    overflow: "hidden",
  },
  centered: { flex: 1, alignItems: "center", justifyContent: "center", gap: 8, padding: 24 },
  list: { flex: 1, minHeight: 0 },
  listContent: { padding: 12, gap: 14, flexGrow: 1 },
  emptyBox: {
    marginTop: 32,
    padding: 16,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: C.s1,
    backgroundColor: C.base,
  },
  emptyText: { color: C.sub, fontSize: 13, lineHeight: 20, textAlign: "center" },
  metaText: { color: C.ov, fontSize: 11, flexShrink: 1 },
  queuedText: { color: C.yellow, fontSize: 11 },
  userRow: { alignItems: "flex-end", gap: 4 },
  userBubble: {
    maxWidth: "85%",
    borderRadius: 10,
    borderBottomRightRadius: 3,
    borderWidth: 1,
    borderColor: C.s1,
    backgroundColor: C.surface,
    paddingHorizontal: 12,
    paddingVertical: 8,
  },
  userText: { color: C.text, fontSize: 14, lineHeight: 21 },
  failedRow: { flexDirection: "row", alignItems: "center", gap: 8, maxWidth: "85%" },
  assistantRow: { flexDirection: "row", alignItems: "flex-start", gap: 10 },
  avatar: {
    width: 32,
    height: 32,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: C.blue,
    alignItems: "center",
    justifyContent: "center",
    marginTop: 2,
  },
  avatarReport: { borderColor: C.mauve, backgroundColor: "rgba(203, 166, 247, 0.12)" },
  assistantBody: { flex: 1, minWidth: 0, gap: 2 },
  assistantMeta: { flexDirection: "row", alignItems: "center", gap: 6, flexWrap: "wrap" },
  assistantName: { color: C.blue, fontSize: 13, fontWeight: "bold" },
  reportBubble: {
    borderWidth: 1,
    borderColor: C.mauve,
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 4,
    backgroundColor: "rgba(203, 166, 247, 0.06)",
  },
  waitingBubble: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    borderWidth: 1,
    borderColor: C.s1,
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 6,
    backgroundColor: C.base,
  },
  composer: {
    flexDirection: "row",
    alignItems: "flex-end",
    gap: 4,
    paddingTop: 8,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopColor: C.s1,
    backgroundColor: C.base,
  },
  composerInput: { flex: 1, minWidth: 0 },
  input: { maxHeight: 140, backgroundColor: C.crust },
});
