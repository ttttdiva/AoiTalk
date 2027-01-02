import React from "react";
import { QuestionFollowup } from "../jobs-panel";
import { Platform, Pressable, StyleSheet, Text, View, type LayoutChangeEvent } from "react-native";

import type {
  ConversationEntry,
  ConversationParticipant,
  ConversationRoute,
  ConversationRouteHop,
} from "../../../lib/jobs-api";
import {
  CONV_COLORS,
  formatDuration,
  formatDurationShortMinutes,
  formatJstDateTime,
  formatJstTime,
  formatTimeSpan,
  formatWaitingDuration,
  matchesFilter,
  participantInitials,
  roleColor,
  type ConversationFilter,
  type TimelineNode,
} from "./types";

const MONO_FONT = Platform.select({ ios: "Menlo", android: "monospace", default: "monospace" });

export function ParticipantAvatar({
  participant,
  size = 22,
}: {
  participant: ConversationParticipant | undefined;
  size?: number;
}) {
  const bg = roleColor(participant?.role);
  return (
    <View
      style={[
        styles.avatar,
        {
          width: size,
          height: size,
          borderRadius: size / 2,
          backgroundColor: bg,
        },
      ]}
    >
      <Text style={[styles.avatarText, { fontSize: Math.max(9, Math.round(size * 0.45)) }]} numberOfLines={1}>
        {participantInitials(participant)}
      </Text>
    </View>
  );
}

/** 実行手段・モデル名・effort をそのまま表示（訳さない・長い名前でも折り返す） */
export function RouteChips({ route }: { route: ConversationRoute | null | undefined }) {
  if (!route || !route.executor_label) return null;
  return (
    <View style={styles.routeRow} testID="conversation-route-chips">
      <View style={styles.routeChip}>
        <Text style={styles.routeChipText}>{route.executor_label}</Text>
      </View>
      {route.model ? (
        <View style={styles.routeChip}>
          <Text style={styles.routeChipText}>{route.model}</Text>
        </View>
      ) : null}
      {route.effort ? (
        <View style={styles.routeChip}>
          <Text style={styles.routeChipText}>{route.effort}</Text>
        </View>
      ) : null}
    </View>
  );
}

export function RouteChain({ hops }: { hops: ConversationRouteHop[] }) {
  if (!hops.length) return null;
  return (
    <View style={styles.chainWrap} testID="conversation-route-chain">
      {hops.map((hop, idx) => {
        const label = [hop.executor_label, hop.model, hop.effort].filter(Boolean).join(" ");
        const dur = hop.duration_ms != null ? formatDuration(hop.duration_ms) : "";
        return (
          <View key={`${hop.executor}-${hop.model ?? ""}-${idx}`} style={styles.hopGroup}>
            {idx > 0 ? <Text style={styles.hopArrow}>→</Text> : null}
            <View style={[styles.hop, hop.ok ? styles.hopOk : styles.hopNg]}>
              <Text style={hop.ok ? styles.hopTextOk : styles.hopTextNg}>
                {label}
                {hop.ok ? " ✓" : ""}
                {!hop.ok && hop.reason_label ? (
                  <Text style={styles.hopFailReason}>{` ✕ ${hop.reason_label}`}</Text>
                ) : null}
                {dur ? <Text style={styles.hopDur}>{` · ${dur}`}</Text> : null}
              </Text>
            </View>
          </View>
        );
      })}
    </View>
  );
}

const FLAG_COLORS: Record<string, { border: string; text: string; bg: string }> = {
  warn: { border: "rgba(249,226,175,0.6)", text: CONV_COLORS.yellow, bg: "rgba(249,226,175,0.1)" },
  bad: { border: "rgba(243,139,168,0.65)", text: CONV_COLORS.red, bg: "rgba(243,139,168,0.12)" },
  info: { border: "rgba(137,180,250,0.55)", text: CONV_COLORS.blue, bg: "rgba(137,180,250,0.1)" },
  ok: { border: "rgba(166,227,161,0.55)", text: CONV_COLORS.green, bg: "rgba(166,227,161,0.1)" },
};

