import React, { useEffect, useState } from "react";
import {
  ActivityIndicator,
  Modal,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import {
  jobsApi,
  type ConversationEntry,
  type ConversationEntryDetail,
  type ConversationParticipant,
  type ConversationSignal,
  type ConversationTranscriptItem,
  type JobAttemptTranscript,
} from "../../../lib/jobs-api";
import { HighlightText, ParticipantAvatar, RouteChain, RouteChips } from "./conversation-bubbles";
import {
  CONV_COLORS,
  ENTRY_KIND_LABELS,
  formatDuration,
  formatJstTime,
  formatTimeSpan,
} from "./types";

function renderTranscriptSummaryRow(item: ConversationTranscriptItem) {
  // Mobile 契約（engineering/mobile_product_contract.md）:
  // 発言・ツール名・成否・所要時間だけを表示し、コマンド本文・ツールの引数と結果・思考は出さない。
  if (item.kind === "thinking") return null;

  const statusText = item.ok === true ? "成功" : item.ok === false ? "失敗" : "";
  const durText = item.duration_ms != null ? formatDuration(item.duration_ms) : "";
  const isDanger = Boolean(item.danger);

  if (item.kind === "command") {
    const meta = [item.tool || "コマンド", statusText, durText].filter(Boolean).join(" · ");
    return (
      <View
        key={item.seq}
        testID="conversation-transcript-item"
        style={[styles.txRow, isDanger ? styles.txRowDanger : undefined]}
      >
        <View style={styles.txLineRow}>
          <Text style={styles.txText}>›_ {meta}</Text>
          {item.danger ? (
            <View style={styles.dangerBadge}>
              <Text style={styles.dangerBadgeText}>{item.danger}</Text>
            </View>
          ) : null}
        </View>
        <Text style={styles.txSub}>コマンドの中身と結果は Web で見られます</Text>
      </View>
    );
  }

  if (item.kind === "tool") {
    const meta = [item.tool || "ツール", statusText, durText].filter(Boolean).join(" · ");
    return (
      <View
        key={item.seq}
        testID="conversation-transcript-item"
        style={[styles.txRow, isDanger ? styles.txRowDanger : undefined]}
      >
        <View style={styles.txLineRow}>
          <Text style={styles.txText}>🔧 {meta}</Text>
          {item.danger ? (
            <View style={styles.dangerBadge}>
              <Text style={styles.dangerBadgeText}>{item.danger}</Text>
            </View>
          ) : null}
        </View>
      </View>
    );
  }

  // message / status / omitted
  return (
    <View
      key={item.seq}
      testID="conversation-transcript-item"
      style={[styles.txRow, isDanger ? styles.txRowDanger : undefined]}
    >
      <Text style={styles.txText}>
        {item.kind === "message" ? "💬 " : ""}
        {item.text ?? ""}
      </Text>
      {item.at ? <Text style={styles.txSub}>{formatJstTime(item.at, true)}</Text> : null}
    </View>
  );
}

export function ConversationDetailSheet({
  rootJobId,
  entry,
  participants,
  signals,
  online,
  onClose,
}: {
  rootJobId: string;
  entry: ConversationEntry | null;
  participants: Map<string, ConversationParticipant>;
  signals: ConversationSignal[];
  online: boolean;
  onClose: () => void;
}) {
  const insets = useSafeAreaInsets();
  const [detail, setDetail] = useState<ConversationEntryDetail | null>(null);
  const [detailError, setDetailError] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);

  const [transcript, setTranscript] = useState<JobAttemptTranscript | null>(null);
  const [transcriptError, setTranscriptError] = useState(false);
  const [transcriptLoading, setTranscriptLoading] = useState(false);

  const entryId = entry?.id ?? null;
  const attemptJobId = entry?.progress?.job_id ?? entry?.job_id ?? rootJobId;
  const attemptId = entry?.progress?.attempt_id ?? entry?.attempt?.id ?? null;

  useEffect(() => {
    setDetail(null);
    setDetailError(false);
    setTranscript(null);
    setTranscriptError(false);
    if (!entryId || !online) {
      setDetailLoading(false);
      setTranscriptLoading(false);
      return;
    }

    let cancelled = false;
    setDetailLoading(true);
    void jobsApi
      .conversationEntry(rootJobId, entryId)
      .then((res) => {
        if (!cancelled) {
          setDetail(res);
          setDetailError(false);
        }
      })
      .catch(() => {
        if (!cancelled) setDetailError(true);
      })
      .finally(() => {
        if (!cancelled) setDetailLoading(false);
      });

    if (attemptId) {
      setTranscriptLoading(true);
      void jobsApi
        .attemptTranscript(attemptJobId, attemptId, { limit: 200 })
        .then((res) => {
          if (!cancelled) {
            setTranscript(res);
            setTranscriptError(false);
          }
        })
        .catch(() => {
          if (!cancelled) setTranscriptError(true);
        })
        .finally(() => {
          if (!cancelled) setTranscriptLoading(false);
        });
    } else {
      setTranscriptLoading(false);
    }

    return () => {
      cancelled = true;
    };
  }, [attemptId, attemptJobId, entryId, online, rootJobId]);

  if (!entry) return null;

  const displayEntry = detail?.entry ?? entry;
  const fromP = participants.get(displayEntry.from);
  const kindLabel = ENTRY_KIND_LABELS[displayEntry.kind] ?? displayEntry.kind;
  const titleText = [
    displayEntry.headline || kindLabel,
    displayEntry.step?.title,
  ]
    .filter(Boolean)
    .join(" · ");
  const compareRows = detail?.compare ?? [];
  const relatedSignals = signals.filter((s) => (displayEntry.signal_ids ?? []).includes(s.id));
  const summaryItems = (transcript?.items ?? []).filter((item) => item.kind !== "thinking");

  return (
    <Modal
      visible={Boolean(entry)}
      transparent
      animationType="slide"
      onRequestClose={onClose}
    >
      <View style={styles.modalRoot}>
        <Pressable
          testID="conversation-sheet-backdrop"
          accessibilityRole="button"
          accessibilityLabel="詳細シートを閉じる"
          style={styles.scrim}
          onPress={onClose}
        />
        <View
          testID="conversation-detail-sheet"
          style={[styles.sheet, { paddingBottom: Math.max(insets.bottom, 12) }]}
        >
          <View style={styles.grab} />
          <View style={styles.sheetTopBar}>
            <View style={styles.speakerRow}>
              <ParticipantAvatar participant={fromP} size={22} />
              <Text style={styles.speakerName} numberOfLines={1}>
                {fromP?.name ?? "システム"}
              </Text>
              {fromP?.role_label ? (
                <Text style={styles.roleLabel} numberOfLines={1}>
                  {fromP.role_label}
                </Text>
              ) : null}
              <Text style={styles.timeText}>
                {formatTimeSpan(displayEntry.at, displayEntry.until)}
              </Text>
            </View>
            <Pressable
              testID="conversation-sheet-close"
              accessibilityRole="button"
              accessibilityLabel="閉じる"
              onPress={onClose}
              style={styles.closeBtn}
            >
              <Text style={styles.closeBtnText}>閉じる</Text>
            </Pressable>
          </View>

          <ScrollView
            style={styles.sheetScroll}
            contentContainerStyle={styles.sheetContent}
          >
            <Text style={styles.sheetTitle}>{titleText}</Text>

            <RouteChips route={displayEntry.route} />

            {(displayEntry.route_changes ?? []).length > 0 ? (
              <View style={styles.sectionGap}>
                <RouteChain hops={displayEntry.route_changes ?? []} />
              </View>
            ) : null}

            {detailLoading ? (
              <View style={styles.inlineNoteRow}>
                <ActivityIndicator size="small" color={CONV_COLORS.blue} />
                <Text style={styles.noteText}>詳細を読み込んでいます…</Text>
              </View>
            ) : null}

            {detailError ? (
              <Text style={styles.noteText}>詳細の続きを読み込めませんでした。取得済みの内容を表示しています。</Text>
            ) : null}

            {displayEntry.body ? (
              <View style={styles.fullBox}>
                <HighlightText
                  text={displayEntry.body}
                  mark={displayEntry.mark}
                  style={styles.fullText}
                />
              </View>
            ) : null}

            {displayEntry.question?.hidden_reason ? (
              <View style={[styles.fullBox, styles.dangerBox]}>
                <Text style={styles.dangerText}>{displayEntry.question.hidden_reason}</Text>
              </View>
            ) : null}

            {(displayEntry.plan_steps ?? []).length > 0 ? (
              <View style={styles.section}>
                <Text style={styles.sectionHeader}>計画の工程</Text>
                <View style={styles.fullBox}>
                  {(displayEntry.plan_steps ?? []).map((ps, idx) => (
                    <Text key={idx} style={styles.planStepText}>
                      {idx + 1}. {ps.title}
                      {ps.assignee ? `（${ps.assignee}）` : ""}
                    </Text>
                  ))}
                </View>
              </View>
            ) : null}

            {(displayEntry.items ?? []).length > 0 ? (
              <View style={styles.section}>
                <Text style={styles.sectionHeader}>指摘</Text>
                <View style={styles.stackGap}>
                  {(displayEntry.items ?? []).map((item, idx) => {
                    const major = item.severity === "major" || item.severity === "blocker";
                    return (
                      <View
                        key={idx}
                        style={[
                          styles.cmpCard,
                          major ? styles.cmpSys : undefined,
                        ]}
                      >
                        <Text style={styles.cmpLabel}>
                          {item.kind_label}
                          {item.location ? ` · ${item.location}` : ""}
                        </Text>
                        <Text style={styles.cmpText}>{item.description}</Text>
                        {item.basis ? (
                          <Text style={styles.basisText}>根拠: {item.basis}</Text>
                        ) : null}
                      </View>
                    );
                  })}
                </View>
              </View>
            ) : null}

            {compareRows.length > 0 ? (
              <View style={styles.section} testID="conversation-sheet-compare">
                <Text style={styles.sectionHeader}>依頼と指示を並べる</Text>
                <View style={styles.stackGap}>
                  {compareRows.map((row, idx) => (
                    <View
                      key={idx}
                      style={[
                        styles.cmpCard,
                        row.kind === "request"
                          ? styles.cmpReq
                          : row.kind === "system"
                            ? styles.cmpSys
                            : undefined,
                      ]}
                    >
                      <Text style={styles.cmpLabel}>{row.label}</Text>
                      <Text style={styles.cmpText}>{row.text}</Text>
                    </View>
                  ))}
                </View>
              </View>
            ) : null}

            {attemptId ? (
              <View style={styles.section} testID="conversation-sheet-transcript">
                <Text style={styles.sectionHeader}>
                  途中経過（要約{summaryItems.length > 0 ? ` · ${summaryItems.length} 件` : ""}）
                </Text>
                {transcriptLoading ? (
                  <View style={styles.inlineNoteRow}>
                    <ActivityIndicator size="small" color={CONV_COLORS.blue} />
                    <Text style={styles.noteText}>途中経過を読み込んでいます…</Text>
                  </View>
                ) : transcriptError ? (
                  <Text style={styles.noteText}>途中経過を読み込めませんでした。</Text>
                ) : !online ? (
                  <Text style={styles.noteText}>接続すると途中経過を表示します。</Text>
                ) : summaryItems.length > 0 ? (
                  <View style={styles.stackGap}>
                    {transcript?.source === "tail_only" && (transcript.omitted_before ?? 0) > 0 ? (
                      <Text style={styles.omittedNote}>
                        先頭 {(transcript.omitted_before ?? 0).toLocaleString()} 字が省略されています
                      </Text>
                    ) : null}
                    {summaryItems.map((item) => renderTranscriptSummaryRow(item))}
                  </View>
                ) : (
                  <Text style={styles.noteText}>途中経過の記録はありません。</Text>
                )}
                <Text style={styles.webOnlyNote}>
                  Mobile では担当の発言と、ツールの名前・成否・所要時間だけを表示します（Mobile 契約）。コマンドの中身や渡した全文は Web で見られます。
                </Text>
              </View>
            ) : null}

            {relatedSignals.length > 0 ? (
              <View style={styles.section}>
                <Text style={styles.sectionHeader}>気づき</Text>
                <View style={styles.stackGap}>
                  {relatedSignals.map((sig) => (
                    <View key={sig.id} style={styles.signalCard}>
                      <Text style={styles.signalTitle}>{sig.title}</Text>
                      <Text style={styles.signalBody}>{sig.summary}</Text>
                    </View>
                  ))}
                </View>
              </View>
            ) : null}
          </ScrollView>
        </View>
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  modalRoot: {
    flex: 1,
    justifyContent: "flex-end",
  },
  scrim: {
    ...StyleSheet.absoluteFillObject,
    backgroundColor: "rgba(0,0,0,0.5)",
  },
  sheet: {
    height: "76%",
    backgroundColor: CONV_COLORS.base,
    borderTopLeftRadius: 18,
    borderTopRightRadius: 18,
    borderTopWidth: 1,
    borderColor: CONV_COLORS.s2,
    overflow: "hidden",
  },
  grab: {
    width: 40,
    height: 4,
    borderRadius: 2,
    backgroundColor: CONV_COLORS.s2,
    alignSelf: "center",
    marginTop: 8,
    marginBottom: 4,
  },
  sheetTopBar: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    paddingHorizontal: 14,
    paddingVertical: 4,
  },
  speakerRow: {
    flex: 1,
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    minWidth: 0,
  },
  speakerName: {
    color: CONV_COLORS.text,
    fontSize: 13,
    fontWeight: "700",
    flexShrink: 1,
    minWidth: 0,
  },
  roleLabel: {
    color: CONV_COLORS.sub,
    fontSize: 11.5,
    flexShrink: 1,
  },
  timeText: {
    color: CONV_COLORS.ov,
    fontSize: 11.5,
    fontVariant: ["tabular-nums"],
    marginLeft: "auto",
  },
  closeBtn: {
    paddingHorizontal: 8,
    paddingVertical: 4,
    borderRadius: 6,
    borderWidth: 1,
    borderColor: CONV_COLORS.s2,
  },
  closeBtnText: {
    color: CONV_COLORS.sub,
    fontSize: 12,
  },
  sheetScroll: {
    flex: 1,
  },
  sheetContent: {
    paddingHorizontal: 14,
    paddingTop: 4,
    paddingBottom: 20,
  },
  sheetTitle: {
    color: CONV_COLORS.text,
    fontSize: 15,
    fontWeight: "700",
    marginBottom: 4,
    flexShrink: 1,
  },
  sectionGap: {
    marginTop: 8,
  },
  section: {
    marginTop: 12,
  },
  sectionHeader: {
    color: CONV_COLORS.ov,
    fontSize: 11.5,
    marginBottom: 4,
  },
  fullBox: {
    marginTop: 8,
    backgroundColor: CONV_COLORS.crust,
    borderWidth: 1,
    borderColor: CONV_COLORS.s1,
    borderRadius: 10,
    paddingHorizontal: 10,
    paddingVertical: 8,
  },
  fullText: {
    color: CONV_COLORS.text,
    fontSize: 13.5,
    lineHeight: 20,
    flexShrink: 1,
  },
  dangerBox: {
    borderColor: "rgba(243,139,168,0.6)",
  },
  dangerText: {
    color: CONV_COLORS.red,
    fontSize: 13,
    lineHeight: 19,
  },
  planStepText: {
    color: CONV_COLORS.text,
    fontSize: 13,
    lineHeight: 20,
  },
  stackGap: {
    gap: 6,
  },
  cmpCard: {
    backgroundColor: CONV_COLORS.crust,
    borderWidth: 1,
    borderColor: CONV_COLORS.s1,
    borderRadius: 8,
    paddingHorizontal: 8,
    paddingVertical: 6,
  },
  cmpReq: {
    borderLeftWidth: 3,
    borderLeftColor: CONV_COLORS.teal,
  },
  cmpSys: {
    borderLeftWidth: 3,
    borderLeftColor: CONV_COLORS.yellow,
  },
  cmpLabel: {
    color: CONV_COLORS.ov,
    fontSize: 11,
    fontWeight: "700",
    marginBottom: 2,
  },
  cmpText: {
    color: CONV_COLORS.text,
    fontSize: 12.5,
    lineHeight: 18,
    flexShrink: 1,
  },
  basisText: {
    color: CONV_COLORS.sub,
    fontSize: 11.5,
    marginTop: 3,
    flexShrink: 1,
  },
  txRow: {
    backgroundColor: CONV_COLORS.crust,
    borderWidth: 1,
    borderColor: CONV_COLORS.s1,
    borderRadius: 8,
    paddingHorizontal: 8,
    paddingVertical: 6,
    gap: 2,
  },
  txRowDanger: {
    borderColor: "rgba(243,139,168,0.55)",
  },
  txLineRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    gap: 6,
  },
  txText: {
    color: CONV_COLORS.text,
    fontSize: 12.5,
    lineHeight: 18,
    flexShrink: 1,
  },
  txSub: {
    color: CONV_COLORS.ov,
    fontSize: 11.5,
    flexShrink: 1,
  },
  dangerBadge: {
    borderWidth: 1,
    borderColor: "rgba(243,139,168,0.65)",
    borderRadius: 999,
    paddingHorizontal: 7,
    paddingVertical: 1,
  },
  dangerBadgeText: {
    color: CONV_COLORS.red,
    fontSize: 11,
  },
  omittedNote: {
    color: CONV_COLORS.yellow,
    fontSize: 11.5,
  },
  webOnlyNote: {
    color: CONV_COLORS.ov,
    fontSize: 11.5,
    lineHeight: 17,
    marginTop: 8,
  },
  inlineNoteRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    marginTop: 8,
  },
  noteText: {
    color: CONV_COLORS.ov,
    fontSize: 12,
    marginTop: 4,
  },
  signalCard: {
    backgroundColor: "rgba(249,226,175,0.08)",
    borderWidth: 1,
    borderColor: "rgba(249,226,175,0.45)",
    borderRadius: 10,
    paddingHorizontal: 9,
    paddingVertical: 7,
    gap: 2,
  },
  signalTitle: {
    color: CONV_COLORS.yellow,
    fontSize: 12.5,
    fontWeight: "700",
  },
  signalBody: {
    color: CONV_COLORS.sub,
    fontSize: 12,
    lineHeight: 17,
  },
});
