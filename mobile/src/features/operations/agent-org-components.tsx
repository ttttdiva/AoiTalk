/**
 * Mobile 組織図（Operations → Agent）のネイティブ UI コンポーネント群。
 *
 * - WebView を使わず React Native + react-native-paper で構築する。
 * - 幅 360〜430px で横にはみ出さないよう flexShrink / minWidth: 0 / flexWrap を徹底する。
 * - 内部 ID（UUID / slug）は画面へ表示しない。
 */

import React, { useEffect, useMemo, useState } from 'react';
import {
  ActivityIndicator,
  Modal,
  Pressable,
  ScrollView,
  StyleSheet,
  TextInput as NativeTextInput,
  View,
} from 'react-native';
import { Button, Text, useTheme } from 'react-native-paper';
import type { TeamRole } from '../../lib/agents-api';
import {
  delegateCandidatesFor,
  stateLabel,
  teamRoleLabel,
  type OrgNode,
  type OrgOwnerOption,
  type OrgTeamNode,
  type OrgTree,
} from './agent-org-model';

export type OrgPalette = {
  dark: boolean;
  bg: string;
  surface: string;
  surfaceAlt: string;
  border: string;
  text: string;
  muted: string;
  primary: string;
  primaryBg: string;
  ready: string;
  readyBg: string;
  reserve: string;
  reserveBg: string;
  staff: string;
  staffBg: string;
  delegate: string;
  warn: string;
  warnBg: string;
  nsfw: string;
  nsfwBg: string;
  slate: string;
  scrim: string;
};

export function useOrgPalette(): OrgPalette {
  const theme = useTheme();
  return useMemo(() => {
    if (theme.dark) {
      return {
        dark: true,
        bg: theme.colors.background ?? '#11111b',
        surface: theme.colors.surface ?? '#1e1e2e',
        surfaceAlt: '#26273b',
        border: '#36384e',
        text: '#e2e8ed',
        muted: '#9aa4b2',
        primary: '#75b8e5',
        primaryBg: '#193140',
        ready: '#76c69c',
        readyBg: '#18362a',
        reserve: '#c3a8ee',
        reserveBg: '#2c243d',
        staff: '#38bdf8',
        staffBg: '#163240',
        delegate: '#38bdf8',
        warn: '#f59e0b',
        warnBg: '#3b2c15',
        nsfw: '#f472b6',
        nsfwBg: '#3b152a',
        slate: '#64748b',
        scrim: 'rgba(6, 9, 18, 0.62)',
      };
    }
    return {
      dark: false,
      bg: '#f4f6f9',
      surface: '#ffffff',
      surfaceAlt: '#edf1f6',
      border: '#d5dde6',
      text: '#151e2e',
      muted: '#5d6a79',
      primary: '#2f7fb5',
      primaryBg: '#e0eff9',
      ready: '#166534',
      readyBg: '#dcf3e7',
      reserve: '#5b3fa3',
      reserveBg: '#ece6f8',
      staff: '#0e7490',
      staffBg: '#e0f2fe',
      delegate: '#0284c7',
      warn: '#b45309',
      warnBg: '#fef3c7',
      nsfw: '#be185d',
      nsfwBg: '#fce7f3',
      slate: '#64748b',
      scrim: 'rgba(15, 23, 42, 0.45)',
    };
  }, [theme.colors.background, theme.colors.surface, theme.dark]);
}

/** 複数持ち主がいるときだけ表示する持ち主切り替えバー（Web 版の「持ち主」選択と揃える） */
export function OwnerPickerBar({
  owners,
  selectedOwnerId,
  palette,
  onSelectOwner,
}: {
  owners: OrgOwnerOption[];
  selectedOwnerId: string;
  palette: OrgPalette;
  onSelectOwner: (ownerId: string) => void;
}) {
  if (owners.length <= 1) return null;
  return (
    <View style={styles.ownerPickerRow} testID="agent-org-owner-picker">
      <Text style={[styles.ownerPickerLabel, { color: palette.muted }]}>持ち主</Text>
      <ScrollView
        horizontal
        showsHorizontalScrollIndicator={false}
        contentContainerStyle={styles.ownerPickerScroll}
      >
        {owners.map((item) => {
          const active = item.id === selectedOwnerId;
          const label = `${item.name}（${item.count}）`;
          return (
            <Pressable
              key={item.id}
              onPress={() => onSelectOwner(item.id)}
              accessibilityRole="radio"
              accessibilityState={{ selected: active }}
              accessibilityLabel={`持ち主: ${label}`}
              style={({ pressed }) => [
                styles.ownerPickerChip,
                {
                  borderColor: active ? palette.primary : palette.border,
                  backgroundColor: active ? palette.primaryBg : palette.surface,
                  opacity: pressed ? 0.78 : 1,
                },
              ]}
            >
              <Text
                style={[
                  styles.ownerPickerChipText,
                  { color: active ? palette.primary : palette.text },
                ]}
                numberOfLines={1}
              >
                {label}
              </Text>
            </Pressable>
          );
        })}
      </ScrollView>
    </View>
  );
}

/** 凡例バー（実線 = 所属・直属、破線 = 依頼できる） */
export function OrgLegendStrip({ palette }: { palette: OrgPalette }) {
  return (
    <View style={styles.legendStrip} testID="agent-org-legend">
      <View style={styles.legendItem}>
        <View style={[styles.legendSolid, { backgroundColor: palette.primary }]} />
        <Text style={[styles.legendText, { color: palette.muted }]}>所属・直属</Text>
      </View>
      <View style={styles.legendItem}>
        <View style={styles.legendDashed}>
          <View style={[styles.legendDashSeg, { backgroundColor: palette.delegate }]} />
          <View style={[styles.legendDashSeg, { backgroundColor: palette.delegate }]} />
          <View style={[styles.legendDashSeg, { backgroundColor: palette.delegate }]} />
        </View>
        <Text style={[styles.legendText, { color: palette.muted }]}>依頼できる（詳細で編集）</Text>
      </View>
    </View>
  );
}