export function FlagPills({ entry }: { entry: ConversationEntry }) {
  const list = [...(entry.flag_labels ?? [])];
  if (
    (entry.flags ?? []).includes("unchanged_output") &&
    !list.some((f) => f.code === "unchanged_output")
  ) {
    list.push({ code: "unchanged_output", label: "前回と同じ本文", tone: "warn" });
  }
  if (!list.length) return null;
  return (
    <View style={styles.flagsWrap}>
      {list.map((flag, idx) => {
        const tone = FLAG_COLORS[flag.tone] ?? FLAG_COLORS.info;
        return (
          <View
            key={`${flag.code}-${idx}`}
            style={[styles.flagPill, { borderColor: tone.border, backgroundColor: tone.bg }]}
          >
            <Text style={[styles.flagText, { color: tone.text }]}>{flag.label}</Text>
          </View>
        );
      })}
    </View>
  );
}

export function HighlightText({
  text,
  mark,
  style,
  numberOfLines,
}: {
  text: string;
  mark?: string | null;
  style?: object;
  numberOfLines?: number;
}) {
  if (!mark || !mark.trim()) {
    return (
      <Text style={style} numberOfLines={numberOfLines}>
        {text}
      </Text>
    );
  }
  const needle = mark.trim();
  const idx = text.toLowerCase().indexOf(needle.toLowerCase());
  if (idx < 0) {
    return (
      <Text style={style} numberOfLines={numberOfLines}>
        {text}
      </Text>
    );
  }
  const end = idx + needle.length;
  return (
    <Text style={style} numberOfLines={numberOfLines}>
      {text.slice(0, idx)}
      <Text style={styles.mark}>{text.slice(idx, end)}</Text>
      {text.slice(end)}
    </Text>
  );
}

function verdictTextColor(verdict: string | null | undefined): string {
  if (verdict === "approved") return CONV_COLORS.green;
  if (verdict === "changes_requested") return CONV_COLORS.yellow;
  if (verdict === "accepted_at_limit") return CONV_COLORS.red;
  return CONV_COLORS.text;
}

export interface TimelineRenderProps {
  nodes: TimelineNode[];
  participants: Map<string, ConversationParticipant>;
  selectedId: string | null;
  flashId: string | null;
  filter: ConversationFilter;
  expandedChildren: Set<string>;
  onToggleChild: (id: string) => void;
  onSelect: (entry: ConversationEntry) => void;
  onMeasureTarget?: (targetId: string, y: number) => void;
}

