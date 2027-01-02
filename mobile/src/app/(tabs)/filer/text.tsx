import { workspacePalette } from "../../../components/workspace-palette";
import React, {
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import {
  ActivityIndicator,
  Platform,
  StyleSheet,
  View,
} from "react-native";
import { Button, Text } from "react-native-paper";
import { useLocalSearchParams, useNavigation, useRouter } from "expo-router";
import { usePreventRemove } from "@react-navigation/native";
import { ThemedTextInput } from "../../../components/themed-text-input";
import { ScreenHeader } from "../../../components/screen-header";
import { useAuth } from "../../../contexts/AuthContext";
import { useProject } from "../../../contexts/ProjectContext";
import { SOURCE_LABELS } from "../../../features/files/file-browser-model";
import { parseFilesTextEditorParams } from "../../../features/files/files-text-editor-route";
import {
  filesApi,
  isProjectFilesNamespacePath,
  parseProjectFilesPath,
} from "../../../lib/files-api";
import { goBackOrReplace } from "../../../lib/navigation";
import { getProjectCapabilities } from "../../../lib/project-api";
import { useNetworkStore } from "../../../stores/network";

const OFFLINE_READ_ERROR = "オフラインのためファイルを読み込めません。";

export default function FilesTextEditorScreen() {
  const router = useRouter();
  const navigation = useNavigation();
  const { isAuthenticated, user } = useAuth();
  const { projects } = useProject();
  const networkConnected = useNetworkStore(
    (state) => state.connected !== false,
  );
  // A failed background probe is not a verdict on this explicit save.
  // Mobile/Gateway routing can recover before the next probe.
  const networkConnectedRef = useRef(networkConnected);
  networkConnectedRef.current = networkConnected;
  const rawParams = useLocalSearchParams<{
    source?: string;
    path?: string;
    name?: string;
  }>();
  const identity = parseFilesTextEditorParams(rawParams);
  const projectPath =
    identity?.source === "server" ? parseProjectFilesPath(identity.path) : null;
  const usesProjectNamespace =
    identity?.source === "server" && isProjectFilesNamespacePath(identity.path);
  const project = projectPath
    ? projects.find(
        (candidate) =>
          candidate.id.toLowerCase() === projectPath.projectId.toLowerCase(),
      ) ?? null
    : null;
  const projectCanWrite = Boolean(
    projectPath?.relativePath &&
      project &&
      getProjectCapabilities(project, user).canWrite,
  );
  const canUseServerSave =
    identity?.source !== "server" ||
    (isAuthenticated &&
      networkConnected &&
      (!usesProjectNamespace || projectCanWrite));

  const [sessionKey, setSessionKey] = useState(0);
  const [initialContent, setInitialContent] = useState("");
  const [loading, setLoading] = useState(Boolean(identity));
  const [readError, setReadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [reloadNonce, setReloadNonce] = useState(0);
  const savingRef = useRef(false);
  const saveGenerationRef = useRef(0);
  const contentRef = useRef("");
  const savedContentRef = useRef("");
  const mountedRef = useRef(true);
  const navigationRequestedRef = useRef(false);
  const nativeReplayRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const leaveEditor = useCallback(() => {
    // Native-stack transitions can leave this screen mounted briefly.  Make
    // back idempotent and invalidate an in-flight save so it cannot request a
    // second transition after a manual back.
    if (navigationRequestedRef.current) return;
    navigationRequestedRef.current = true;
    saveGenerationRef.current += 1;
    goBackOrReplace(router, "/(tabs)/filer");
  }, [router]);

  useEffect(() => {
    navigationRequestedRef.current = false;
    nativeReplayRef.current = false;
    // Invalidate any in-flight save before handling a new set of route
    // parameters, including an invalid route.  Otherwise a save started for
    // the previous file could resolve after the route changes and navigate
    // away from the replacement editor.
    saveGenerationRef.current += 1;

    if (!identity) {
      setLoading(false);
      setReadError("ファイル情報が不正です。");
      return;
    }

    let cancelled = false;
    const { source, path } = identity;

    // Do not start a server request without a physical network path.  Local
    // files remain available regardless of NetInfo state.
    savingRef.current = false;
    setSaving(false);
    setDirty(false);
    setReadError(null);
    setSaveError(null);
    setInitialContent("");
    contentRef.current = "";
    savedContentRef.current = "";
    setSessionKey((key) => key + 1);

    if (source === "server" && !networkConnectedRef.current) {
      setLoading(false);
      setReadError(OFFLINE_READ_ERROR);
      return () => {
        cancelled = true;
      };
    }

    setLoading(true);

    void filesApi
      .readText(source, path)
      .then((text) => {
        if (cancelled || !mountedRef.current) return;
        setInitialContent(text);
        contentRef.current = text;
        savedContentRef.current = text;
      })
      .catch((error) => {
        if (cancelled || !mountedRef.current) return;
        setReadError(
          error instanceof Error
            ? error.message
            : "テキスト読み込みに失敗しました。",
        );
      })
      .finally(() => {
        if (!cancelled && mountedRef.current) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [identity?.source, identity?.path, reloadNonce]);

  // Reconnect can retry an editor that never loaded. Do not remount a loaded
  // editor or discard its dirty text on cellular network state changes.
  useEffect(() => {
    if (networkConnected && readError === OFFLINE_READ_ERROR) {
      setReloadNonce((n) => n + 1);
    }
  }, [networkConnected, readError]);

  const handleSave = useCallback(async (onSaved: () => void = leaveEditor) => {
    if (
      !identity ||
      loading ||
      savingRef.current ||
      readError ||
      !canUseServerSave
    ) {
      return;
    }

    const saveGeneration = saveGenerationRef.current;
    const { source, path } = identity;
    let content = contentRef.current;

    savingRef.current = true;
    setSaving(true);
    setSaveError(null);
    let saveSucceeded = false;
    try {
      await filesApi.saveText(source, path, content);
      // A final native input event can arrive after the back/save press.
      // Never close the local editor with newer, unpersisted text.
      while (
        source === "local" &&
        mountedRef.current &&
        saveGenerationRef.current === saveGeneration &&
        contentRef.current !== content
      ) {
        content = contentRef.current;
        await filesApi.saveText(source, path, content);
      }
      if (mountedRef.current && saveGenerationRef.current === saveGeneration) {
        savedContentRef.current = content;
        setDirty(contentRef.current !== content);
      }
      saveSucceeded = true;
    } catch (error) {
      if (
        mountedRef.current &&
        saveGenerationRef.current === saveGeneration
      ) {
        setSaveError(
          error instanceof Error ? error.message : "保存に失敗しました。",
        );
      }
    } finally {
      if (
        mountedRef.current &&
        saveGenerationRef.current === saveGeneration
      ) {
        savingRef.current = false;
        setSaving(false);
      }
    }

    // Navigation is deliberately sequenced after the awaited save.  Keep the
    // generation/mounted guards so a stale request cannot close a replacement
    // editor, and failed saves remain on this screen for retry.
    if (
      saveSucceeded &&
      mountedRef.current &&
      saveGenerationRef.current === saveGeneration
    ) {
      onSaved();
    }
  }, [canUseServerSave, leaveEditor, identity, loading, readError]);

  const handleBack = useCallback(() => {
    if (navigationRequestedRef.current) return;
    if (identity?.source === "local") {
      if (savingRef.current) return;
      if (contentRef.current !== savedContentRef.current) {
        void handleSave();
        return;
      }
    }
    leaveEditor();
  }, [handleSave, identity?.source, leaveEditor]);

  // Arm before the first keystroke: Android's system Back or a native-stack
  // gesture can bypass the header and arrive in the same batch as input.
  usePreventRemove(identity?.source === "local" && !loading && !readError, ({ data }) => {
    if (savingRef.current || nativeReplayRef.current) return;
    const replay = () => {
      nativeReplayRef.current = true;
      navigationRequestedRef.current = true;
      saveGenerationRef.current += 1;
      navigation.dispatch(data.action);
    };
    if (contentRef.current !== savedContentRef.current) {
      void handleSave(replay);
    } else {
      replay();
    }
  });

  const handleRetryRead = useCallback(() => {
    if (!identity) return;
    setReloadNonce((n) => n + 1);
  }, [identity]);

  const title = identity?.name ?? "Editor";
  const subtitle = identity ? SOURCE_LABELS[identity.source] : undefined;
  const canSave =
    Boolean(identity) &&
    !loading &&
    !readError &&
    !saving &&
    canUseServerSave;

  return (
    <View style={styles.container}>
      <ScreenHeader
        title={title}
        subtitle={subtitle}
        onBack={handleBack}
        right={
          <Button
            mode="text"
            textColor="#7c3aed"
            disabled={!canSave}
            loading={saving}
            onPress={() => void handleSave()}
            accessibilityLabel="保存"
            contentStyle={styles.headerButtonContent}
          >
            保存
          </Button>
        }
      />

      {loading ? (
        <View style={styles.centered}>
          <ActivityIndicator size="small" color="#7c3aed" />
        </View>
      ) : readError ? (
        <View style={styles.centered}>
          <Text style={styles.errorText}>{readError}</Text>
          {identity ? (
            <Button
              mode="outlined"
              textColor={workspacePalette.text}
              onPress={handleRetryRead}
              style={styles.retryButton}
            >
              再試行
            </Button>
          ) : null}
        </View>
      ) : (
        <View style={styles.editorArea}>
          {saveError ? (
            <Text accessibilityRole="alert" style={styles.saveErrorText}>{saveError}</Text>
          ) : null}
          {(dirty || saving) ? (
            <Text style={styles.saveStatusText} accessibilityLiveRegion="polite">
              {saving
                ? identity?.source === "local"
                  ? "端末に保存・確認中…"
                  : "サーバーに保存・確認中…"
                : identity?.source === "local"
                  ? "未保存の変更があります。戻ると端末に保存します。"
                  : !networkConnected
                    ? "未保存（オフライン）。接続後に保存してください。"
                    : "未保存の変更があります"}
            </Text>
          ) : null}
          <ThemedTextInput
            key={`editor-${sessionKey}`}
            mode="flat"
            multiline
            defaultValue={initialContent}
            cursorColor="#ffffff"
            onChangeText={(text) => {
              contentRef.current = text;
              setDirty(text !== savedContentRef.current);
            }}
            editable={!saving}
            style={styles.editorInput}
            contentStyle={styles.editorInputContent}
            underlineColor="transparent"
            activeUnderlineColor="transparent"
            textColor={workspacePalette.text}
            autoCorrect={false}
            autoCapitalize="none"
            textAlignVertical={Platform.OS === "android" ? "top" : undefined}
          />
        </View>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: workspacePalette.background,
  },
  centered: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
    padding: 16,
    gap: 12,
  },
  errorText: {
    color: "#f38ba8",
    fontSize: 15,
    textAlign: "center",
    lineHeight: 22,
  },
  editorArea: {
    flex: 1,
    padding: 12,
  },
  saveErrorText: {
    color: "#f38ba8",
    fontSize: 14,
    marginBottom: 8,
    lineHeight: 20,
  },
  saveStatusText: { color: workspacePalette.text, fontSize: 13, marginBottom: 8 },
  retryButton: {
    borderColor: workspacePalette.border,
  },
  headerButtonContent: {
    minHeight: 44,
    paddingHorizontal: 8,
  },
  editorInput: {
    flex: 1,
    backgroundColor: workspacePalette.surface,
    fontSize: 16,
    lineHeight: 24,
  },
  editorInputContent: {
    paddingHorizontal: 12,
    paddingVertical: 12,
    textAlignVertical: "top",
  },
});
