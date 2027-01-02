import React, { useMemo, useRef, useState } from "react";
import {
  Modal,
  Image,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  SectionList,
  StyleSheet,
  View,
  type SectionListData,
  type SectionListRenderItemInfo,
} from "react-native";
import {
  Icon,
  IconButton,
  Text,
  TextInput,
} from "react-native-paper";
import { KeyboardController } from "react-native-keyboard-controller";
import { SafeAreaView } from "react-native-safe-area-context";
import { useProject } from "../contexts/ProjectContext";
import type { Project, Space } from "../types/api";

/** A row rendered by the full-screen scope selector. */
export type ScopeRow =
  | {
      key: "all";
      type: "all";
    }
  | {
      key: string;
      type: "project";
      project: Project;
      space: Space | null;
    };

export type ScopeSection = {
  key: string;
  title: string;
  type: "all" | "space" | "no-space";
  space: Space | null;
  data: ScopeRow[];
};

export type BuildScopeSectionsOptions = {
  spaces: readonly Space[];
  projects: readonly Project[];
  /** Search by project name or by the name of its space. */
  search?: string;
  /** `query` is accepted as a readable alias for callers outside the UI. */
  query?: string;
};

/**
 * Build the virtualized selector sections without any React state.
 *
 * Projects are de-duplicated by id only. In particular, two projects with the
 * same name but different ids remain separate rows. The first occurrence wins
 * when the upstream list contains the same id more than once.
 */
export function buildScopeSections(
  options: BuildScopeSectionsOptions,
): ScopeSection[];
export function buildScopeSections(
  spaces: readonly Space[],
  projects: readonly Project[],
  search?: string,
): ScopeSection[];
export function buildScopeSections(
  optionsOrSpaces: BuildScopeSectionsOptions | readonly Space[],
  projectsArg?: readonly Project[],
  searchArg = "",
): ScopeSection[] {
  const options: BuildScopeSectionsOptions = Array.isArray(optionsOrSpaces)
    ? {
        spaces: optionsOrSpaces,
        projects: projectsArg ?? [],
        search: searchArg,
      }
    : (optionsOrSpaces as BuildScopeSectionsOptions);
  const search = (options.search ?? options.query ?? "").trim().toLocaleLowerCase();

  const spaceById = new Map<string, Space>();
  for (const space of options.spaces) {
    if (!spaceById.has(space.id)) spaceById.set(space.id, space);
  }

  const projectById = new Map<string, Project>();
  for (const project of options.projects) {
    if (project.deleted_at) continue;
    if (!projectById.has(project.id)) projectById.set(project.id, project);
  }

  const projects = [...projectById.values()];
  const matches = (value: string | null | undefined) =>
    !search || (value ?? "").toLocaleLowerCase().includes(search);
  const matchingSpaceIds = new Set(
    [...spaceById.values()]
      .filter((space) => matches(space.name))
      .map((space) => space.id),
  );

  const projectRows = projects
    .map((project) => {
      const space = project.space_id
        ? (spaceById.get(project.space_id) ?? null)
        : null;
      const matchesProject = matches(project.name);
      const matchesSpace = Boolean(space && matchingSpaceIds.has(space.id));
      return { project, space, matchesProject, matchesSpace };
    })
    .filter(({ matchesProject, matchesSpace }) => matchesProject || matchesSpace);

  const sections: ScopeSection[] = [
    {
      key: "all",
      title: "",
      type: "all",
      space: null,
      data: [{ key: "all", type: "all" }],
    },
  ];

  for (const space of spaceById.values()) {
    const data = projectRows
      .filter(({ space: projectSpace }) => projectSpace?.id === space.id)
      .map(({ project }) => ({
        key: `project-${project.id}`,
        type: "project" as const,
        project,
        space,
      }));
    // Keep an empty Space visible so its header can still select the scope.
    // When searching, hide unrelated empty spaces but retain a space-name hit.
    if (data.length === 0 && search && !matches(space.name)) continue;
    sections.push({
      key: `space-${space.id}`,
      title: space.name,
      type: "space",
      space,
      data,
    });
  }

  const ungrouped = projectRows
    .filter(({ space }) => !space)
    .map(({ project }) => ({
      key: `project-${project.id}`,
      type: "project" as const,
      project,
      space: null,
    }));
  if (ungrouped.length > 0) {
    sections.push({
      key: "no-space",
      title: "未所属・ローカル／所属情報未取得",
      type: "no-space",
      space: null,
      data: ungrouped,
    });
  }

  return sections;
}