function EntryView({
  entry,
  inLoop,
  props,
}: {
  entry: ConversationEntry;
  inLoop: boolean;
  props: TimelineRenderProps;
}) {
  const { participants, selectedId, flashId, filter, onSelect, onMeasureTarget } = props;

  if (!matchesFilter(entry, filter)) return null;

  const isSelected = selectedId === entry.id;
  const isFlashing = flashId === entry.id;
  const highlightStyle = isFlashing
    ? styles.flashBorder
    : isSelected
      ? styles.selectedBorder
      : undefined;

  const handleLayout = (event: LayoutChangeEvent) => {
    onMeasureTarget?.(entry.id, event.nativeEvent.layout.y);
  };

  // ループ内の繰り返し判定（ミニ行）
  if (inLoop && entry.kind === "verdict" && entry.similar_reason) {
    const p = participants.get(entry.from);
    return (
      <Pressable
        testID="conversation-mini-row"
        accessibilityRole="button"
        accessibilityLabel={`${entry.headline} ${entry.similar_reason}`}
        onLayout={handleLayout}
        onPress={() => onSelect(entry)}
        style={[styles.miniRow, highlightStyle]}
      >
        <ParticipantAvatar participant={p} size={20} />
        <Text style={[styles.miniHeadline, { color: verdictTextColor(entry.verdict) }]} numberOfLines={1}>
          {entry.headline}
        </Text>
        <Text style={styles.miniSub} numberOfLines={1}>
          {entry.similar_reason}
        </Text>
        <Text style={styles.timeText}>{formatJstTime(entry.at)}</Text>
      </Pressable>
    );
  }

  // ループ内の前回と同じ本文（ミニ行）
  if (inLoop && entry.kind === "output" && (entry.flags ?? []).includes("unchanged_output")) {
    const p = participants.get(entry.from);
    return (
      <Pressable
        testID="conversation-mini-row"
        accessibilityRole="button"
        accessibilityLabel={`${entry.step?.title ?? "やり直し"} 前回と同じ本文`}
        onLayout={handleLayout}
        onPress={() => onSelect(entry)}
        style={[styles.miniRow, highlightStyle]}
      >
        <ParticipantAvatar participant={p} size={20} />
        <Text style={styles.miniHeadline} numberOfLines={1}>
          {entry.step?.title ?? "やり直し"}
        </Text>
        <Text style={styles.miniSub} numberOfLines={1}>
          前回と同じ本文
        </Text>
        <Text style={styles.timeText}>{formatJstTime(entry.at)}</Text>
      </Pressable>
    );
  }

  // 担当の交代（route）
  if (entry.kind === "route") {
    return (
      <Pressable
        testID="conversation-entry-route"
        accessibilityRole="button"
        accessibilityLabel={`${entry.step?.title ?? "担当の交代"} の詳細を開く`}
        onLayout={handleLayout}
        onPress={() => onSelect(entry)}
        style={[styles.sysLine, highlightStyle]}
      >
        <Text style={styles.sysLineLabel}>
          ⚙ {entry.step?.title ? `${entry.step.title} の担当` : "担当の交代"}
          {entry.at ? ` · ${formatTimeSpan(entry.at, entry.until)}` : ""}
        </Text>
        <RouteChain hops={entry.route_changes ?? []} />
      </Pressable>
    );
  }

  // システムの細い行（system / review_limit / requeue / incomplete）
  if (
    entry.kind === "system" ||
    entry.kind === "review_limit" ||
    entry.kind === "requeue" ||
    entry.kind === "incomplete"
  ) {
    return (
      <Pressable
        testID={`conversation-entry-${entry.kind}`}
        accessibilityRole="button"
        onLayout={handleLayout}
        onPress={() => onSelect(entry)}
        style={[styles.sysLine, highlightStyle]}
      >
        <Text style={styles.sysLineText}>
          ⚙ {entry.headline}
          {entry.at ? ` · ${formatJstTime(entry.at)}` : ""}
        </Text>
        {entry.body ? (
          <Text style={styles.sysLineBody} numberOfLines={3}>
            {entry.body}
          </Text>
        ) : null}
      </Pressable>
    );
  }

  // 計画の差し戻し（黄色系ボックス）
  if (entry.kind === "plan_returned") {
    return (
      <Pressable
        testID="conversation-entry-plan_returned"
        accessibilityRole="button"
        onLayout={handleLayout}
        onPress={() => onSelect(entry)}
        style={[styles.sysBox, highlightStyle]}
      >
        <View style={styles.cardHeader}>
          <ParticipantAvatar participant={participants.get("system")} size={22} />
          <Text style={styles.speakerName} numberOfLines={1}>
            システム
          </Text>
          <Text style={styles.timeText}>{formatTimeSpan(entry.at, entry.until)}</Text>
        </View>
        <Text style={[styles.headline, { color: CONV_COLORS.yellow }]}>{entry.headline}</Text>
        {(entry.route_changes ?? []).length > 0 ? (
          <View style={styles.blockTop}>
            <RouteChain hops={entry.route_changes ?? []} />
          </View>
        ) : null}
        {entry.body ? (
          <HighlightText text={entry.body} mark={entry.mark} style={styles.bodyText} numberOfLines={4} />
        ) : null}
        <FlagPills entry={entry} />
      </Pressable>
    );
  }

  // 終了バナー
  if (entry.kind === "end") {
    const endTone =
      entry.status === "failed"
        ? styles.endFailed
        : entry.status === "succeeded"
          ? styles.endSucceeded
          : styles.endNeutral;
    const titleColor =
      entry.status === "failed"
        ? CONV_COLORS.red
        : entry.status === "succeeded"
          ? CONV_COLORS.green
          : CONV_COLORS.sub;
    return (
      <Pressable
        testID="conversation-entry-end"
        accessibilityRole="button"
        onLayout={handleLayout}
        onPress={() => onSelect(entry)}
        style={[styles.endBanner, endTone, highlightStyle]}
      >
        <Text style={[styles.endTitle, { color: titleColor }]}>{entry.headline}</Text>
        {entry.body ? <Text style={styles.endSub}>{entry.body}</Text> : null}
      </Pressable>
    );
  }

  // 止まっているバナー
  if (entry.kind === "stall") {
    return (
      <Pressable
        testID="conversation-entry-stall"
        accessibilityRole="button"
        onLayout={handleLayout}
        onPress={() => onSelect(entry)}
        style={[styles.sysBox, highlightStyle]}
      >
        <Text style={[styles.headline, { color: CONV_COLORS.yellow }]}>{entry.headline}</Text>
        {entry.body ? <Text style={styles.bodyText}>{entry.body}</Text> : null}
      </Pressable>
    );
  }

  // 記録係
  if (entry.kind === "recorder") {
    return (
      <Pressable
        testID="conversation-entry-recorder"
        accessibilityRole="button"
        onLayout={handleLayout}
        onPress={() => onSelect(entry)}
        style={[styles.sysLine, highlightStyle]}
      >
        <View style={styles.cardHeader}>
          <Text style={styles.speakerName} numberOfLines={1}>
            {entry.headline}
          </Text>
          <Text style={styles.timeText}>{formatJstTime(entry.at)}</Text>
        </View>
        {entry.body ? (
          <Text style={styles.sysLineBody} numberOfLines={2}>
            {entry.body}
          </Text>
        ) : null}
      </Pressable>
    );
  }

  // 標準の発言カード
  const fromP = participants.get(entry.from);
  const toP = entry.to && entry.to !== "all" ? participants.get(entry.to) : undefined;
  const toLabel = entry.to === "all" ? "全員" : toP?.name ?? null;
  const isOwner = entry.from === "owner";
  const isQuestion = entry.kind === "question";
  const borderAccent = roleColor(fromP?.role);
  const waitingLabel =
    isQuestion && entry.question?.waiting_since
      ? formatWaitingDuration(entry.question.waiting_since)
      : "";
  const progCount = entry.progress?.total ?? 0;
  const hasLongBody = Boolean(entry.body_truncated || (entry.body && entry.body.length > 120));

  return (
    <Pressable
      testID={`conversation-entry-${entry.kind}`}
      accessibilityRole="button"
      accessibilityLabel={`${fromP?.name ?? "担当"} ${entry.headline} の詳細を開く`}
      onLayout={handleLayout}
      onPress={() => onSelect(entry)}
      style={[
        styles.card,
        { borderLeftColor: borderAccent },
        isOwner ? styles.ownerCard : undefined,
        isQuestion && entry.question?.answerable ? styles.questionCard : undefined,
        highlightStyle,
      ]}
    >
      <View style={styles.cardHeader}>
        <ParticipantAvatar participant={fromP} size={22} />
        <Text style={styles.speakerName} numberOfLines={1}>
          {fromP?.name ?? "担当"}
        </Text>
        {fromP?.role_label ? (
          <Text style={styles.roleLabel} numberOfLines={1}>
            {fromP.role_label}
          </Text>
        ) : null}
        <Text style={styles.timeText}>
          {entry.kind === "request" ? formatJstDateTime(entry.at) : formatJstTime(entry.at)}
        </Text>
      </View>

      {toLabel || entry.step?.title ? (
        <Text style={styles.toLine}>
          {toLabel ? `→ ${toLabel}` : ""}
          {toLabel && entry.step?.title ? " · " : ""}
          {entry.step?.title ?? ""}
        </Text>
      ) : null}

      <RouteChips route={entry.route} />

      <View style={styles.headlineRow}>
        <Text style={[styles.headline, { color: verdictTextColor(entry.verdict) }]}>
          {entry.headline}
        </Text>
        {isQuestion && entry.question?.answerable ? (
          <View style={styles.waitingBadge}>
            <Text style={styles.waitingBadgeText}>
              {entry.question.waiting_since ? (waitingLabel ? waitingLabel + " 待ち" : "回答待ち") : "後から回答できます"}
            </Text>
          </View>
        ) : null}
      </View>

      {entry.body ? (
        <HighlightText
          text={entry.body}
          mark={entry.mark}
          style={styles.bodyText}
          numberOfLines={isQuestion ? undefined : 4}
        />
      ) : null}

      {(entry.plan_steps ?? []).length > 0 ? (
        <View style={styles.planList}>
          {(entry.plan_steps ?? []).map((ps, idx) => (
            <View key={idx} style={styles.planRow}>
              <Text style={styles.planNum}>{idx + 1}.</Text>
              <Text style={styles.planTitle}>
                {ps.title}
                {ps.assignee ? <Text style={styles.planAssignee}>{`  ${ps.assignee}`}</Text> : null}
              </Text>
            </View>
          ))}
        </View>
      ) : null}

      {(entry.items ?? []).length > 0 ? (
        <View style={styles.reviewList}>
          {(entry.items ?? []).map((item, idx) => {
            const major = item.severity === "major" || item.severity === "blocker";
            return (
              <View key={idx} style={[styles.reviewItem, major ? styles.reviewItemMajor : undefined]}>
                <Text style={styles.reviewText} numberOfLines={3}>
                  {item.kind_label}
                  {item.location ? ` · ${item.location}` : ""}
                  {" · "}
                  {item.description}
                </Text>
              </View>
            );
          })}
        </View>
      ) : null}

      {(entry.files ?? []).length > 0 ? (
        <Text style={styles.filesLine}>ファイル: {(entry.files ?? []).join(" · ")}</Text>
      ) : null}

      {isQuestion && entry.question?.hidden_reason ? (
        <View style={styles.hiddenReasonBox} testID="conversation-hidden-reason">
          <Text style={styles.hiddenReasonText}>{entry.question.hidden_reason}</Text>
        </View>
      ) : null}

      {isQuestion && entry.question?.followup_job_id ? (
        <QuestionFollowup jobId={entry.question.followup_job_id} />
      ) : null}

      <FlagPills entry={entry} />

      {progCount > 0 ? (
        <Text style={styles.moreLink}>途中経過 {progCount} 件 ›</Text>
      ) : hasLongBody ? (
        <Text style={styles.moreLink}>全文 ›</Text>
      ) : null}
    </Pressable>
  );
}

