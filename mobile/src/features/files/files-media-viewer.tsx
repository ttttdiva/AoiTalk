import React, { useCallback, useEffect, useRef, useState } from "react";
import { Modal, StyleSheet, View } from "react-native";
import NetInfo from "@react-native-community/netinfo";
import { ResizeMode, Video, VideoFullscreenUpdate } from "expo-av";
import type { VideoFullscreenUpdateEvent } from "expo-av";
import * as ScreenOrientation from "expo-screen-orientation";
import { ActivityIndicator, Button, IconButton, Text } from "react-native-paper";
import { SafeAreaView } from "react-native-safe-area-context";
import { filesApi, getFilesMediaKind, type FilesEntry } from "../../lib/files-api";
import { isViewableMedia } from "./file-browser-model";
import { ZoomableImage } from "./zoomable-image";

export type FilesViewerSession = {
  entries: FilesEntry[];
  initialIndex: number;
};

export function openFilesViewer(entry: FilesEntry, displayedItems: FilesEntry[]): FilesViewerSession {
  const image = getFilesMediaKind(entry) === "image";
  const entries = displayedItems.filter((item) =>
    item.type === "file" && item.source === entry.source &&
    (image ? getFilesMediaKind(item) === "image" : isViewableMedia(item)),
  );
  const initialIndex = entries.findIndex((item) => item.path === entry.path);
  return initialIndex >= 0 ? { entries, initialIndex } : { entries: [entry], initialIndex: 0 };
}

export function FilesMediaViewer({
  session,
  allowServerPrefetch,
  onClose,
}: {
  session: FilesViewerSession;
  allowServerPrefetch: boolean;
  onClose: () => void;
}) {
  const [{ entries, index, direction }, setPage] = useState({
    entries: session.entries,
    index: session.initialIndex,
    direction: 0,
  });
  const [chromeVisible, setChromeVisible] = useState(true);
  const requests = useRef(new Map<string, Promise<string>>());
  const prefetching = useRef(false);
  const entry = entries[index];
  const image = getFilesMediaKind(entry) === "image";
  const hasPrevious = index > 0;
  const hasNext = index < entries.length - 1;

  const loadUri = useCallback((file: FilesEntry) => {
    const running = requests.current.get(file.path);
    if (running) return running;
    const request = filesApi.getPlayableUri(file).finally(() => {
      requests.current.delete(file.path);
    });
    requests.current.set(file.path, request);
    return request;
  }, []);

  const move = (delta: number) => {
    setPage((current) => {
      const nextIndex = current.index + delta;
      const next = current.entries[nextIndex];
      if (!next) return current;
      if (getFilesMediaKind(current.entries[current.index]) === "video" &&
          getFilesMediaKind(next) === "image") {
        const images = current.entries.filter((item) => getFilesMediaKind(item) === "image");
        return { entries: images, index: images.indexOf(next), direction: delta };
      }
      return { ...current, index: nextIndex, direction: delta };
    });
  };

  const preloadNeighbors = useCallback(async (isCurrent: () => boolean) => {
    if (!allowServerPrefetch || entry.source !== "server" || prefetching.current ||
        (!hasPrevious && !hasNext)) return;

    prefetching.current = true;
    try {
      for (const neighbor of [entries[index + 1], entries[index - 1]]) {
        if (!neighbor || !isCurrent()) continue;
        const network = await NetInfo.fetch();
        if (!isCurrent() || network.type !== "wifi" || !network.isConnected ||
            network.details?.isConnectionExpensive) break;
        await loadUri(neighbor).catch(() => {});
      }
    } catch {
      // A background read has no effect on the selected image.
    } finally {
      prefetching.current = false;
    }
  }, [allowServerPrefetch, entries, entry.source, hasNext, hasPrevious, index, loadUri]);

  return (
    <Modal
      testID="files-media-viewer"
      visible
      animationType="fade"
      onRequestClose={onClose}
      supportedOrientations={["portrait", "landscape"]}
    >
      <View style={styles.container}>
        <MediaPage
          key={entry.path}
          entry={entry}
          image={image}
          direction={direction}
          loadUri={loadUri}
          preloadNeighbors={preloadNeighbors}
          hasPrevious={hasPrevious}
          hasNext={hasNext}
          onPage={move}
          onClose={onClose}
          onSingleTap={() => setChromeVisible((visible) => !visible)}
        />
        <SafeAreaView
          edges={["top", "left", "right"]}
          pointerEvents="box-none"
          style={[styles.header, chromeVisible && styles.headerVisible]}
        >
          <IconButton
            icon="close"
            iconColor="#fff"
            style={[styles.control, !chromeVisible && styles.floatingClose]}
            onPress={onClose}
            accessibilityLabel="ファイル一覧に戻る"
            testID="files-viewer-close"
          />
          {chromeVisible ? (
            <View style={styles.caption} pointerEvents="none">
              <Text numberOfLines={1} style={styles.title}>{entry.name}</Text>
              <Text style={styles.count} accessibilityLiveRegion="polite">
                {index + 1} / {entries.length}
              </Text>
            </View>
          ) : null}
        </SafeAreaView>
        {chromeVisible && (hasPrevious || hasNext) ? (
          <SafeAreaView edges={["left", "bottom", "right"]} style={styles.footer} pointerEvents="box-none">
            <View style={styles.pager}>
              <IconButton
                icon="chevron-left"
                iconColor="#fff"
                style={styles.control}
                disabled={!hasPrevious}
                accessibilityLabel={image ? "前の画像" : "前のファイル"}
                onPress={() => move(-1)}
              />
              <IconButton
                icon="chevron-right"
                iconColor="#fff"
                style={styles.control}
                disabled={!hasNext}
                accessibilityLabel={image ? "次の画像" : "次のファイル"}
                onPress={() => move(1)}
              />
            </View>
          </SafeAreaView>
        ) : null}
      </View>
    </Modal>
  );
}

