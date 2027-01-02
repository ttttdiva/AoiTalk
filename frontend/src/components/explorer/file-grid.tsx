"use client";

/* eslint-disable @next/next/no-img-element */

import {
  useState,
  useEffect,
  useCallback,
  useMemo,
  useRef,
  type ReactNode,
} from "react";
import { useExplorer } from "@/contexts/explorer-context";
import type { ExplorerDirectory, ExplorerFile } from "@/lib/explorer-api";
import { useFilerOperations } from "@/hooks/use-filer-operations";
import { useExplorerLongPressContextMenu } from "@/hooks/use-explorer-long-press-context-menu";
import {
  getFileServeUrl,
  getImageThumbnailUrl,
  getVideoThumbnailUrl,
} from "@/lib/explorer-serve-url";
import { Folder, Film, Music, FileIcon, Play, Table2, Check } from "lucide-react";
import { cn } from "@/lib/utils";
import { isRecordTableFile } from "@/lib/record-tables-api";
import {
  sortExplorerDirectories,
  sortExplorerFiles,
} from "@/lib/explorer-sort";

// ファイルタイプ判定
const IMAGE_EXTS = ["jpg", "jpeg", "png", "gif", "webp", "svg", "bmp"];
const VIDEO_EXTS = ["mp4", "webm", "mov", "avi", "mkv"];
const AUDIO_EXTS = ["mp3", "wav", "ogg", "flac", "aac", "m4a", "opus", "wma"];

function getExt(file: ExplorerFile): string {
  const raw = (
    file.extension ||
    file.name.split(".").pop() ||
    ""
  ).toLowerCase();
  return raw.startsWith(".") ? raw.slice(1) : raw;
}
function isImageFile(file: ExplorerFile): boolean {
  return IMAGE_EXTS.includes(getExt(file));
}
function isVideoFile(file: ExplorerFile): boolean {
  return VIDEO_EXTS.includes(getExt(file));
}

// サムネイルサイズ設定
const THUMB_SIZES = [80, 100, 130, 160, 200, 250, 320];
const DEFAULT_THUMB_INDEX = 3; // 160px

function fileTypeIcon(file: ExplorerFile, size: number) {
  const iconSize = Math.min(size * 0.4, 48);
  if (isRecordTableFile(file)) {
    return (
      <Table2
        style={{ width: iconSize, height: iconSize }}
        className="text-emerald-500"
      />
    );
  }
  const ext = getExt(file);
  if (VIDEO_EXTS.includes(ext))
    return (
      <Film
        style={{ width: iconSize, height: iconSize }}
        className="text-purple-500"
      />
    );
  if (AUDIO_EXTS.includes(ext))
    return (
      <Music
        style={{ width: iconSize, height: iconSize }}
        className="text-orange-500"
      />
    );
  return (
    <FileIcon
      style={{ width: iconSize, height: iconSize }}
      className="text-muted-foreground"
    />
  );
}

// 画像サムネイルコンポーネント
function ImageThumbnail({ file, size }: { file: ExplorerFile; size: number }) {
  const [loaded, setLoaded] = useState(false);
  const [thumbError, setThumbError] = useState(false);
  const [originalError, setOriginalError] = useState(false);

  // フォールバック: サムネAPI が失敗したら原本URLで再試行
  const src = thumbError
    ? getFileServeUrl(file.path)
    : getImageThumbnailUrl(file.path, Math.max(120, Math.round(size * 1.5)));

  if (originalError) {
    return (
      <div
        className="flex flex-col items-center justify-center bg-muted/30 rounded text-center p-1 aspect-square w-full"
        style={{ maxWidth: size, maxHeight: size }}
        title={file.path}
      >
        <FileIcon className="size-6 text-muted-foreground" />
        <span className="mt-1 text-[9px] text-muted-foreground line-clamp-2 break-all">
          画像読込失敗
        </span>
      </div>
    );
  }

  return (
    <div
      className="relative overflow-hidden rounded bg-muted/20 flex items-center justify-center aspect-square w-full"
      style={{ maxWidth: size, maxHeight: size }}
    >
      {!loaded && (
        <div className="absolute inset-0 animate-pulse bg-muted/40" />
      )}
      <img
        src={src}
        alt={file.name}
        loading="lazy"
        className={cn(
          "object-cover transition-opacity duration-200 w-full h-full",
          loaded ? "opacity-100" : "opacity-0",
        )}
        onLoad={() => setLoaded(true)}
        onError={() => {
          if (!thumbError) {
            // サムネAPI 失敗 → 原本で再試行
            setThumbError(true);
          } else {
            setOriginalError(true);
          }
        }}
        draggable={false}
      />
    </div>
  );
}