export function ConversationTimelineNodes(props: TimelineRenderProps) {
  const { nodes, expandedChildren, onToggleChild, onSelect, selectedId, flashId, onMeasureTarget } = props;

  return (
    <>
      {nodes.map((node) => {
        if (node.type === "gap") {
          if (props.filter !== "all") return null;
          return (
            <View key={node.id} style={styles.gapRow} testID="conversation-silence-gap">
              <View style={styles.gapLine} />
              <Text style={styles.gapText}>（{node.minutes} 分）</Text>
              <View style={styles.gapLine} />
            </View>
          );
        }

        if (node.type === "loop") {
          const visible = node.entries.filter((e) => matchesFilter(e, props.filter));
          if (!visible.length) return null;
          return (
            <View
              key={node.id}
              testID="conversation-loop-band"
              onLayout={(ev) => onMeasureTarget?.(`loop:${node.id}`, ev.nativeEvent.layout.y)}
              style={styles.loopBand}
            >
              <Text style={styles.loopTitle}>↻ {node.title}</Text>
              <Text style={styles.loopNote}>{node.note}</Text>
              <View style={styles.loopEntries}>
                {node.entries.map((item) => (
                  <EntryView key={item.id} entry={item} inLoop={true} props={props} />
                ))}
              </View>
            </View>
          );
        }

        if (node.type === "child") {
          const entry = node.entry;
          const isOpen = expandedChildren.has(entry.id);
          const childInfo = entry.child;
          const dur = formatDurationShortMinutes(childInfo?.duration_ms);
          const metaText = [
            childInfo?.status_label ?? "",
            dur,
            childInfo?.entry_count ? `${childInfo.entry_count} 件` : "",
          ]
            .filter(Boolean)
            .join(" · ");
          const isSelected = selectedId === entry.id;
          const isFlashing = flashId === entry.id;
          const statusColor =
            childInfo?.status === "failed"
              ? CONV_COLORS.red
              : childInfo?.status === "succeeded"
                ? CONV_COLORS.green
                : childInfo?.status === "waiting_human"
                  ? CONV_COLORS.yellow
                  : CONV_COLORS.blue;

          return (
            <View
              key={entry.id}
              testID="conversation-child-section"
              onLayout={(ev) => onMeasureTarget?.(entry.id, ev.nativeEvent.layout.y)}
              style={[
                styles.childBox,
                entry.depth === 0 ? styles.childIndentFirst : undefined,
                isFlashing ? styles.flashBorder : isSelected ? styles.selectedBorder : undefined,
              ]}
            >
              <Pressable
                testID={`conversation-child-toggle-${entry.id}`}
                accessibilityRole="button"
                accessibilityState={{ expanded: isOpen }}
                onPress={() => onToggleChild(entry.id)}
                onLongPress={() => onSelect(entry)}
                style={styles.childHeader}
              >
                <View style={styles.childKindBadge}>
                  <Text style={styles.childKindText}>
                    {entry.depth >= 1 ? `子の仕事（第 ${entry.depth + 1} 階層）` : "子の仕事"}
                  </Text>
                </View>
                <Text style={styles.childTitle}>{childInfo?.title ?? entry.headline}</Text>
                {metaText ? <Text style={[styles.childMeta, { color: statusColor }]}>{metaText}</Text> : null}
                <Text style={styles.childToggle}>{isOpen ? "閉じる ▴" : "開く ▾"}</Text>
              </Pressable>

              {isOpen ? (
                <View style={styles.childBody} testID={`conversation-child-body-${entry.id}`}>
                  {childInfo?.instruction ? (
                    <Text style={styles.childGoal} numberOfLines={3}>
                      渡した目標: {childInfo.instruction}
                    </Text>
                  ) : null}
                  <ConversationTimelineNodes {...props} nodes={node.children} />
                </View>
              ) : null}
            </View>
          );
        }

        return <EntryView key={node.entry.id} entry={node.entry} inLoop={false} props={props} />;
      })}
    </>
  );
}