/** セクション見出し（360px 幅でも右端が切れないよう折り返し対応） */
export function OrgSectionHeader({
  title,
  note,
  palette,
}: {
  title: string;
  note?: string;
  palette: OrgPalette;
}) {
  return (
    <View style={styles.sectionHeader}>
      <Text style={[styles.sectionTitle, { color: palette.muted }]} numberOfLines={1} ellipsizeMode="tail">
        {title}
      </Text>
      {note ? (
        <Text style={[styles.sectionNote, { color: palette.muted }]} numberOfLines={1} ellipsizeMode="tail">
          {note}
        </Text>
      ) : null}
    </View>
  );
}

/** 滑らかな曲線（丸角エルボー）で縦の木を描く枝ラッパー */
export function TreeBranchItem({
  color,
  isLast,
  gutter = 18,
  children,
}: {
  color: string;
  isLast: boolean;
  gutter?: number;
  children: React.ReactNode;
}) {
  const trunkLeft = 5;
  const elbowWidth = Math.max(8, gutter - trunkLeft);
  return (
    <View style={[styles.branchItem, { paddingLeft: gutter }]}>
      {!isLast ? (
        <View
          pointerEvents="none"
          style={[
            styles.branchTrunk,
            {
              left: trunkLeft,
              backgroundColor: color,
            },
          ]}
        />
      ) : null}
      <View
        pointerEvents="none"
        style={[
          styles.branchElbow,
          {
            left: trunkLeft,
            width: elbowWidth,
            borderColor: color,
          },
        ]}
      />
      <View style={styles.branchContent}>{children}</View>
    </View>
  );
}

/** あなた（持ち主）→ 会話ピル → 窓口カードの上部ブロック */
export function OwnerFrontDeskSection({
  frontDesk,
  ownerLabel = 'あなた（持ち主）',
  palette,
  onSelectAgent,
}: {
  frontDesk: OrgNode;
  ownerLabel?: string;
  palette: OrgPalette;
  onSelectAgent: (node: OrgNode) => void;
}) {
  return (
    <View style={styles.ownerSection} testID="agent-org-frontdesk-section">
      <View
        style={[
          styles.ownerPill,
          {
            backgroundColor: palette.surface,
            borderColor: palette.primary,
          },
        ]}
      >
        <View style={[styles.ownerDot, { backgroundColor: palette.primary }]} />
        <Text style={[styles.ownerText, { color: palette.text }]}>{ownerLabel}</Text>
      </View>

      <View style={styles.ownerConnector}>
        <View style={[styles.ownerStem, { backgroundColor: palette.primary }]} />
        <View style={[styles.convPill, { backgroundColor: palette.primaryBg }]}>
          <Text style={[styles.convPillText, { color: palette.primary }]}>
            ⇅ 会話（直接話す唯一の Agent）
          </Text>
        </View>
        <View style={[styles.ownerStem, { backgroundColor: palette.primary }]} />
      </View>

      <AgentOrgCard node={frontDesk} palette={palette} variant="frontdesk" onPress={() => onSelectAgent(frontDesk)} />
    </View>
  );
}

function badgeColors(
  tone: OrgNode['badgeTone'],
  palette: OrgPalette,
): { border: string; text: string; bg: string } {
  switch (tone) {
    case 'front':
      return { border: palette.primary, text: palette.primary, bg: palette.primaryBg };
    case 'staff':
      return { border: palette.staff, text: palette.staff, bg: palette.staffBg };
    case 'commander':
      return { border: palette.slate, text: palette.text, bg: palette.surfaceAlt };
    case 'leader':
      return { border: palette.ready, text: palette.ready, bg: palette.readyBg };
    case 'review':
      return { border: palette.reserve, text: palette.reserve, bg: palette.reserveBg };
    case 'verify':
      return { border: palette.primary, text: palette.primary, bg: palette.primaryBg };
    default:
      return { border: palette.border, text: palette.muted, bg: palette.bg };
  }
}

/** Agent カード（通常 / 窓口 / 統括 / チーム内コンパクト） */
export function AgentOrgCard({
  node,
  palette,
  variant = 'default',
  accentColor,
  onPress,
}: {
  node: OrgNode;
  palette: OrgPalette;
  variant?: 'default' | 'frontdesk' | 'commander' | 'compact';
  accentColor?: string;
  onPress: () => void;
}) {
  const badge = badgeColors(node.badgeTone, palette);
  const compact = variant === 'compact';
  const borderColor =
    variant === 'frontdesk'
      ? palette.primary
      : variant === 'commander'
        ? palette.slate
        : accentColor
          ? `${accentColor}88`
          : palette.border;
  const borderWidth = variant === 'frontdesk' || variant === 'commander' ? 1.5 : 1;

  const modelChipStyle =
    node.modelTone === 'nsfw'
      ? { backgroundColor: palette.nsfwBg, borderColor: palette.nsfw, borderStyle: 'solid' as const }
      : node.modelTone === 'auto'
        ? { backgroundColor: 'transparent', borderColor: palette.border, borderStyle: 'dashed' as const }
        : { backgroundColor: palette.primaryBg, borderColor: `${palette.primary}66`, borderStyle: 'solid' as const };

  const modelTextColor =
    node.modelTone === 'nsfw'
      ? palette.nsfw
      : node.modelTone === 'auto'
        ? palette.muted
        : palette.text;

  return (
    <Pressable
      onPress={onPress}
      accessibilityRole="button"
      accessibilityLabel={`${node.name}の詳細を開く`}
      style={({ pressed }) => [
        compact ? styles.subCard : styles.card,
        {
          backgroundColor: palette.surface,
          borderColor,
          borderWidth,
          opacity: pressed ? 0.88 : 1,
        },
      ]}
    >
      <View style={styles.cardHeaderRow}>
        <View
          style={[
            styles.statusDot,
            {
              backgroundColor: node.state === 'active' ? palette.ready : palette.warn,
            },
          ]}
        />
        <Text
          style={[compact ? styles.subCardName : styles.cardName, { color: palette.text }]}
          numberOfLines={1}
          ellipsizeMode="tail"
        >
          {node.name}
        </Text>
        <View
          style={[
            styles.roleBadge,
            {
              borderColor: badge.border,
              backgroundColor: badge.bg,
            },
          ]}
        >
          <Text style={[styles.roleBadgeText, { color: badge.text }]} numberOfLines={1}>
            {node.roleLabel}
          </Text>
        </View>
      </View>

      {!compact ? (
        <Text style={[styles.cardSummary, { color: palette.muted }]} numberOfLines={2} ellipsizeMode="tail">
          {node.summary}
        </Text>
      ) : null}

      <View style={styles.metaRow}>
        <View style={[styles.metaChip, modelChipStyle]}>
          <Text style={[styles.metaChipText, { color: modelTextColor }]} numberOfLines={1} ellipsizeMode="tail">
            {node.modelLabel}
          </Text>
        </View>
        {node.modelOwn && node.modelMore ? (
          <View style={[styles.metaChip, { backgroundColor: palette.surfaceAlt, borderColor: palette.border }]}>
            <Text style={[styles.metaChipText, { color: palette.muted }]}>{node.modelMore}</Text>
          </View>
        ) : null}
        {node.concurrencyLabel ? (
          <View style={[styles.metaChip, { backgroundColor: palette.surfaceAlt, borderColor: palette.border }]}>
            <Text style={[styles.metaChipText, { color: palette.muted }]}>{node.concurrencyLabel}</Text>
          </View>
        ) : null}
        {node.sharedTeamCount > 0 ? (
          <View style={[styles.metaChip, { backgroundColor: palette.surfaceAlt, borderColor: palette.border }]}>
            <Text style={[styles.metaChipText, { color: palette.muted }]}>
              {node.sharedTeamCount} チームで使用
            </Text>
          </View>
        ) : null}
        {node.delegateScope === 'list' && node.delegateCount > 0 ? (
          <View
            style={[
              styles.metaChip,
              styles.delegateChip,
              {
                borderColor: palette.delegate,
              },
            ]}
          >
            <Text style={[styles.metaChipText, { color: palette.delegate }]}>
              → {node.delegateCount} 件に依頼可
            </Text>
          </View>
        ) : node.delegateScope === 'lock' ||
          node.delegateScope === 'any' ||
          node.delegateScope === 'legacy' ? (
          <View
            style={[
              styles.metaChip,
              styles.delegateChip,
              {
                borderColor: palette.delegate,
              },
            ]}
          >
            <Text style={[styles.metaChipText, { color: palette.delegate }]}>
              {node.delegateScope === 'lock'
                ? '🔒 誰にでも'
                : node.delegateScope === 'legacy'
                  ? '誰にでも（旧い版）'
                  : '誰にでも'}
            </Text>
          </View>
        ) : null}
      </View>
    </Pressable>
  );
}