// フォルダサムネイル（代表画像が指定されている場合のみ使用）
function FolderThumbnail({
  previewPath,
  size,
}: {
  previewPath: string;
  size: number;
}) {
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState(false);

  if (error) {
    // サムネ取得失敗時は通常のフォルダアイコンにフォールバック
    return (
      <div
        className="flex items-center justify-center w-full bg-muted/20 rounded"
        style={{ maxWidth: size, aspectRatio: "1 / 1" }}
      >
        <Folder
          style={{
            width: Math.min(size * 0.5, 48),
            height: Math.min(size * 0.5, 48),
          }}
          className="text-tertiary"
        />
      </div>
    );
  }

  return (
    <div
      className="relative overflow-hidden rounded bg-muted/20 flex items-center justify-center aspect-square w-full"
      style={{ maxWidth: size, maxHeight: size }}
    >
      {!loaded && (
        <div className="absolute inset-0 animate-pulse bg-muted/40" />
      )}
      <img
        src={getImageThumbnailUrl(
          previewPath,
          Math.max(120, Math.round(size * 1.5)),
        )}
        alt="folder preview"
        loading="lazy"
        className={cn(
          "object-cover transition-opacity duration-200 w-full h-full",
          loaded ? "opacity-100" : "opacity-0",
        )}
        onLoad={() => setLoaded(true)}
        onError={() => setError(true)}
        draggable={false}
      />
      {/* フォルダであることを示すバッジ */}
      <div className="absolute bottom-0.5 left-0.5 rounded-sm bg-black/55 px-1 py-0.5">
        <Folder className="size-3 text-white" />
      </div>
    </div>
  );
}

// 動画サムネイルコンポーネント
function VideoThumbnail({ file, size }: { file: ExplorerFile; size: number }) {
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState(false);

  return (
    <div
      className="relative overflow-hidden rounded bg-muted/20 flex items-center justify-center aspect-square w-full"
      style={{ maxWidth: size, maxHeight: size }}
    >
      {!error ? (
        <>
          {!loaded && (
            <div className="absolute inset-0 animate-pulse bg-muted/40" />
          )}
          <img
            src={getVideoThumbnailUrl(file.path)}
            alt={file.name}
            loading="lazy"
            className={cn(
              "object-cover transition-opacity duration-200 w-full h-full",
              loaded ? "opacity-100" : "opacity-0",
            )}
            onLoad={() => setLoaded(true)}
            onError={() => setError(true)}
            draggable={false}
          />
          <div className="absolute inset-0 flex items-center justify-center">
            <div className="rounded-full bg-black/50 p-1.5">
              <Play className="size-4 text-white fill-white" />
            </div>
          </div>
        </>
      ) : (
        <Film
          style={{ width: size * 0.4, height: size * 0.4 }}
          className="text-purple-500"
        />
      )}
    </div>
  );
}

interface FileGridProps {
  onFileClick: (file: ExplorerFile) => void;
  onContextMenu: (
    e: React.MouseEvent,
    item: ExplorerDirectory | ExplorerFile,
  ) => void;
  directories?: ExplorerDirectory[];
  files?: ExplorerFile[];
  headerAddon?: ReactNode;
}