type ScopeSwitcherProps = {
  label?: string;
  variant?: "button" | "chip" | "inline";
  accessibilityLabel?: string;
  projects?: Project[];
  projectId?: string | null;
  onSelectProject?: (id: string | null) => void | Promise<void>;
  allowAll?: boolean;
  allLabel?: string;
  disabled?: boolean;
  allowSpaceSelection?: boolean;
  /** Compact chat header: display the project name, not its space path. */
  projectNameOnly?: boolean;
  /** Keep chat header labels on one line while retaining the complete accessible name. */
  compact?: boolean;
};

function ScopeIcon({ source, size = 18, color = "#cdd6f4" }: { source: string; size?: number; color?: string }) {
  return typeof Icon === "function"
    ? <Icon source={source} size={size} color={color} />
    : null;
}

export function projectScopeLabel(project: Project, spaces: readonly Space[], projects: readonly Project[] = []): string {
  const space = spaces.find((item) => item.id === project.space_id);
  const parent = space
    ? `スペース: ${space.name}${spaces.some((item) => item.id !== space.id && item.name === space.name) ? ` [${space.id}]` : ""}`
    : project.space_id ? `所属情報未取得 [${project.space_id}]`
      : project.metadata?.local_only ? "ローカル" : "未所属";
  const duplicate = projects.some((item) => item.id !== project.id && item.name === project.name && item.space_id === project.space_id);
  return `${parent} / ${project.name}${duplicate ? ` [${project.id}]` : ""}`;
}

function spaceScopeLabel(space: Space, spaces: readonly Space[]): string {
  return `スペース: ${space.name}${spaces.some((item) => item.id !== space.id && item.name === space.name) ? ` [${space.id}]` : ""} / 全プロジェクト`;
}

