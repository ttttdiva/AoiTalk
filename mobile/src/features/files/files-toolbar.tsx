import React, { useEffect, useRef, useState, type ReactNode } from "react";
import { BackHandler, I18nManager, Pressable, ScrollView, StyleSheet, useWindowDimensions, View } from "react-native";
import { IconButton, Menu, Portal, Surface, Text } from "react-native-paper";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import type { ViewMode } from "./file-browser-model";

export type FilesToolbarAction = {
  id: string;
  icon: string;
  title: string;
  disabled?: boolean;
  onPress: () => void;
};

type FilesToolbarProps = {
  path: string;
  canGoBack: boolean;
  canGoUp: boolean;
  canGoHome: boolean;
  onBack: () => void;
  onUp: () => void;
  onHome: () => void;
  onOpenPath: () => void;
  onCopyPath: () => void;
  viewMode: ViewMode;
  onToggleView: () => void;
  createAction: ReactNode;
  actions: readonly FilesToolbarAction[];
};

export function FilesToolbar({
  path, canGoBack, canGoUp, canGoHome, onBack, onUp, onHome,
  onOpenPath, onCopyPath, viewMode, onToggleView, createAction, actions,
}: FilesToolbarProps) {
  const insets = useSafeAreaInsets();
  const { width, height } = useWindowDimensions();
  const anchorRef = useRef<View>(null);
  const [toolbarWidth, setToolbarWidth] = useState(width);
  const [anchorBottom, setAnchorBottom] = useState<number | null>(null);
  const [portalSize, setPortalSize] = useState<{ width: number; height: number } | null>(null);
  const moreVisible = anchorBottom !== null;
  const dismissMenu = () => setAnchorBottom(null);
  useEffect(dismissMenu, [path, width, height]);
  useEffect(() => {
    if (!moreVisible) return;
    const listener = BackHandler.addEventListener("hardwareBackPress", () => {
      dismissMenu();
      return true;
    });
    return () => listener.remove();
  }, [moreVisible]);
  const viewportWidth = Math.min(portalSize?.width ?? width, width);
  const viewportHeight = Math.min(portalSize?.height ?? height, height);
  const menuWidth = Math.min(296, Math.max(0, viewportWidth - insets.left - insets.right - 16));
  const menuHeight = Math.min(actions.length * 48 + 16, Math.max(0, viewportHeight - insets.top - insets.bottom - 16));
  const menuTop = Math.max(insets.top + 8, Math.min(
    anchorBottom ?? insets.top, viewportHeight - insets.bottom - 8 - menuHeight,
  ));
  const toolbarInsets = { paddingLeft: insets.left + 4, paddingRight: insets.right + 4 };
  const control = [styles.control, {
    width: Math.min(40, Math.max(0, toolbarWidth - toolbarInsets.paddingLeft - toolbarInsets.paddingRight) / 6),
  }];

  return (
    <View
      style={styles.container}
      testID="files-primary-toolbar"
      onLayout={({ nativeEvent }) => setToolbarWidth(nativeEvent.layout.width)}
    >
      <View style={[styles.controlsRow, toolbarInsets]}>
        <IconButton
          icon="arrow-left"
          iconColor="#cdd6f4"
          size={22}
          style={control}
          hitSlop={4}
          disabled={!canGoBack}
          onPress={onBack}
          accessibilityLabel="前のフォルダーへ戻る"
          testID="files-back"
        />
        <IconButton
          icon="arrow-up"
          iconColor="#cdd6f4"
          size={22}
          style={control}
          hitSlop={4}
          disabled={!canGoUp}
          onPress={onUp}
          accessibilityLabel="上のフォルダーへ"
          testID="files-up"
        />
        <IconButton
          icon="home-outline"
          iconColor="#cdd6f4"
          size={22}
          style={control}
          hitSlop={4}
          disabled={!canGoHome}
          onPress={onHome}
          accessibilityLabel="現在の領域のホームへ"
          testID="files-home"
        />
        <View style={control} testID="files-primary-create">
          {createAction}
        </View>
        <View style={styles.spacer} />
        <IconButton
          icon={viewMode === "grid" ? "format-list-bulleted" : "view-grid-outline"}
          iconColor="#cdd6f4"
          size={22}
          style={control}
          hitSlop={4}
          onPress={onToggleView}
          accessibilityLabel={viewMode === "grid" ? "リスト表示" : "グリッド表示"}
          testID="files-view-toggle"
        />
        <View ref={anchorRef} collapsable={false}>
          <IconButton
            icon="dots-vertical"
            iconColor="#cdd6f4"
            size={22}
            style={control}
            hitSlop={4}
            onPress={() => {
              setPortalSize(null);
              setAnchorBottom(insets.top + 80);
              anchorRef.current?.measureInWindow((_x, y, _width, buttonHeight) => {
                if (buttonHeight > 0) setAnchorBottom((open) => open === null ? null : y + buttonHeight);
              });
            }}
            accessibilityLabel="その他のファイル操作"
            accessibilityState={{ expanded: moreVisible }}
            testID="files-more"
          />
        </View>
      </View>
      {moreVisible ? (
        <Portal>
          <View
            style={StyleSheet.absoluteFill}
            accessibilityViewIsModal
            onAccessibilityEscape={dismissMenu}
            onLayout={({ nativeEvent }) => setPortalSize(nativeEvent.layout)}
          >
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="その他のファイル操作を閉じる"
              style={StyleSheet.absoluteFill}
              onPress={dismissMenu}
            />
            <Surface
              testID="files-overflow-menu"
              elevation={2}
              style={[styles.menu, {
                top: menuTop,
                end: (I18nManager.isRTL ? insets.left : insets.right) + 8,
                width: menuWidth,
                height: menuHeight,
              }]}
            >
              <ScrollView keyboardShouldPersistTaps="handled" contentContainerStyle={styles.menuItems}>
                {actions.map((action) => (
                  <Menu.Item
                    key={action.id}
                    leadingIcon={action.icon}
                    title={action.title}
                    accessibilityLabel={action.title}
                    testID={action.id}
                    disabled={action.disabled}
                    style={styles.menuItem}
                    contentStyle={styles.menuItemContent}
                    onPress={() => {
                      dismissMenu();
                      action.onPress();
                    }}
                  />
                ))}
              </ScrollView>
            </Surface>
          </View>
        </Portal>
      ) : null}
      <View style={[styles.pathRow, toolbarInsets]}>
        <Pressable
          style={styles.path}
          onPress={onOpenPath}
          accessibilityRole="button"
          accessibilityLabel={`現在のパス: ${path}`}
          accessibilityHint="フォルダーパスを入力して移動します"
          testID="files-path"
        >
          <Text style={styles.pathText}>{path}</Text>
        </Pressable>
        <IconButton
          icon="content-copy"
          size={18}
          iconColor="#a6adc8"
          style={styles.control}
          onPress={onCopyPath}
          accessibilityLabel="現在のパスをコピー"
          testID="files-copy-path"
        />
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    backgroundColor: "#181825",
  },
  controlsRow: {
    flexDirection: "row",
    alignItems: "center",
    minHeight: 40,
  },
  control: { width: 40, height: 40, margin: 0, flexShrink: 0 },
  spacer: { flex: 1 },
  menu: { position: "absolute", borderRadius: 8 },
  menuItems: { paddingVertical: 8 },
  menuItem: { width: "100%", minWidth: 0, maxWidth: "100%" },
  menuItemContent: { flex: 1, minWidth: 0, maxWidth: "100%" },
  pathRow: { flexDirection: "row", alignItems: "center" },
  path: {
    flex: 1,
    minWidth: 0,
    minHeight: 28,
    justifyContent: "center",
    paddingHorizontal: 12,
    paddingTop: 0,
    paddingBottom: 6,
  },
  pathText: { color: "#a6adc8", fontSize: 12, flexShrink: 1 },
});