const styles = StyleSheet.create({
  avatar: {
    alignItems: "center",
    justifyContent: "center",
    flexShrink: 0,
  },
  avatarText: {
    color: CONV_COLORS.crust,
    fontWeight: "700",
  },
  card: {
    backgroundColor: CONV_COLORS.base,
    borderWidth: 1,
    borderColor: CONV_COLORS.s1,
    borderLeftWidth: 3,
    borderRadius: 12,
    paddingHorizontal: 10,
    paddingVertical: 8,
    minWidth: 0,
    maxWidth: "100%",
  },
  ownerCard: {
    backgroundColor: "rgba(148,226,213,0.08)",
    borderColor: "rgba(148,226,213,0.38)",
    marginLeft: 24,
  },
  questionCard: {
    borderColor: "rgba(249,226,175,0.65)",
  },
  selectedBorder: {
    borderColor: CONV_COLORS.blue,
    borderWidth: 1.5,
  },
  flashBorder: {
    borderColor: CONV_COLORS.yellow,
    borderWidth: 2,
  },
  cardHeader: {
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
    marginLeft: "auto",
    color: CONV_COLORS.ov,
    fontSize: 11.5,
    fontVariant: ["tabular-nums"],
    flexShrink: 0,
  },
  toLine: {
    color: CONV_COLORS.ov,
    fontSize: 12,
    marginTop: 2,
    flexShrink: 1,
  },
  routeRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: 4,
    marginTop: 4,
    maxWidth: "100%",
  },
  routeChip: {
    backgroundColor: CONV_COLORS.s1,
    borderRadius: 4,
    paddingHorizontal: 5,
    paddingVertical: 1,
    maxWidth: "100%",
    flexShrink: 1,
  },
  routeChipText: {
    fontFamily: MONO_FONT,
    fontSize: 11,
    lineHeight: 16,
    color: CONV_COLORS.sub,
    flexShrink: 1,
  },
  chainWrap: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    gap: 4,
    maxWidth: "100%",
  },
  hopGroup: {
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
    maxWidth: "100%",
    flexShrink: 1,
  },
  hopArrow: {
    color: CONV_COLORS.ov,
    fontSize: 11,
  },
  hop: {
    borderWidth: 1,
    borderRadius: 6,
    paddingHorizontal: 6,
    paddingVertical: 1,
    backgroundColor: CONV_COLORS.base,
    maxWidth: "100%",
    flexShrink: 1,
  },
  hopOk: {
    borderColor: "rgba(166,227,161,0.5)",
  },
  hopNg: {
    borderColor: CONV_COLORS.s1,
  },
  hopTextOk: {
    color: CONV_COLORS.text,
    fontSize: 11.5,
    flexShrink: 1,
  },
  hopTextNg: {
    color: CONV_COLORS.ov,
    fontSize: 11.5,
    flexShrink: 1,
  },
  hopFailReason: {
    color: CONV_COLORS.red,
  },
  hopDur: {
    color: CONV_COLORS.ov,
    fontSize: 11,
  },
  headlineRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    gap: 6,
    marginTop: 4,
    minWidth: 0,
  },
  headline: {
    fontSize: 14,
    fontWeight: "700",
    color: CONV_COLORS.text,
    flexShrink: 1,
  },
  waitingBadge: {
    borderWidth: 1,
    borderColor: "rgba(249,226,175,0.6)",
    backgroundColor: "rgba(249,226,175,0.1)",
    borderRadius: 999,
    paddingHorizontal: 7,
    paddingVertical: 1,
  },
  waitingBadgeText: {
    color: CONV_COLORS.yellow,
    fontSize: 11,
  },
  bodyText: {
    color: CONV_COLORS.text,
    fontSize: 13.5,
    lineHeight: 20,
    marginTop: 3,
    flexShrink: 1,
  },
  mark: {
    backgroundColor: "rgba(249,226,175,0.28)",
    color: CONV_COLORS.text,
  },
  planList: {
    marginTop: 5,
    gap: 3,
  },
  planRow: {
    flexDirection: "row",
    gap: 6,
    minWidth: 0,
  },
  planNum: {
    color: CONV_COLORS.ov,
    fontSize: 12.5,
    width: 18,
    textAlign: "right",
  },
  planTitle: {
    color: CONV_COLORS.text,
    fontSize: 13,
    flex: 1,
    minWidth: 0,
  },
  planAssignee: {
    color: CONV_COLORS.ov,
    fontSize: 11.5,
  },
  reviewList: {
    marginTop: 6,
    gap: 4,
  },
  reviewItem: {
    borderLeftWidth: 3,
    borderLeftColor: CONV_COLORS.s2,
    paddingLeft: 7,
  },
  reviewItemMajor: {
    borderLeftColor: CONV_COLORS.yellow,
  },
  reviewText: {
    color: CONV_COLORS.text,
    fontSize: 12.5,
    lineHeight: 18,
    flexShrink: 1,
  },
  filesLine: {
    marginTop: 5,
    color: CONV_COLORS.sub,
    fontSize: 12,
    flexShrink: 1,
  },
  hiddenReasonBox: {
    marginTop: 6,
    borderWidth: 1,
    borderColor: "rgba(243,139,168,0.5)",
    backgroundColor: "rgba(243,139,168,0.1)",
    borderRadius: 8,
    paddingHorizontal: 8,
    paddingVertical: 5,
  },
  hiddenReasonText: {
    color: CONV_COLORS.red,
    fontSize: 12,
    lineHeight: 17,
    flexShrink: 1,
  },
  flagsWrap: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: 4,
    marginTop: 6,
    maxWidth: "100%",
  },
  flagPill: {
    borderWidth: 1,
    borderRadius: 999,
    paddingHorizontal: 8,
    paddingVertical: 1,
    maxWidth: "100%",
  },
  flagText: {
    fontSize: 11.5,
    flexShrink: 1,
  },
  moreLink: {
    marginTop: 6,
    fontSize: 12.5,
    color: CONV_COLORS.blue,
  },
  sysLine: {
    backgroundColor: CONV_COLORS.crust,
    borderWidth: 1,
    borderStyle: "dashed",
    borderColor: CONV_COLORS.s1,
    borderRadius: 10,
    paddingHorizontal: 9,
    paddingVertical: 6,
    gap: 4,
    minWidth: 0,
    maxWidth: "100%",
  },
  sysLineLabel: {
    color: CONV_COLORS.ov,
    fontSize: 12,
    flexShrink: 1,
  },
  sysLineText: {
    color: CONV_COLORS.sub,
    fontSize: 12,
    flexShrink: 1,
  },
  sysLineBody: {
    color: CONV_COLORS.ov,
    fontSize: 12,
    lineHeight: 17,
    flexShrink: 1,
  },
  sysBox: {
    backgroundColor: "rgba(249,226,175,0.08)",
    borderWidth: 1,
    borderColor: "rgba(249,226,175,0.45)",
    borderRadius: 12,
    paddingHorizontal: 10,
    paddingVertical: 8,
    minWidth: 0,
    maxWidth: "100%",
  },
  blockTop: {
    marginTop: 5,
  },
  gapRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    paddingVertical: 2,
  },
  gapLine: {
    flex: 1,
    borderTopWidth: 1,
    borderStyle: "dashed",
    borderColor: "rgba(249,226,175,0.45)",
  },
  gapText: {
    color: CONV_COLORS.yellow,
    fontSize: 12,
  },
  endBanner: {
    borderRadius: 10,
    borderWidth: 1,
    paddingHorizontal: 10,
    paddingVertical: 8,
    alignItems: "center",
  },
  endFailed: {
    backgroundColor: "rgba(243,139,168,0.1)",
    borderColor: "rgba(243,139,168,0.4)",
  },
  endSucceeded: {
    backgroundColor: "rgba(166,227,161,0.1)",
    borderColor: "rgba(166,227,161,0.4)",
  },
  endNeutral: {
    backgroundColor: CONV_COLORS.base,
    borderColor: CONV_COLORS.s1,
  },
  endTitle: {
    fontWeight: "700",
    fontSize: 13.5,
    textAlign: "center",
  },
  endSub: {
    color: CONV_COLORS.sub,
    fontSize: 12,
    marginTop: 2,
    textAlign: "center",
  },
  loopBand: {
    borderLeftWidth: 4,
    borderLeftColor: CONV_COLORS.yellow,
    backgroundColor: "rgba(249,226,175,0.06)",
    borderTopRightRadius: 12,
    borderBottomRightRadius: 12,
    paddingVertical: 8,
    paddingLeft: 8,
    paddingRight: 2,
    gap: 4,
    minWidth: 0,
    maxWidth: "100%",
  },
  loopTitle: {
    color: CONV_COLORS.yellow,
    fontWeight: "700",
    fontSize: 13,
    flexShrink: 1,
  },
  loopNote: {
    color: CONV_COLORS.sub,
    fontSize: 12,
    marginBottom: 2,
    flexShrink: 1,
  },
  loopEntries: {
    gap: 6,
  },
  miniRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    backgroundColor: CONV_COLORS.base,
    borderWidth: 1,
    borderColor: CONV_COLORS.s1,
    borderRadius: 10,
    paddingHorizontal: 8,
    paddingVertical: 6,
    minWidth: 0,
    maxWidth: "100%",
  },
  miniHeadline: {
    color: CONV_COLORS.text,
    fontWeight: "700",
    fontSize: 12.5,
    flexShrink: 0,
  },
  miniSub: {
    color: CONV_COLORS.ov,
    fontSize: 12,
    flex: 1,
    minWidth: 0,
  },
  childBox: {
    borderWidth: 1,
    borderColor: "rgba(203,166,247,0.4)",
    borderRadius: 12,
    backgroundColor: "rgba(203,166,247,0.05)",
    minWidth: 0,
    maxWidth: "100%",
  },
  childIndentFirst: {
    marginLeft: 6,
  },
  childHeader: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    gap: 6,
    paddingHorizontal: 10,
    paddingVertical: 8,
    minWidth: 0,
  },
  childKindBadge: {
    borderWidth: 1,
    borderColor: "rgba(203,166,247,0.5)",
    borderRadius: 4,
    paddingHorizontal: 5,
    paddingVertical: 1,
  },
  childKindText: {
    color: CONV_COLORS.mauve,
    fontSize: 11,
  },
  childTitle: {
    color: CONV_COLORS.text,
    fontWeight: "700",
    fontSize: 13.5,
    flexShrink: 1,
    minWidth: 0,
  },
  childMeta: {
    fontSize: 12,
    flexShrink: 1,
  },
  childToggle: {
    marginLeft: "auto",
    color: CONV_COLORS.blue,
    fontSize: 12.5,
  },
  childBody: {
    paddingHorizontal: 8,
    paddingBottom: 8,
    gap: 6,
    minWidth: 0,
  },
  childGoal: {
    fontSize: 12.5,
    color: CONV_COLORS.sub,
    borderLeftWidth: 3,
    borderLeftColor: CONV_COLORS.mauve,
    paddingLeft: 7,
    lineHeight: 18,
    flexShrink: 1,
  },
});