/** チーム折りたたみアコーディオン（タップでリーダー → メンバーを展開） */
export function TeamAccordionCard({
  team,
  expanded,
  palette,
  onToggle,
  onSelectAgent,
}: {
  team: OrgTeamNode;
  expanded: boolean;
  palette: OrgPalette;
  onToggle: () => void;
  onSelectAgent: (node: OrgNode) => void;
}) {
  return (
    <View
      style={[
        styles.teamCard,
        {
          backgroundColor: palette.surface,
          borderColor: palette.border,
          borderLeftColor: team.color,
        },
      ]}
      testID={`agent-org-team-${team.key ?? team.name}`}
    >
      <Pressable
        onPress={onToggle}
        accessibilityRole="button"
        accessibilityState={{ expanded }}
        accessibilityLabel={`${team.name}チームを${expanded ? '閉じる' : '開く'}`}
        style={({ pressed }) => [styles.teamHeader, { opacity: pressed ? 0.85 : 1 }]}
      >
        <Text style={[styles.teamChevron, { color: palette.muted }]}>{expanded ? '▾' : '▸'}</Text>
        <Text style={[styles.teamName, { color: team.color }]} numberOfLines={1} ellipsizeMode="tail">
          {team.name}
        </Text>
        <Text style={[styles.teamLeaderPreview, { color: palette.muted }]} numberOfLines={1} ellipsizeMode="tail">
          {team.leader ? team.leader.name : 'リーダー未設定'}
        </Text>
        <View style={[styles.teamCountBadge, { backgroundColor: palette.surfaceAlt }]}>
          <Text style={[styles.teamCountText, { color: palette.muted }]}>{team.totalCount}</Text>
        </View>
      </Pressable>

      {expanded ? (
        <View
          style={[
            styles.teamBody,
            {
              borderTopColor: palette.border,
              backgroundColor: palette.dark ? '#191b2a' : '#f8fafc',
            },
          ]}
        >
          {team.leader ? (
            <AgentOrgCard
              node={team.leader}
              palette={palette}
              accentColor={team.color}
              onPress={() => onSelectAgent(team.leader!)}
            />
          ) : null}

          {team.members.length > 0 ? (
            <View style={styles.teamMembersList}>
              {team.members.map((member, index) => (
                <TreeBranchItem
                  key={member.id}
                  color={team.color}
                  isLast={index === team.members.length - 1}
                  gutter={16}
                >
                  <AgentOrgCard
                    node={member}
                    palette={palette}
                    variant="compact"
                    onPress={() => onSelectAgent(member)}
                  />
                </TreeBranchItem>
              ))}
            </View>
          ) : null}

          {team.sharedReferences.length > 0 ? (
            <View style={styles.sharedRefRow}>
              {team.sharedReferences.map((refNode) => (
                <Pressable
                  key={refNode.id}
                  onPress={() => onSelectAgent(refNode)}
                  accessibilityRole="button"
                  accessibilityLabel={`${refNode.name}（共有）の詳細を開く`}
                  style={({ pressed }) => [
                    styles.sharedRefChip,
                    {
                      borderColor: palette.border,
                      backgroundColor: palette.surface,
                      opacity: pressed ? 0.8 : 1,
                    },
                  ]}
                >
                  <Text style={[styles.sharedRefText, { color: palette.muted }]} numberOfLines={1}>
                    {refNode.name}（共有）↗
                  </Text>
                </Pressable>
              ))}
            </View>
          ) : null}

          {!team.leader && team.members.length === 0 && team.sharedReferences.length === 0 ? (
            <Text style={[styles.emptyTeamText, { color: palette.muted }]}>
              このチームにはまだメンバーがいません。
            </Text>
          ) : null}
        </View>
      ) : null}
    </View>
  );
}