// D&D用MIMEタイプ
const DND_MIME = "application/x-explorer-paths";

export function FileGrid({
  onFileClick,
  onContextMenu,
  directories,
  files,
  headerAddon,
}: FileGridProps) {
  const {
    browseData,
    navigate,
    selectedItems,
    focusedItemPath,
    clipboard,
    selectItem,
    toggleSelect,
    selectRange,
    refresh,
    sortKey,
    sortDir,
    capabilities,
    userId,
  } = useExplorer();
  const { transfer } = useFilerOperations({ capabilities, refresh });
  const longPressHandlers = useExplorerLongPressContextMenu();
  const containerRef = useRef<HTMLDivElement>(null);
  const [dropTarget, setDropTarget] = useState<string | null>(null);
  // Keep a render-time principal identity so an A user's grid cannot survive
  // the first render after logout/login to B while effects are still running.
  const [gridUserId, setGridUserId] = useState<string | null>(userId);
  const principalReady = gridUserId === userId;
  const displayedPathSet = useMemo(
    () =>
      new Set([
        ...(directories ?? browseData?.directories ?? []).map((item) => item.path),
        ...(files ?? browseData?.files ?? []).map((item) => item.path),
      ]),
    [browseData?.directories, browseData?.files, directories, files],
  );

  // サムネイルサイズ（localStorage保存）
  const [thumbIndex, setThumbIndex] = useState(() => {
    if (typeof window === "undefined") return DEFAULT_THUMB_INDEX;
    const saved = localStorage.getItem("filer-thumb-size");
    const idx = saved ? parseInt(saved, 10) : DEFAULT_THUMB_INDEX;
    return idx >= 0 && idx < THUMB_SIZES.length ? idx : DEFAULT_THUMB_INDEX;
  });

  const thumbSize = THUMB_SIZES[thumbIndex];

  useEffect(() => {
    setGridUserId(userId);
  }, [userId]);

  const changeThumbSize = useCallback((delta: number) => {
    setThumbIndex((prev) => {
      const next = Math.max(0, Math.min(THUMB_SIZES.length - 1, prev + delta));
      localStorage.setItem("filer-thumb-size", String(next));
      return next;
    });
  }, []);

  // Ctrl+マウスホイールでサイズ変更
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const handleWheel = (e: WheelEvent) => {
      if (e.ctrlKey) {
        e.preventDefault();
        changeThumbSize(e.deltaY < 0 ? 1 : -1);
      }
    };
    el.addEventListener("wheel", handleWheel, { passive: false });
    return () => el.removeEventListener("wheel", handleWheel);
  }, [changeThumbSize]);

  const handleClick = (
    e: React.MouseEvent,
    item: ExplorerDirectory | ExplorerFile,
  ) => {
    if (e.shiftKey) {
      selectRange(item.path, orderedPaths, e.ctrlKey || e.metaKey);
      return;
    }
    if (e.ctrlKey || e.metaKey) {
      toggleSelect(item.path);
      return;
    }
    selectItem(item.path);
  };

  const handleDoubleClick = (
    item: ExplorerDirectory | ExplorerFile,
    isDir: boolean,
  ) => {
    if (isDir) {
      navigate(item.path);
    } else {
      onFileClick(item as ExplorerFile);
    }
  };

  // --- D&D ハンドラ ---
  const handleDragStart = useCallback(
    (e: React.DragEvent, item: ExplorerDirectory | ExplorerFile) => {
      const paths = selectedItems.has(item.path)
        ? Array.from(selectedItems).filter((path) => displayedPathSet.has(path))
        : [item.path];
      e.dataTransfer.setData(DND_MIME, JSON.stringify(paths));
      // Folder targets still request `move`; the bookmark/launcher rail
      // requests `copy` and never mutates the source.  Advertise both so the
      // browser can render the target-selected operation correctly.
      e.dataTransfer.effectAllowed = "copyMove";
    },
    [displayedPathSet, selectedItems],
  );

  const handleDragOverFolder = useCallback(
    (e: React.DragEvent, dirPath: string) => {
      if (!e.dataTransfer.types.includes(DND_MIME)) return;
      e.preventDefault();
      e.stopPropagation();
      e.dataTransfer.dropEffect = "move";
      setDropTarget(dirPath);
    },
    [],
  );

  const handleDragLeaveFolder = useCallback(() => {
    setDropTarget(null);
  }, []);

  const handleDropOnFolder = useCallback(
    async (e: React.DragEvent, destPath: string) => {
      e.preventDefault();
      e.stopPropagation();
      setDropTarget(null);

      const raw = e.dataTransfer.getData(DND_MIME);
      if (!raw) return;
      const paths: string[] = JSON.parse(raw);
      // 自分自身へのドロップは無視
      if (paths.includes(destPath)) return;

      // 実行・Undo登録は filer-operations 側へ集約
      await transfer({ paths, destDir: destPath, operation: "move" });
    },
    [transfer],
  );

  // セルの幅 = サムネイルサイズ + パディング。
  // 狭い画面では `min(...)` 側で 1セル幅 ≒ コンテナ幅/3 まで縮むため、最低3列が保証される
  const cellWidth = thumbSize + 16;
  const minColumns = 3;
  const gridTemplate = `repeat(auto-fill, minmax(min(${cellWidth}px, calc((100% - ${(minColumns - 1) * 4}px) / ${minColumns})), 1fr))`;

  const sourceDirectories = directories ?? browseData?.directories ?? [];
  const sourceFiles = files ?? browseData?.files ?? [];
  const sortedDirs = sortExplorerDirectories(sourceDirectories, sortKey, sortDir);
  const sortedFiles = sortExplorerFiles(sourceFiles, sortKey, sortDir);
  if (!browseData || !principalReady) return null;
  const visibleDirs = sortedDirs;
  const visibleFiles = sortedFiles;
  const orderedPaths = [
    ...visibleDirs.map((dir) => dir.path),
    ...visibleFiles.map((file) => file.path),
  ];

  return (
    <div ref={containerRef} className="min-w-0">
      {/* サイズインジケーター */}
      <div className="flex items-center justify-end gap-2 px-1 pb-2 text-xs text-muted-foreground">
        <span>Ctrl+ホイールでサイズ変更</span>
        <span>{thumbSize}px</span>
      </div>
      {headerAddon && <div className="px-2 pb-1">{headerAddon}</div>}

      <div
        data-explorer-grid="true"
        className="grid gap-3 p-1 sm:grid-cols-[repeat(auto-fill,minmax(132px,1fr))] sm:gap-4"
        {...longPressHandlers}
        style={{
          gridTemplateColumns: gridTemplate,
        }}
      >
        {/* フォルダ */}
        {visibleDirs.map((dir) => (
          <div
            key={dir.path}
            data-explorer-item-path={dir.path}
            data-selected={selectedItems.has(dir.path) ? "true" : undefined}
            draggable
            className={cn(
              "group relative flex min-h-32 cursor-pointer flex-col items-center justify-center gap-1 rounded-md border border-border bg-card/35 p-3 text-center transition-colors hover:border-muted-foreground/40 hover:bg-muted/50",
              selectedItems.has(dir.path) && "border-primary bg-primary/15 ring-1 ring-primary hover:bg-primary/20",
              focusedItemPath === dir.path && "outline outline-2 outline-primary outline-offset-1",
              clipboard?.operation === "cut" &&
                clipboard.paths.includes(dir.path) &&
                "opacity-50",
              dropTarget === dir.path && "ring-2 ring-blue-400 bg-blue-500/10",
            )}
            onClick={(e) => handleClick(e, dir)}
            onDoubleClick={() => handleDoubleClick(dir, true)}
            onContextMenu={(e) => {
              e.preventDefault();
              e.stopPropagation();
              if (!selectedItems.has(dir.path)) selectItem(dir.path);
              onContextMenu(e, dir);
            }}
            onDragStart={(e) => handleDragStart(e, dir)}
            onDragOver={(e) => handleDragOverFolder(e, dir.path)}
            onDragLeave={handleDragLeaveFolder}
            onDrop={(e) => handleDropOnFolder(e, dir.path)}
          >
            {selectedItems.has(dir.path) && (
              <span className="absolute right-1.5 top-1.5 z-10 grid size-5 place-items-center rounded bg-primary text-primary-foreground">
                <Check className="size-3.5" aria-hidden="true" /><span className="sr-only">選択中</span>
              </span>
            )}
            {dir.preview_path ? (
              <FolderThumbnail
                previewPath={dir.preview_path}
                size={thumbSize}
              />
            ) : (
              <div
                className="flex items-center justify-center w-full"
                style={{
                  maxWidth: thumbSize,
                  aspectRatio: "5 / 3",
                }}
              >
                <Folder
                  style={{
                    width: Math.min(thumbSize * 0.5, 48),
                    height: Math.min(thumbSize * 0.5, 48),
                  }}
                  className="text-tertiary"
                />
              </div>
            )}
            <span className="w-full truncate text-[13px] leading-5" title={dir.name}>{dir.name}</span>
            {dir.item_count != null && (
              <span className="text-[10px] text-muted-foreground">
                {dir.item_count}件
              </span>
            )}
          </div>
        ))}

        {/* ファイル */}
        {visibleFiles.map((file) => (
          <div
            key={file.path}
            data-explorer-item-path={file.path}
            data-selected={selectedItems.has(file.path) ? "true" : undefined}
            draggable={!isRecordTableFile(file)}
            className={cn(
              "group relative flex min-h-32 cursor-pointer flex-col items-center justify-center gap-1 rounded-md border border-border bg-card/35 p-3 text-center transition-colors hover:border-muted-foreground/40 hover:bg-muted/50",
              selectedItems.has(file.path) && "border-primary bg-primary/15 ring-1 ring-primary hover:bg-primary/20",
              focusedItemPath === file.path && "outline outline-2 outline-primary outline-offset-1",
              clipboard?.operation === "cut" &&
                clipboard.paths.includes(file.path) &&
                "opacity-50",
            )}
            onClick={(e) => handleClick(e, file)}
            onDoubleClick={() => handleDoubleClick(file, false)}
            onContextMenu={(e) => {
              e.preventDefault();
              e.stopPropagation();
              if (!selectedItems.has(file.path)) selectItem(file.path);
              onContextMenu(e, file);
            }}
            onDragStart={(e) => {
              if (isRecordTableFile(file)) return;
              handleDragStart(e, file);
            }}
          >
            {selectedItems.has(file.path) && (
              <span className="absolute right-1.5 top-1.5 z-10 grid size-5 place-items-center rounded bg-primary text-primary-foreground">
                <Check className="size-3.5" aria-hidden="true" /><span className="sr-only">選択中</span>
              </span>
            )}
            {isRecordTableFile(file) ? (
              <div
                className="flex items-center justify-center w-full rounded-md border border-emerald-500/30 bg-emerald-500/10"
                style={{
                  maxWidth: thumbSize,
                  aspectRatio: "5 / 3",
                }}
              >
                {fileTypeIcon(file, thumbSize)}
              </div>
            ) : isImageFile(file) ? (
              <ImageThumbnail file={file} size={thumbSize} />
            ) : isVideoFile(file) ? (
              <VideoThumbnail file={file} size={thumbSize} />
            ) : (
              <div
                className="flex items-center justify-center w-full"
                style={{
                  maxWidth: thumbSize,
                  aspectRatio: "5 / 3",
                }}
              >
                {fileTypeIcon(file, thumbSize)}
              </div>
            )}
            <span className="w-full truncate text-[13px] leading-5" title={file.name}>
              {file.name}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