function MediaPage({
  entry,
  image,
  direction,
  loadUri,
  preloadNeighbors,
  hasPrevious,
  hasNext,
  onPage,
  onClose,
  onSingleTap,
}: {
  entry: FilesEntry;
  image: boolean;
  direction: number;
  loadUri: (file: FilesEntry) => Promise<string>;
  preloadNeighbors: (isCurrent: () => boolean) => Promise<void>;
  hasPrevious: boolean;
  hasNext: boolean;
  onPage: (delta: number) => void;
  onClose: () => void;
  onSingleTap: () => void;
}) {
  const [attempt, setAttempt] = useState(0);
  const [uri, setUri] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const failure = image ? "画像を表示できませんでした。" : "動画を表示できませんでした。";

  useEffect(() => {
    let current = true;
    void loadUri(entry).then((nextUri) => {
      if (current) setUri(nextUri);
    }).catch((reason) => {
      if (current) setError(reason instanceof Error ? reason.message : failure);
    });
    return () => { current = false; };
  }, [attempt, entry, failure, loadUri]);

  useEffect(() => {
    if (!image || !ready || error) return;
    let current = true;
    void preloadNeighbors(() => current);
    return () => { current = false; };
  }, [error, image, preloadNeighbors, ready]);

  const status = error ? (
    <View style={styles.status} pointerEvents="box-none">
      <View pointerEvents="none">
        <Text style={styles.error} accessibilityRole="alert">{error}</Text>
      </View>
      <Button mode="outlined" onPress={() => {
        setUri(null);
        setReady(false);
        setError(null);
        setAttempt((previous) => previous + 1);
      }}>再試行</Button>
    </View>
  ) : !ready ? (
    <View style={styles.status} pointerEvents="none">
      <ActivityIndicator size="large" color="#b4a3f5" accessibilityLabel="読み込み中" />
    </View>
  ) : null;

  return image ? (
    <View style={styles.page}>
      <ZoomableImage
        key={attempt}
        source={uri && !error ? { uri } : null}
        direction={attempt === 0 ? direction : 0}
        hasPrevious={hasPrevious}
        hasNext={hasNext}
        onLoad={() => setReady(true)}
        onError={() => setError(failure)}
        onPage={onPage}
        onClose={onClose}
        onSingleTap={onSingleTap}
      />
      {status}
    </View>
  ) : (
    <View style={styles.page}>
      {uri && !error ? (
        <Video
          source={{ uri }}
          style={styles.video}
          resizeMode={ResizeMode.CONTAIN}
          useNativeControls
          shouldPlay
          onReadyForDisplay={() => setReady(true)}
          onError={() => setError(failure)}
          onFullscreenUpdate={(event) => void updateFullscreenOrientation(event)}
        />
      ) : null}
      {status}
    </View>
  );
}

async function updateFullscreenOrientation({ fullscreenUpdate }: VideoFullscreenUpdateEvent) {
  if (fullscreenUpdate === VideoFullscreenUpdate.PLAYER_WILL_PRESENT) {
    await ScreenOrientation.lockAsync(ScreenOrientation.OrientationLock.LANDSCAPE).catch(() => {});
  } else if (fullscreenUpdate === VideoFullscreenUpdate.PLAYER_DID_DISMISS) {
    await ScreenOrientation.lockAsync(ScreenOrientation.OrientationLock.PORTRAIT_UP).catch(() => {});
  }
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#050509" },
  page: { flex: 1 },
  video: { width: "100%", height: "100%" },
  status: {
    ...StyleSheet.absoluteFillObject,
    alignItems: "center",
    justifyContent: "center",
    paddingHorizontal: 28,
    gap: 12,
  },
  error: { color: "#fca5a5", textAlign: "center" },
  header: {
    position: "absolute",
    top: 0,
    left: 0,
    right: 0,
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 6,
  },
  headerVisible: { minHeight: 56, backgroundColor: "#14141eea" },
  control: { width: 48, height: 48, margin: 0 },
  floatingClose: { backgroundColor: "#14141eaa" },
  caption: { flex: 1, minWidth: 0, paddingHorizontal: 6, paddingVertical: 4 },
  title: { color: "#fff", fontSize: 14, fontWeight: "600" },
  count: { color: "#cdd6f4", fontSize: 12, fontVariant: ["tabular-nums"], marginTop: 2 },
  footer: { position: "absolute", left: 0, right: 0, bottom: 10, alignItems: "center" },
  pager: { flexDirection: "row", gap: 24, borderRadius: 26, backgroundColor: "#14141eea" },
});