/** Agent 詳細ボトムシート（詳細画面遷移・チーム出し入れ・依頼できる相手の追加/解除） */
export function AgentDetailSheet({
  node,
  tree,
  canManage,
  canManageTeam,
  busy,
  feedback,
  palette,
  onClose,
  onOpenDetail,
  onOpenTeamAssign,
  onToggleDelegate,
}: {
  node: OrgNode | null;
  tree: OrgTree;
  canManage: boolean;
  canManageTeam?: boolean;
  busy: boolean;
  feedback: string | null;
  palette: OrgPalette;
  onClose: () => void;
  onOpenDetail: (agentId: string) => void;
  onOpenTeamAssign: (node: OrgNode) => void;
  onToggleDelegate: (source: OrgNode, targetId: string, enable: boolean) => void;
}) {
  const [delegateFilter, setDelegateFilter] = useState('');
  const [showPicker, setShowPicker] = useState(false);

  useEffect(() => {
    setDelegateFilter('');
    setShowPicker(false);
  }, [node?.id]);

  const candidates = useMemo(() => {
    if (!node) return [];
    return delegateCandidatesFor(node, tree);
  }, [node, tree]);

  const filteredCandidates = useMemo(() => {
    const q = delegateFilter.trim().toLowerCase();
    if (!q) return candidates;
    return candidates.filter(
      (c) => c.name.toLowerCase().includes(q) || c.roleLabel.toLowerCase().includes(q),
    );
  }, [candidates, delegateFilter]);

  if (!node) return null;

  const teamNames = node.teamIds
    .map((tid) => tree.teams.find((t) => t.id === tid)?.name)
    .filter((name): name is string => Boolean(name));
  const canChangeTeam = (canManageTeam ?? canManage) && !node.isDefault && node.state !== 'retired';
  const canEditDelegate = canManage && node.state !== 'retired';
  const currentDelegates = node.delegateTargetIds
    .map((id) => tree.nodesById[id])
    .filter((item): item is OrgNode => Boolean(item));

  return (
    <Modal visible transparent animationType="slide" onRequestClose={onClose}>
      <View style={[styles.modalRoot, { backgroundColor: palette.scrim }]}>
        <Pressable style={styles.modalBackdrop} onPress={onClose} accessibilityLabel="詳細シートを閉じる" />
        <View style={[styles.sheetContainer, { backgroundColor: palette.surface, borderColor: palette.border }]}>
          <View style={[styles.grabber, { backgroundColor: palette.border }]} />
          <View style={styles.sheetHeader}>
            <View style={styles.sheetTitleWrap}>
              <Text style={[styles.sheetTitle, { color: palette.text }]} numberOfLines={2}>
                {node.name}
              </Text>
              <Text style={[styles.sheetSubtitle, { color: palette.muted }]}>
                {node.roleLabel} · {stateLabel(node.state)}
                {node.characterName ? ` · ${node.characterName}` : ''}
              </Text>
            </View>
            <Pressable
              onPress={onClose}
              accessibilityRole="button"
              accessibilityLabel="閉じる"
              style={[styles.closeIconBtn, { borderColor: palette.border }]}
            >
              <Text style={[styles.closeIconText, { color: palette.text }]}>✕</Text>
            </Pressable>
          </View>

          <ScrollView style={styles.sheetScroll} contentContainerStyle={styles.sheetScrollContent}>
            <View style={styles.sheetSection}>
              <Text style={[styles.sheetSectionLabel, { color: palette.muted }]}>役割</Text>
              <View style={[styles.sheetBox, { backgroundColor: palette.bg, borderColor: palette.border }]}>
                <Text style={[styles.sheetBoxText, { color: palette.text }]}>{node.summary}</Text>
              </View>
            </View>

            <View style={styles.sheetSection}>
              <Text style={[styles.sheetSectionLabel, { color: palette.muted }]}>モデル ＆ 同時実行</Text>
              <View style={[styles.sheetBox, { backgroundColor: palette.bg, borderColor: palette.border }]}>
                <Text style={[styles.sheetBoxText, { color: palette.text }]}>
                  モデル: {node.modelLabel}
                  {node.modelOwn && node.modelMore ? `（${node.modelMore}）` : ''}
                  {node.concurrencyLabel ? ` ／ 上限: ${node.concurrencyLabel}` : ''}
                </Text>
              </View>
            </View>

            <View style={styles.sheetSection}>
              <Text style={[styles.sheetSectionLabel, { color: palette.muted }]}>所属チーム</Text>
              <View style={[styles.sheetBox, { backgroundColor: palette.bg, borderColor: palette.border }]}>
                <Text style={[styles.sheetBoxText, { color: palette.text }]}>
                  {teamNames.length > 0 ? teamNames.join('、') : '未所属'}
                </Text>
              </View>
              {canChangeTeam ? (
                <Pressable
                  onPress={() => onOpenTeamAssign(node)}
                  disabled={busy}
                  accessibilityRole="button"
                  accessibilityLabel={teamNames.length > 0 ? '所属チームを変更' : 'チームへ入れる'}
                  style={({ pressed }) => [
                    styles.secondaryActionBtn,
                    {
                      borderColor: palette.primary,
                      backgroundColor: palette.primaryBg,
                      opacity: busy || pressed ? 0.72 : 1,
                    },
                  ]}
                >
                  <Text style={[styles.secondaryActionText, { color: palette.primary }]}>
                    {teamNames.length > 0 ? 'チームへの出し入れを変更' : 'チームへ入れる'}
                  </Text>
                </Pressable>
              ) : null}
            </View>

            <View style={styles.sheetSection}>
              <View style={styles.delegateHeaderRow}>
                <View style={styles.legendDashed}>
                  <View style={[styles.legendDashSeg, { backgroundColor: palette.delegate }]} />
                  <View style={[styles.legendDashSeg, { backgroundColor: palette.delegate }]} />
                  <View style={[styles.legendDashSeg, { backgroundColor: palette.delegate }]} />
                </View>
                <Text style={[styles.sheetSectionLabel, { color: palette.muted, marginBottom: 0 }]}>
                  依頼できる相手（{node.delegateCount} 件）
                </Text>
              </View>

              {node.delegateMode.kind === 'any' || node.delegateMode.kind === 'legacy' ? (
                <View style={[styles.sheetBox, { backgroundColor: palette.bg, borderColor: palette.border }]}>
                  <Text style={[styles.sheetBoxText, { color: palette.text }]}>
                    自分の有効な Agent なら誰にでも依頼できます。
                  </Text>
                </View>
              ) : currentDelegates.length > 0 ? (
                <View style={styles.delegateChipWrap}>
                  {currentDelegates.map((target) => (
                    <View
                      key={target.id}
                      style={[
                        styles.delegateTargetPill,
                        { borderColor: palette.delegate, backgroundColor: palette.bg },
                      ]}
                    >
                      <Text style={[styles.delegateTargetName, { color: palette.text }]} numberOfLines={1}>
                        → {target.name}
                      </Text>
                      {canEditDelegate ? (
                        <Pressable
                          onPress={() => onToggleDelegate(node, target.id, false)}
                          disabled={busy}
                          accessibilityRole="button"
                          accessibilityLabel={`${target.name}への依頼を外す`}
                          style={styles.removePillBtn}
                        >
                          <Text style={[styles.removePillText, { color: palette.muted }]}>✕</Text>
                        </Pressable>
                      ) : null}
                    </View>
                  ))}
                </View>
              ) : (
                <View style={[styles.sheetBox, { backgroundColor: palette.bg, borderColor: palette.border }]}>
                  <Text style={[styles.sheetBoxText, { color: palette.muted }]}>
                    依頼できる相手は設定されていません。
                  </Text>
                </View>
              )}

              {node.isDefault ? (
                <Text style={[styles.helperNote, { color: palette.muted }]}>
                  ※ 窓口は直属スタッフ（秘書・司書・統括）のみ依頼先にできます。
                </Text>
              ) : null}

              {canEditDelegate ? (
                <View style={styles.delegateEditorBox}>
                  <Pressable
                    onPress={() => setShowPicker((prev) => !prev)}
                    disabled={busy}
                    accessibilityRole="button"
                    accessibilityLabel="依頼できる相手を追加・編集"
                    style={({ pressed }) => [
                      styles.secondaryActionBtn,
                      {
                        borderColor: palette.delegate,
                        borderStyle: 'dashed',
                        backgroundColor: 'transparent',
                        opacity: busy || pressed ? 0.72 : 1,
                      },
                    ]}
                  >
                    <Text style={[styles.secondaryActionText, { color: palette.delegate }]}>
                      {showPicker ? '相手の一覧を閉じる' : '＋ 依頼できる相手を追加・変更'}
                    </Text>
                  </Pressable>

                  {showPicker ? (
                    <View style={styles.candidateListWrap}>
                      {candidates.length > 6 ? (
                        <NativeTextInput
                          value={delegateFilter}
                          onChangeText={setDelegateFilter}
                          placeholder="相手を検索…"
                          placeholderTextColor={palette.muted}
                          style={[
                            styles.miniSearch,
                            {
                              color: palette.text,
                              borderColor: palette.border,
                              backgroundColor: palette.bg,
                            },
                          ]}
                        />
                      ) : null}
                      {filteredCandidates.map((candidate) => {
                        const selected = node.delegateTargetIds.includes(candidate.id);
                        return (
                          <Pressable
                            key={candidate.id}
                            disabled={busy}
                            onPress={() => onToggleDelegate(node, candidate.id, !selected)}
                            accessibilityRole="checkbox"
                            accessibilityState={{ checked: selected }}
                            accessibilityLabel={`${candidate.name}を依頼できる相手に${selected ? '外す' : '追加'}`}
                            style={({ pressed }) => [
                              styles.candidateRow,
                              {
                                backgroundColor: selected ? palette.primaryBg : palette.bg,
                                borderColor: selected ? palette.delegate : palette.border,
                                opacity: busy || pressed ? 0.72 : 1,
                              },
                            ]}
                          >
                            <View style={styles.candidateTextWrap}>
                              <Text style={[styles.candidateName, { color: palette.text }]} numberOfLines={1}>
                                {candidate.name}
                              </Text>
                              <Text style={[styles.candidateRole, { color: palette.muted }]} numberOfLines={1}>
                                {candidate.roleLabel}
                              </Text>
                            </View>
                            <Text style={[styles.candidateAction, { color: selected ? palette.delegate : palette.muted }]}>
                              {selected ? '依頼可 ✓' : '追加 ＋'}
                            </Text>
                          </Pressable>
                        );
                      })}
                      {filteredCandidates.length === 0 ? (
                        <Text style={[styles.helperNote, { color: palette.muted }]}>
                          追加できる相手が見つかりません。
                        </Text>
                      ) : null}
                    </View>
                  ) : null}
                </View>
              ) : null}
            </View>

            {feedback ? (
              <View style={[styles.feedbackBox, { backgroundColor: palette.warnBg, borderColor: palette.warn }]}>
                <Text style={[styles.feedbackText, { color: palette.warn }]}>{feedback}</Text>
              </View>
            ) : null}

            {busy ? (
              <View style={styles.busyRow}>
                <ActivityIndicator size="small" color={palette.primary} />
                <Text style={[styles.helperNote, { color: palette.muted }]}>共有設定を保存しています…</Text>
              </View>
            ) : null}
          </ScrollView>

          <View style={[styles.sheetFooter, { borderTopColor: palette.border }]}>
            <Button
              mode="contained"
              onPress={() => onOpenDetail(node.id)}
              accessibilityLabel="詳細画面を開く"
              style={styles.primarySheetBtn}
            >
              プロンプト・モデル詳細を編集
            </Button>
          </View>
        </View>
      </View>
    </Modal>
  );
}