export function ScopeSwitcher({
  label,
  variant = "button",
  accessibilityLabel,
  projects: projectsOverride,
  projectId,
  onSelectProject,
  allowAll = true,
  allLabel = "すべてのプロジェクト",
  disabled = false,
  allowSpaceSelection = false,
  projectNameOnly = false,
  compact = false,
}: ScopeSwitcherProps) {
  const {
    spaces,
    projects: contextProjects,
    selectedSpaceId,
    selectedProjectId: contextProjectId,
    selectedSpace,
    scopeHydrated = true,
    setSelectedSpaceId,
    setSelectedProjectId,
    refreshProjects,
  } = useProject();
  const projects = projectsOverride ?? contextProjects;
  const selectedProjectId = onSelectProject ? projectId : contextProjectId;
  const selectedProject = projects.find((project) => project.id === selectedProjectId);
  const [visible, setVisible] = useState(false);
  const [search, setSearch] = useState("");
  const [collapsedSpaces, setCollapsedSpaces] = useState<ReadonlySet<string>>(() => new Set());
  const [saving, setSaving] = useState(false);
  const selectionInFlight = useRef(false);
  const [error, setError] = useState<string | null>(null);

  const isHydrated = onSelectProject ? true : scopeHydrated;
  const unhydratedLabel = "未確定";
  const compactScopeLabel =
    !isHydrated
      ? unhydratedLabel
      : selectedProject?.name ??
        ((!onSelectProject || allowSpaceSelection) ? selectedSpace?.name : undefined) ??
        (selectedProjectId ? "プロジェクト" : allLabel);
  const currentScopeLabel =
    !isHydrated
      ? unhydratedLabel
      : projectNameOnly
      ? compactScopeLabel
      : selectedProject
      ? projectScopeLabel(selectedProject, spaces, projects)
      : selectedProjectId ? `取得できないプロジェクト [${selectedProjectId}]`
      : selectedSpace && (!onSelectProject || allowSpaceSelection)
        ? spaceScopeLabel(selectedSpace, spaces)
        : allLabel;

  const close = () => void select(async () => {});
  const open = () => {
    setError(null);
    setCollapsedSpaces(new Set());
    setVisible(true);
    void refreshProjects();
  };

  const select = async (operation: () => void | Promise<void>) => {
    if (selectionInFlight.current) return;
    selectionInFlight.current = true;
    setSaving(true);
    setError(null);
    try {
      // Keep the native Modal mounted until the IME hide event reaches the
      // root keyboard-aware layout. Removing a focused Modal first can leave
      // the whole app (including its bottom tabs) at the keyboard-open height.
      await KeyboardController.dismiss();
      await operation();
      setVisible(false);
      setSearch("");
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "範囲の変更に失敗しました。再選択して再試行できます。");
    } finally { selectionInFlight.current = false; setSaving(false); }
  };
  const selectProject = (id: string | null) => void select(async () => {
    await (onSelectProject ?? setSelectedProjectId)(id);
    if (onSelectProject && allowSpaceSelection) await setSelectedProjectId(id);
  });
  const selectSpace = (id: string) => void select(async () => {
    if (onSelectProject) await onSelectProject(null);
    await setSelectedSpaceId(id);
  });

  const matchingSections = useMemo(
    () => buildScopeSections({ spaces, projects, search }).filter((section) => allowAll || section.type !== "all"),
    [projects, search, spaces, allowAll],
  );
  const spaceCounts = useMemo(() => new Map(
    buildScopeSections({ spaces, projects }).map((section) => [section.key, section.data.length]),
  ), [spaces, projects]);
  const searching = search.trim().length > 0;
  const sections = useMemo(() => matchingSections.map((section) =>
    section.type === "space" && !searching && collapsedSpaces.has(section.key)
      ? { ...section, data: [] }
      : section,
  ), [matchingSections, searching, collapsedSpaces]);
  const firstSpaceKey = sections.find((section) => section.type === "space")?.key;
  const canSelectSpace = !onSelectProject || allowSpaceSelection;
  const toggleSpace = (key: string) => {
    setCollapsedSpaces((previous) => {
      const next = new Set(previous);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const anchorLabel = label ? `${label}: ${currentScopeLabel}` : currentScopeLabel;
  const anchorAccessibilityLabel = compact
    ? accessibilityLabel
      ? `${accessibilityLabel}。現在は${currentScopeLabel}`
      : `範囲: ${currentScopeLabel}`
    : accessibilityLabel ?? `範囲: ${currentScopeLabel}`;

  const anchor =
    variant === "inline" ? (
      <Pressable
        testID="scope-switcher-inline"
        accessibilityRole="button"
        accessibilityLabel={anchorAccessibilityLabel}
        accessibilityState={{ disabled }}
        disabled={disabled}
        onPress={open}
        style={({ pressed }) => [compact ? styles.inlineCompact : styles.inline, disabled && styles.disabledAnchor, pressed && styles.rowPressed]}
      >
        <Text
          testID="scope-switcher-inline-label"
          style={[compact ? styles.inlineCompactText : styles.inlineText, projectNameOnly && styles.projectName]}
          numberOfLines={compact ? 1 : undefined}
          ellipsizeMode={compact ? "tail" : undefined}
        >
          {currentScopeLabel.replace(/^スペース: /, "")}
        </Text>
        <Text style={[styles.inlineChevron, compact && styles.inlineCompactChevron]} importantForAccessibility="no">⌄</Text>
      </Pressable>
    ) : variant === "chip" ? (
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={accessibilityLabel ?? `範囲: ${currentScopeLabel}`}
        accessibilityState={{ disabled }}
        disabled={disabled}
        onPress={open}
        style={({ pressed }) => [styles.chip, disabled && styles.disabledAnchor, pressed && styles.rowPressed]}
      >
        <ScopeIcon source="tune-variant" />
        <Text style={styles.anchorText}>{anchorLabel}</Text>
      </Pressable>
    ) : (
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={accessibilityLabel ?? `範囲: ${currentScopeLabel}`}
        accessibilityState={{ disabled }}
        disabled={disabled}
        onPress={open}
        style={({ pressed }) => [styles.button, disabled && styles.disabledAnchor, pressed && styles.rowPressed]}
      >
        <ScopeIcon source="target" />
        <Text style={styles.anchorText}>{anchorLabel}</Text>
      </Pressable>
    );

  const selectionCheck = (selected: boolean) => selected ? (
    <View style={styles.checkCircle} importantForAccessibility="no-hide-descendants">
      <ScopeIcon source="check" size={17} color="#ffffff" />
    </View>
  ) : null;

  const renderItem = ({ item, index, section }: SectionListRenderItemInfo<ScopeRow, ScopeSection>) => {
    if (item.type === "all") {
      const selected = !selectedProjectId && ((Boolean(onSelectProject) && !allowSpaceSelection) || !selectedSpaceId);
      return (
        <Pressable
          accessibilityRole="button"
          accessibilityState={{ selected }}
          accessibilityLabel={allLabel}
          disabled={saving}
          onPress={() => selectProject(null)}
          style={({ pressed }) => [styles.allCard, selected && styles.allSelected, pressed && styles.rowPressed]}
        >
          <View style={styles.allIcon}><ScopeIcon source="layers-triple-outline" size={26} color="#c4b5fd" /></View>
          <View style={styles.rowText}>
            <Text style={styles.allTitle}>{allLabel}</Text>
            <Text style={styles.rowSecondary}>{canSelectSpace ? "すべてのスペース・プロジェクトを表示" : "プロジェクトの絞り込みを解除"}</Text>
          </View>
          {selectionCheck(selected)}
        </Pressable>
      );
    }

    const selected = item.project.id === selectedProjectId;
    const nested = section.type === "space";
    const last = index === section.data.length - 1;
    const path = projectScopeLabel(item.project, spaces, projects);
    const duplicate = projects.some((project) => project.id !== item.project.id &&
      project.name === item.project.name && project.space_id === item.project.space_id);
    const secondary = nested
      ? `プロジェクト・スペース: ${item.space?.name}${duplicate ? ` [${item.project.id}]` : ""}`
      : path;
    return (
      <View style={styles.cardBody}>
        {nested ? (
          <View style={styles.treeGutter} importantForAccessibility="no-hide-descendants">
            <View style={[styles.treeVertical, last && styles.treeVerticalLast]} />
            <View style={styles.treeBranch} />
          </View>
        ) : null}
        <Pressable
          accessibilityRole="button"
          accessibilityState={{ selected }}
          accessibilityLabel={`${path}を選択`}
          disabled={saving}
          onPress={() => selectProject(item.project.id)}
          style={({ pressed }) => [styles.projectRow, !nested && styles.ungroupedRow,
            !last && styles.projectDivider, selected && styles.projectSelected, pressed && styles.rowPressed]}
        >
          <View style={styles.projectIcon}><ScopeIcon source="code-tags" size={20} color="#d4cbff" /></View>
          <View style={styles.rowText}>
            <Text style={styles.rowTitle}>{item.project.name}</Text>
            <Text style={styles.rowSecondary}>{secondary}</Text>
          </View>
          {selectionCheck(selected)}
        </Pressable>
      </View>
    );
  };

  const renderSectionHeader = ({ section }: {
    section: SectionListData<ScopeRow, ScopeSection>;
  }) => {
    if (section.type === "all") return null;
    if (section.type === "no-space") {
      return (
        <View style={styles.groupHeader}>
          <View style={styles.spaceIcon}><ScopeIcon source="folder-outline" size={22} color="#c4b5fd" /></View>
          <View style={styles.rowText}><Text style={styles.spaceTitle}>{section.title}</Text></View>
        </View>
      );
    }
    const space = section.space!;
    const selected = canSelectSpace && !selectedProjectId && selectedSpaceId === space.id;
    const expanded = searching || !collapsedSpaces.has(section.key);
    const count = spaceCounts.get(section.key) ?? section.data.length;
    const displayCount = searching && section.data.length !== count ? `${section.data.length}/${count}` : String(count);
    const name = spaces.some((item) => item.id !== space.id && item.name === space.name) ? `${space.name} [${space.id}]` : space.name;
    const headerContent = (
      <>
        <View style={styles.spaceIcon}><ScopeIcon source="folder-outline" size={24} color="#c4b5fd" /></View>
        <View style={styles.rowText}>
          <View style={styles.spaceNameLine}>
            <Text style={styles.spaceTitle}>{name}</Text>
            <Text style={styles.countPill}>{displayCount} 件</Text>
          </View>
          <Text style={styles.rowSecondary}>{canSelectSpace ? "このスペース内の全プロジェクト" : "このスペース内のプロジェクト"}</Text>
        </View>
        {selectionCheck(selected)}
      </>
    );
    return (
      <>
        {section.key === firstSpaceKey ? (
          <View style={styles.spacesHeading}>
            <View style={styles.spacesHeadingTitle}>
              <ScopeIcon source="folder-outline" size={23} color="#a78bfa" />
              <Text style={styles.spacesTitle}>スペース</Text>
            </View>
            <Text style={styles.spacesHint}>スペースには複数のプロジェクトが含まれます</Text>
          </View>
        ) : null}
        <View style={[styles.groupHeader, selected && styles.groupSelected]}>
          {canSelectSpace ? (
            <Pressable
              accessibilityRole="button"
              accessibilityState={{ selected }}
              accessibilityLabel={`${spaceScopeLabel(space, spaces)}を選択`}
              disabled={saving}
              onPress={() => selectSpace(space.id)}
              style={({ pressed }) => [styles.spaceSelect, pressed && styles.rowPressed]}
            >{headerContent}</Pressable>
          ) : (
            <View style={styles.spaceSelect}>{headerContent}</View>
          )}
          {count > 0 ? (
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`${name}のプロジェクトを${expanded ? "折りたたむ" : "展開"}`}
              accessibilityState={{ expanded, disabled: searching || saving }}
              disabled={searching || saving}
              onPress={() => toggleSpace(section.key)}
              style={({ pressed }) => [styles.expandButton, searching && styles.disabledAnchor, pressed && styles.rowPressed]}
            >
              <ScopeIcon source={expanded ? "chevron-up" : "chevron-down"} size={24} color="#e0def4" />
            </Pressable>
          ) : null}
        </View>
      </>
    );
  };

  const renderSectionFooter = ({ section }: {
    section: SectionListData<ScopeRow, ScopeSection>;
  }) => section.type === "all" ? null : <View style={styles.cardFooter} />;

  return (
    <>
      {anchor}
      <Modal
        visible={visible}
        animationType="slide"
        presentationStyle="fullScreen"
        onRequestClose={close}
      >
        <SafeAreaView style={styles.modal} edges={["top", "bottom"]}>
          <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === "ios" ? "padding" : "height"}>
          <View style={styles.brandHeader}>
            <View style={styles.brand}>
              <Image source={require("../../assets/icon.png")} style={styles.brandIcon} accessibilityIgnoresInvertColors />
              <Text style={styles.brandName}>AoiTalk</Text>
            </View>
            <IconButton
              icon="close"
              accessibilityLabel="閉じる"
              onPress={close}
              iconColor="#e0def4"
            />
          </View>
          <Text variant="headlineMedium" style={styles.modalTitle}>表示範囲</Text>
          <View style={styles.currentScope}>
            <Text style={styles.currentCaption}>現在:</Text>
            <Text style={styles.currentPill}>{currentScopeLabel}</Text>
          </View>
          {error ? <Text accessibilityRole="alert" style={styles.errorText}>{error}</Text> : null}
          <TextInput
            value={search}
            onChangeText={setSearch}
            mode="outlined"
            dense
            placeholder="プロジェクト・スペースを検索"
            accessibilityLabel="プロジェクト・スペースを検索"
            style={styles.searchInput}
            outlineStyle={styles.searchOutline}
            outlineColor="#51516c"
            activeOutlineColor="#a78bfa"
            textColor="#f0effa"
            placeholderTextColor="#a9abc2"
            left={<TextInput.Icon icon="magnify" color="#b8b6d0" />}
            right={search ? <TextInput.Icon icon="close-circle-outline" accessibilityLabel="検索をクリア" onPress={() => setSearch("")} /> : undefined}
          />
          <SectionList
            style={{ flex: 1 }}
            sections={sections}
            keyExtractor={(item) => item.key}
            renderItem={renderItem}
            renderSectionHeader={renderSectionHeader}
            renderSectionFooter={renderSectionFooter}
            stickySectionHeadersEnabled={false}
            keyboardShouldPersistTaps="handled"
            contentContainerStyle={styles.listContent}
            ListEmptyComponent={
              <Text style={styles.emptyText}>該当する範囲がありません</Text>
            }
          />
          </KeyboardAvoidingView>
        </SafeAreaView>
      </Modal>
    </>
  );
}