const ASSIGNABLE_ROLES: { value: TeamRole; label: string }[] = [
  { value: 'worker', label: '作業' },
  { value: 'leader', label: 'リーダー' },
  { value: 'reviewer', label: 'レビュー' },
  { value: 'verifier', label: '検証' },
];

/** チーム所属変更ボトムシート（ドラッグ代替） */
export function TeamAssignSheet({
  node,
  teams,
  busy,
  feedback,
  palette,
  onClose,
  onAssign,
}: {
  node: OrgNode | null;
  teams: OrgTeamNode[];
  busy: boolean;
  feedback: string | null;
  palette: OrgPalette;
  onClose: () => void;
  onAssign: (node: OrgNode, targetTeamId: string | null, role: TeamRole) => void;
}) {
  const initialRole: TeamRole = node?.teamRoles[0]?.role ?? 'worker';
  const [selectedRole, setSelectedRole] = useState<TeamRole>(initialRole);

  useEffect(() => {
    setSelectedRole(node?.teamRoles[0]?.role ?? 'worker');
  }, [node?.id, node?.teamRoles]);

  if (!node) return null;

  const currentTeamId = node.teamIds[0] ?? null;

  return (
    <Modal visible transparent animationType="slide" onRequestClose={onClose}>
      <View style={[styles.modalRoot, { backgroundColor: palette.scrim }]}>
        <Pressable style={styles.modalBackdrop} onPress={onClose} accessibilityLabel="チーム選択シートを閉じる" />
        <View style={[styles.sheetContainer, { backgroundColor: palette.surface, borderColor: palette.border }]}>
          <View style={[styles.grabber, { backgroundColor: palette.border }]} />
          <View style={styles.sheetHeader}>
            <View style={styles.sheetTitleWrap}>
              <Text style={[styles.sheetTitle, { color: palette.text }]} numberOfLines={1}>
                {node.name} の所属チーム
              </Text>
              <Text style={[styles.sheetSubtitle, { color: palette.muted }]}>
                入れるチームをタップで選びます
              </Text>
            </View>
            <Pressable
              onPress={onClose}
              accessibilityRole="button"
              accessibilityLabel="閉じる"
              style={[styles.closeIconBtn, { borderColor: palette.border }]}
            >
              <Text style={[styles.closeIconText, { color: palette.text }]}>✕</Text>
            </Pressable>
          </View>

          <ScrollView style={styles.sheetScroll} contentContainerStyle={styles.sheetScrollContent}>
            <View style={styles.sheetSection}>
              <Text style={[styles.sheetSectionLabel, { color: palette.muted }]}>チーム内の役割</Text>
              <View style={styles.rolePickRow}>
                {ASSIGNABLE_ROLES.map((item) => {
                  const active = selectedRole === item.value;
                  return (
                    <Pressable
                      key={item.value}
                      disabled={busy}
                      onPress={() => setSelectedRole(item.value)}
                      accessibilityRole="radio"
                      accessibilityState={{ selected: active }}
                      style={[
                        styles.rolePickChip,
                        {
                          borderColor: active ? palette.primary : palette.border,
                          backgroundColor: active ? palette.primaryBg : palette.bg,
                        },
                      ]}
                    >
                      <Text style={[styles.rolePickText, { color: active ? palette.primary : palette.text }]}>
                        {item.label}
                      </Text>
                    </Pressable>
                  );
                })}
              </View>
            </View>

            <View style={styles.sheetSection}>
              <Text style={[styles.sheetSectionLabel, { color: palette.muted }]}>チームを選択</Text>
              <View style={styles.teamPickGrid}>
                {teams.map((team) => {
                  const isCurrent = currentTeamId === team.id;
                  return (
                    <Pressable
                      key={team.id}
                      disabled={busy}
                      onPress={() => onAssign(node, team.id, selectedRole)}
                      accessibilityRole="button"
                      accessibilityLabel={`${team.name}チームに入れる`}
                      style={({ pressed }) => [
                        styles.teamPickBtn,
                        {
                          borderColor: isCurrent ? palette.primary : palette.border,
                          backgroundColor: isCurrent ? palette.primaryBg : palette.bg,
                          opacity: busy || pressed ? 0.72 : 1,
                        },
                      ]}
                    >
                      <View style={[styles.teamPickDot, { backgroundColor: team.color }]} />
                      <Text
                        style={[
                          styles.teamPickName,
                          { color: isCurrent ? palette.primary : palette.text },
                        ]}
                        numberOfLines={1}
                        ellipsizeMode="tail"
                      >
                        {team.name}
                      </Text>
                    </Pressable>
                  );
                })}
              </View>
            </View>

            <Pressable
              disabled={busy || node.teamIds.length === 0}
              onPress={() => onAssign(node, null, selectedRole)}
              accessibilityRole="button"
              accessibilityLabel="チームから外す（未所属へ）"
              style={({ pressed }) => [
                styles.removeTeamBtn,
                {
                  borderColor: palette.border,
                  backgroundColor: palette.bg,
                  opacity: busy || node.teamIds.length === 0 || pressed ? 0.55 : 1,
                },
              ]}
            >
              <Text style={[styles.removeTeamText, { color: palette.text }]}>
                チームから外す（未所属へ）
              </Text>
            </Pressable>

            {feedback ? (
              <View style={[styles.feedbackBox, { backgroundColor: palette.warnBg, borderColor: palette.warn }]}>
                <Text style={[styles.feedbackText, { color: palette.warn }]}>{feedback}</Text>
              </View>
            ) : null}

            {busy ? (
              <View style={styles.busyRow}>
                <ActivityIndicator size="small" color={palette.primary} />
                <Text style={[styles.helperNote, { color: palette.muted }]}>所属チームを更新しています…</Text>
              </View>
            ) : null}
          </ScrollView>
        </View>
      </View>
    </Modal>
  );
}

/** 新しい Agent を作成するボトムシート */
export function CreateAgentSheet({
  visible,
  name,
  busy,
  message,
  palette,
  onChangeName,
  onCreate,
  onClose,
}: {
  visible: boolean;
  name: string;
  busy: boolean;
  message: string;
  palette: OrgPalette;
  onChangeName: (value: string) => void;
  onCreate: () => void;
  onClose: () => void;
}) {
  if (!visible) return null;

  return (
    <Modal visible transparent animationType="slide" onRequestClose={onClose}>
      <View style={[styles.modalRoot, { backgroundColor: palette.scrim }]}>
        <Pressable style={styles.modalBackdrop} onPress={onClose} accessibilityLabel="作成シートを閉じる" />
        <View style={[styles.sheetContainer, { backgroundColor: palette.surface, borderColor: palette.border }]}>
          <View style={[styles.grabber, { backgroundColor: palette.border }]} />
          <View style={styles.sheetHeader}>
            <View style={styles.sheetTitleWrap}>
              <Text style={[styles.sheetTitle, { color: palette.text }]}>新しい Agent を作る</Text>
              <Text style={[styles.sheetSubtitle, { color: palette.muted }]}>
                作成後に詳細画面で役割・モデルを設定できます
              </Text>
            </View>
            <Pressable
              onPress={onClose}
              accessibilityRole="button"
              accessibilityLabel="閉じる"
              style={[styles.closeIconBtn, { borderColor: palette.border }]}
            >
              <Text style={[styles.closeIconText, { color: palette.text }]}>✕</Text>
            </Pressable>
          </View>

          <View style={styles.createBody}>
            <Text style={[styles.sheetSectionLabel, { color: palette.muted }]}>新しい Agent 名</Text>
            <NativeTextInput
              value={name}
              onChangeText={onChangeName}
              maxLength={160}
              placeholder="例: 企画リサーチ担当"
              placeholderTextColor={palette.muted}
              accessibilityLabel="新しい Agent 名"
              style={[
                styles.createInput,
                {
                  color: palette.text,
                  borderColor: palette.border,
                  backgroundColor: palette.bg,
                },
              ]}
            />
            {message ? (
              <View style={[styles.feedbackBox, { backgroundColor: palette.warnBg, borderColor: palette.warn }]}>
                <Text accessibilityRole="alert" style={[styles.feedbackText, { color: palette.warn }]}>
                  {message}
                </Text>
              </View>
            ) : null}
            <Button
              mode="contained"
              disabled={busy || !name.trim()}
              loading={busy}
              onPress={onCreate}
              style={styles.primarySheetBtn}
            >
              Agent を作成
            </Button>
          </View>
        </View>
      </View>
    </Modal>
  );
}