const styles = StyleSheet.create({
  inline: { width: "100%", flex: 1, minWidth: 0, minHeight: 44, flexDirection: "row", alignItems: "center", paddingLeft: 6, paddingRight: 2 },
  inlineText: { flex: 1, minWidth: 0, flexShrink: 1, color: "#cdd6f4", fontSize: 12, paddingVertical: 6 },
  inlineCompact: { maxWidth: "100%", minWidth: 0, minHeight: 44, flexShrink: 1, alignSelf: "flex-start", flexDirection: "row", alignItems: "center", paddingLeft: 4, paddingRight: 0 },
  inlineCompactText: { minWidth: 0, flexShrink: 1, color: "#cdd6f4", fontSize: 12, paddingVertical: 6 },
  inlineCompactChevron: { marginLeft: 1 },
  projectName: { fontSize: 13, fontWeight: "600" },
  inlineChevron: { color: "#a6adc8", fontSize: 16, marginLeft: 2, flexShrink: 0 },
  disabledAnchor: { opacity: 0.5 },
  chip: { backgroundColor: "#313244", maxWidth: "100%", minWidth: 0, minHeight: 44, flexShrink: 1, flexDirection: "row", alignItems: "flex-start", borderRadius: 16, paddingHorizontal: 12, paddingVertical: 8 },
  button: { borderColor: "#45475a", borderWidth: 1, borderRadius: 4, maxWidth: "100%", minWidth: 0, minHeight: 44, flexShrink: 1, flexDirection: "row", alignItems: "flex-start", paddingHorizontal: 12, paddingVertical: 8 },
  anchorText: { flex: 1, minWidth: 0, flexShrink: 1, color: "#cdd6f4", fontSize: 14, paddingVertical: 2 },
  modal: { flex: 1, backgroundColor: "#10101e" },
  brandHeader: { minHeight: 48, flexDirection: "row", alignItems: "center", justifyContent: "space-between", paddingLeft: 18, paddingRight: 4 },
  brand: { flexDirection: "row", alignItems: "center", gap: 9 },
  brandIcon: { width: 26, height: 26, borderRadius: 7 },
  brandName: { color: "#f4f2fd", fontSize: 16, fontWeight: "700" },
  modalTitle: { color: "#f4f2fd", fontSize: 27, fontWeight: "700", marginHorizontal: 18, marginBottom: 7 },
  currentScope: { flexDirection: "row", alignItems: "flex-start", gap: 7, marginHorizontal: 18, marginBottom: 12 },
  currentCaption: { color: "#b9b8ce", fontSize: 14, paddingTop: 3 },
  currentPill: { color: "#e7e2ff", backgroundColor: "#34314f", borderRadius: 12, paddingHorizontal: 10, paddingVertical: 3, flexShrink: 1, fontSize: 13, fontWeight: "600" },
  errorText: { color: "#fca5a5", marginHorizontal: 18, marginBottom: 8 },
  searchInput: { marginHorizontal: 13, marginBottom: 12, backgroundColor: "#1c1c30" },
  searchOutline: { borderRadius: 10 },
  listContent: { paddingHorizontal: 13, paddingBottom: 24 },
  allCard: { minHeight: 66, flexDirection: "row", alignItems: "center", gap: 12, paddingHorizontal: 13, paddingVertical: 7, borderWidth: 1, borderColor: "#35354e", borderRadius: 12, backgroundColor: "#1a1a2d", marginBottom: 10 },
  allSelected: { borderColor: "#a78bfa", borderWidth: 1.5, backgroundColor: "#282348" },
  allIcon: { width: 34, alignItems: "center" },
  allTitle: { color: "#f4f2fd", fontSize: 17, fontWeight: "700" },
  spacesHeading: { flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: 8, marginTop: 9, marginBottom: 10, paddingHorizontal: 4 },
  spacesHeadingTitle: { flexDirection: "row", alignItems: "center", gap: 7 },
  spacesTitle: { color: "#f1effb", fontSize: 18, fontWeight: "700" },
  spacesHint: { color: "#a7a7c0", fontSize: 11, flex: 1, minWidth: 130 },
  groupHeader: { minHeight: 65, flexDirection: "row", alignItems: "center", gap: 8, marginTop: 8, paddingHorizontal: 10, paddingVertical: 8, borderTopLeftRadius: 13, borderTopRightRadius: 13, borderWidth: 1, borderColor: "#37374f", backgroundColor: "#222238" },
  groupSelected: { backgroundColor: "#2d274d", borderColor: "#a78bfa" },
  spaceSelect: { flex: 1, minHeight: 48, minWidth: 0, flexDirection: "row", alignItems: "center", gap: 9 },
  spaceIcon: { width: 40, height: 40, borderRadius: 10, alignItems: "center", justifyContent: "center", backgroundColor: "#45406f" },
  spaceNameLine: { flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: 5 },
  spaceTitle: { color: "#f1effb", fontSize: 16, fontWeight: "700", flexShrink: 1 },
  countPill: { color: "#e0d9ff", fontSize: 11, fontWeight: "600", backgroundColor: "#454069", borderRadius: 10, paddingHorizontal: 7, paddingVertical: 2 },
  expandButton: { width: 44, minHeight: 44, alignItems: "center", justifyContent: "center" },
  cardBody: { flexDirection: "row", backgroundColor: "#19192a", borderLeftWidth: 1, borderRightWidth: 1, borderColor: "#37374f", paddingRight: 10 },
  treeGutter: { width: 30, alignSelf: "stretch" },
  treeVertical: { position: "absolute", left: 14, top: 0, bottom: 0, width: 1, backgroundColor: "#626183" },
  treeVerticalLast: { bottom: "50%" },
  treeBranch: { position: "absolute", top: "50%", left: 14, width: 12, height: 1, backgroundColor: "#626183" },
  projectRow: { flex: 1, minWidth: 0, minHeight: 52, flexDirection: "row", alignItems: "center", gap: 10, paddingVertical: 7, paddingHorizontal: 3 },
  ungroupedRow: { marginLeft: 10 },
  projectDivider: { borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: "#39394e" },
  projectSelected: { backgroundColor: "#30284e", borderRadius: 7 },
  projectIcon: { width: 32, height: 32, borderRadius: 8, alignItems: "center", justifyContent: "center", backgroundColor: "#37345c" },
  cardFooter: { height: 8, borderBottomLeftRadius: 13, borderBottomRightRadius: 13, borderLeftWidth: 1, borderRightWidth: 1, borderBottomWidth: 1, borderColor: "#37374f", backgroundColor: "#19192a", marginBottom: 8 },
  rowPressed: { opacity: 0.72 },
  rowText: { flex: 1, minWidth: 0, paddingVertical: 2 },
  rowTitle: { color: "#f0eefb", fontSize: 14, fontWeight: "600" },
  rowSecondary: { color: "#aaaac1", fontSize: 11, marginTop: 2 },
  checkCircle: { width: 25, height: 25, borderRadius: 13, backgroundColor: "#8b5cf6", alignItems: "center", justifyContent: "center", flexShrink: 0 },
  emptyText: { color: "#9399b2", textAlign: "center", paddingTop: 32 },
});