/** 役割表記ヘルパーの再エクスポート（画面から参照用） */
export { teamRoleLabel };

const styles = StyleSheet.create({
  ownerPickerRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    minWidth: 0,
  },
  ownerPickerLabel: {
    fontSize: 11.5,
    fontWeight: '700',
    flexShrink: 0,
  },
  ownerPickerScroll: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingRight: 4,
  },
  ownerPickerChip: {
    borderWidth: 1,
    borderRadius: 16,
    paddingVertical: 4,
    paddingHorizontal: 10,
    flexShrink: 0,
  },
  ownerPickerChipText: {
    fontSize: 11.5,
    fontWeight: '600',
  },
  legendStrip: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    alignItems: 'center',
    gap: 12,
    paddingHorizontal: 2,
  },
  legendItem: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
  },
  legendSolid: {
    width: 16,
    height: 2,
    borderRadius: 1,
  },
  legendDashed: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 2,
  },
  legendDashSeg: {
    width: 4,
    height: 2,
    borderRadius: 1,
  },
  legendText: {
    fontSize: 11,
  },
  sectionHeader: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 4,
    paddingHorizontal: 2,
    marginTop: 4,
  },
  sectionTitle: {
    fontSize: 11.5,
    fontWeight: '700',
    letterSpacing: 0.4,
    flexShrink: 1,
  },
  sectionNote: {
    fontSize: 11,
    flexShrink: 1,
  },
  branchItem: {
    position: 'relative',
    width: '100%',
    minWidth: 0,
  },
  branchTrunk: {
    position: 'absolute',
    top: 18,
    bottom: -10,
    width: 2,
    opacity: 0.42,
  },
  branchElbow: {
    position: 'absolute',
    top: -10,
    height: 34,
    borderLeftWidth: 2,
    borderBottomWidth: 2,
    borderBottomLeftRadius: 12,
    opacity: 0.75,
  },
  branchContent: {
    flex: 1,
    minWidth: 0,
  },
  ownerSection: {
    alignItems: 'stretch',
    width: '100%',
  },
  ownerPill: {
    alignSelf: 'center',
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    paddingVertical: 7,
    paddingHorizontal: 14,
    borderRadius: 20,
    borderWidth: 1.5,
  },
  ownerDot: {
    width: 8,
    height: 8,
    borderRadius: 4,
  },
  ownerText: {
    fontSize: 13,
    fontWeight: '700',
  },
  ownerConnector: {
    alignItems: 'center',
    marginVertical: 0,
  },
  ownerStem: {
    width: 2,
    height: 10,
  },
  convPill: {
    paddingVertical: 3,
    paddingHorizontal: 10,
    borderRadius: 10,
  },
  convPillText: {
    fontSize: 10.5,
    fontWeight: '600',
  },
  card: {
    borderRadius: 14,
    paddingVertical: 10,
    paddingHorizontal: 12,
    width: '100%',
    minWidth: 0,
  },
  subCard: {
    borderRadius: 10,
    paddingVertical: 8,
    paddingHorizontal: 10,
    width: '100%',
    minWidth: 0,
  },
  cardHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    minWidth: 0,
  },
  statusDot: {
    width: 8,
    height: 8,
    borderRadius: 4,
    flexShrink: 0,
  },
  cardName: {
    fontSize: 14,
    fontWeight: '700',
    flex: 1,
    minWidth: 0,
  },
  subCardName: {
    fontSize: 13,
    fontWeight: '700',
    flex: 1,
    minWidth: 0,
  },
  roleBadge: {
    borderWidth: 1,
    borderRadius: 10,
    paddingVertical: 1,
    paddingHorizontal: 7,
    flexShrink: 0,
    maxWidth: 112,
  },
  roleBadgeText: {
    fontSize: 10.5,
    fontWeight: '600',
  },
  cardSummary: {
    marginTop: 4,
    fontSize: 12,
    lineHeight: 17,
  },
  metaRow: {
    marginTop: 7,
    flexDirection: 'row',
    flexWrap: 'wrap',
    alignItems: 'center',
    gap: 6,
    minWidth: 0,
  },
  metaChip: {
    borderWidth: 1,
    borderRadius: 8,
    paddingVertical: 2,
    paddingHorizontal: 7,
    maxWidth: '100%',
  },
  delegateChip: {
    borderStyle: 'dashed',
    backgroundColor: 'transparent',
  },
  metaChipText: {
    fontSize: 10.5,
    fontWeight: '500',
  },
  teamCard: {
    borderWidth: 1,
    borderLeftWidth: 4,
    borderRadius: 13,
    overflow: 'hidden',
    width: '100%',
    minWidth: 0,
  },
  teamHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 7,
    paddingVertical: 11,
    paddingHorizontal: 11,
    minWidth: 0,
  },
  teamChevron: {
    fontSize: 13,
    width: 14,
    textAlign: 'center',
    flexShrink: 0,
  },
  teamName: {
    fontSize: 14,
    fontWeight: '700',
    flexShrink: 0,
    maxWidth: 120,
  },
  teamLeaderPreview: {
    fontSize: 11.5,
    flex: 1,
    minWidth: 0,
  },
  teamCountBadge: {
    paddingVertical: 2,
    paddingHorizontal: 7,
    borderRadius: 10,
    flexShrink: 0,
  },
  teamCountText: {
    fontSize: 11,
    fontWeight: '600',
  },
  teamBody: {
    borderTopWidth: 1,
    padding: 10,
    gap: 8,
  },
  teamMembersList: {
    gap: 7,
  },
  sharedRefRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 6,
    marginTop: 2,
  },
  sharedRefChip: {
    borderWidth: 1,
    borderStyle: 'dashed',
    borderRadius: 9,
    paddingVertical: 3,
    paddingHorizontal: 8,
    maxWidth: '100%',
  },
  sharedRefText: {
    fontSize: 11,
  },
  emptyTeamText: {
    fontSize: 12,
    paddingVertical: 4,
  },
  modalRoot: {
    flex: 1,
    justifyContent: 'flex-end',
  },
  modalBackdrop: {
    flex: 1,
  },
  sheetContainer: {
    borderTopLeftRadius: 20,
    borderTopRightRadius: 20,
    borderTopWidth: 1,
    maxHeight: '84%',
    paddingTop: 10,
    paddingHorizontal: 16,
    paddingBottom: 20,
  },
  grabber: {
    width: 38,
    height: 4,
    borderRadius: 2,
    alignSelf: 'center',
    marginBottom: 10,
  },
  sheetHeader: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    justifyContent: 'space-between',
    gap: 10,
    marginBottom: 10,
  },
  sheetTitleWrap: {
    flex: 1,
    minWidth: 0,
  },
  sheetTitle: {
    fontSize: 16,
    fontWeight: '700',
  },
  sheetSubtitle: {
    fontSize: 11.5,
    marginTop: 2,
  },
  closeIconBtn: {
    width: 32,
    height: 32,
    borderRadius: 16,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
    flexShrink: 0,
  },
  closeIconText: {
    fontSize: 14,
    fontWeight: '600',
  },
  sheetScroll: {
    flexGrow: 0,
  },
  sheetScrollContent: {
    gap: 12,
    paddingBottom: 10,
  },
  sheetSection: {
    gap: 6,
  },
  sheetSectionLabel: {
    fontSize: 11.5,
    fontWeight: '700',
  },
  sheetBox: {
    borderWidth: 1,
    borderRadius: 10,
    paddingVertical: 9,
    paddingHorizontal: 11,
  },
  sheetBoxText: {
    fontSize: 12.5,
    lineHeight: 18,
  },
  secondaryActionBtn: {
    borderWidth: 1,
    borderRadius: 10,
    paddingVertical: 9,
    paddingHorizontal: 12,
    alignItems: 'center',
  },
  secondaryActionText: {
    fontSize: 12.5,
    fontWeight: '700',
  },
  delegateHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 7,
  },
  delegateChipWrap: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 6,
  },
  delegateTargetPill: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    borderWidth: 1,
    borderStyle: 'dashed',
    borderRadius: 10,
    paddingVertical: 4,
    paddingHorizontal: 8,
    maxWidth: '100%',
  },
  delegateTargetName: {
    fontSize: 12,
    flexShrink: 1,
  },
  removePillBtn: {
    paddingHorizontal: 2,
  },
  removePillText: {
    fontSize: 12,
    fontWeight: '700',
  },
  helperNote: {
    fontSize: 11.5,
    lineHeight: 16,
  },
  delegateEditorBox: {
    gap: 8,
    marginTop: 2,
  },
  candidateListWrap: {
    gap: 6,
  },
  miniSearch: {
    borderWidth: 1,
    borderRadius: 10,
    paddingHorizontal: 10,
    paddingVertical: 7,
    fontSize: 12.5,
  },
  candidateRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
    borderWidth: 1,
    borderRadius: 10,
    paddingVertical: 8,
    paddingHorizontal: 10,
  },
  candidateTextWrap: {
    flex: 1,
    minWidth: 0,
  },
  candidateName: {
    fontSize: 13,
    fontWeight: '600',
  },
  candidateRole: {
    fontSize: 11,
  },
  candidateAction: {
    fontSize: 12,
    fontWeight: '700',
    flexShrink: 0,
  },
  feedbackBox: {
    borderWidth: 1,
    borderRadius: 10,
    paddingVertical: 8,
    paddingHorizontal: 10,
  },
  feedbackText: {
    fontSize: 12,
    fontWeight: '600',
  },
  busyRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  sheetFooter: {
    borderTopWidth: 1,
    paddingTop: 12,
    marginTop: 6,
  },
  primarySheetBtn: {
    borderRadius: 11,
  },
  rolePickRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 6,
  },
  rolePickChip: {
    borderWidth: 1,
    borderRadius: 10,
    paddingVertical: 6,
    paddingHorizontal: 12,
  },
  rolePickText: {
    fontSize: 12.5,
    fontWeight: '600',
  },
  teamPickGrid: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  teamPickBtn: {
    width: '48%',
    borderWidth: 1.5,
    borderRadius: 10,
    paddingVertical: 10,
    paddingHorizontal: 10,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 7,
    minWidth: 0,
  },
  teamPickDot: {
    width: 9,
    height: 9,
    borderRadius: 5,
    flexShrink: 0,
  },
  teamPickName: {
    fontSize: 12.5,
    fontWeight: '600',
    flex: 1,
    minWidth: 0,
  },
  removeTeamBtn: {
    borderWidth: 1,
    borderRadius: 10,
    paddingVertical: 10,
    alignItems: 'center',
  },
  removeTeamText: {
    fontSize: 12.5,
    fontWeight: '600',
  },
  createBody: {
    gap: 10,
    paddingBottom: 6,
  },
  createInput: {
    borderWidth: 1,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10,
    fontSize: 14,
  },
});
