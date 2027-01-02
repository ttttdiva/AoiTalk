import { NextRequest, NextResponse } from "next/server";
import fs from "node:fs";
import path from "node:path";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { db } from "@/db";
import { docsMediaRoot, isDocsMedia } from "@/lib/server/docs-media-root";
import { eq, sql } from "drizzle-orm";
import sharp from "sharp";
import { knowledgeAttachments, knowledgeNodes, projects } from "@/db/schema";
import { getSession } from "@/lib/auth";
import {
  requireDocsNode,
  serializeAttachment,
} from "@/lib/server/knowledge-docs-utils";
import {
  getWorkspacesBaseDir,
  isPathInsideProjectStorageRoot,
} from "@/lib/server/project-workspace-management";
import {
  exceedsUploadSizeLimit,
  sanitizeUploadFileName,
  writeUniqueUploadFile,
} from "@/lib/server/attachment-upload";
import {
  assertGenericDocsMutationAllowed,
  lockAndAssertGenericDocsMutationAllowed,
  ManagedDocsAccessError,
  ManagedDocsMutationError,
} from "@/lib/server/managed-docs-policy";

const execFileAsync = promisify(execFile);

function mimeTypeForFile(fileName: string, supplied: string): string | null {
  const normalized = supplied.trim().toLowerCase();
  if (normalized) return normalized;
  const extension = path.extname(fileName).toLowerCase();
  return {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
    ".svg": "image/svg+xml",
    ".mp4": "video/mp4",
  }[extension] ?? null;
}

/**
 * Store one Docs attachment in the workspace-relative Docs attachment area.
 * The filesystem write intentionally happens before the metadata insert; a
 * failed insert removes the unreferenced file in the catch block below.
 */
export async function POST(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> },
) {
  const user = await getSession();
  if (!user) {
    return NextResponse.json({ detail: "認証が必要です" }, { status: 401 });
  }

  const { id } = await params;
  const access = await requireDocsNode(id, user, "write");
  if (!access) {
    return NextResponse.json({ detail: "nodeが見つからないか権限がありません" }, { status: 404 });
  }

  // Attachments are a Docs mutation too.  Check the full ancestor chain so a
  // managed Guide child cannot be changed through this subresource route.
  try {
    await assertGenericDocsMutationAllowed(access.node);
  } catch (error) {
    if (error instanceof ManagedDocsMutationError) {
      return NextResponse.json({ detail: error.message }, { status: error.status });
    }
    throw error;
  }

  const form = await request.formData();
  const file = form.get("file");
  if (!(file instanceof File)) {
    return NextResponse.json({ detail: "fileが必要です" }, { status: 400 });
  }
  if (exceedsUploadSizeLimit(file.size)) {
    return NextResponse.json(
      { detail: "ファイルサイズは 50 MB までです" },
      { status: 413 },
    );
  }

  const uploadMime = mimeTypeForFile(file.name || "uploaded-file", file.type);
  const workspace = getWorkspacesBaseDir();
  let mediaRoot: string | null;
  try {
    mediaRoot = isDocsMedia(uploadMime) ? docsMediaRoot(workspace) : null;
  } catch {
    return NextResponse.json({ detail: "添付ファイルの保存先が不正です" }, { status: 400 });
  }
  const workspacesRoot = mediaRoot ?? workspace;
  const relativeDir = path.join("_docs", "attachments", access.node.id);
  const targetDir = path.resolve(/* turbopackIgnore: true */ workspacesRoot, relativeDir);
  try {
    const rootInfo = fs.lstatSync(workspacesRoot);
    if (rootInfo.isSymbolicLink()) throw new Error("workspace root is a symlink");
  } catch (error) {
    if (!mediaRoot && error && typeof error === "object" && "code" in error && (error as { code?: string }).code === "ENOENT") {
      // The trusted workspace root may be created on first upload.
    } else {
      return NextResponse.json({ detail: "添付ファイルの保存先が不正です" }, { status: 400 });
    }
  }
  if (!mediaRoot) fs.mkdirSync(workspacesRoot, { recursive: true });
  if (!isPathInsideProjectStorageRoot(workspacesRoot, targetDir)) {
    return NextResponse.json({ detail: "添付ファイルの保存先が不正です" }, { status: 400 });
  }

  const fileName = sanitizeUploadFileName(file.name || "uploaded-file");
  const buffer = Buffer.from(await file.arrayBuffer());
  let createdPath: string | null = null;
  try {
    if (mediaRoot) {
      // Create each child only beneath an existing validated parent; never
      // recreate the configured media root if the drive disconnects.
      let current = mediaRoot;
      for (const part of relativeDir.split(path.sep)) {
        current = path.join(current, part);
        try {
          fs.mkdirSync(current);
        } catch (error) {
          if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
        }
        if (!isPathInsideProjectStorageRoot(mediaRoot, current) || !fs.lstatSync(current).isDirectory()) {
          throw new Error("添付ファイルの保存先が不正です");
        }
      }
    } else {
      fs.mkdirSync(targetDir, { recursive: true });
    }
    if (!isPathInsideProjectStorageRoot(workspacesRoot, targetDir)) {
      throw new Error("添付ファイルの保存先が不正です");
    }
    const createdFilePath = writeUniqueUploadFile(targetDir, fileName, buffer);
    createdPath = createdFilePath;
    if (!isPathInsideProjectStorageRoot(workspacesRoot, createdFilePath)) {
      throw new Error("添付ファイルの保存先が不正です");
    }

    const relativePath = path.relative(workspacesRoot, createdFilePath).replace(/\\/g, "/");
    const mimeType = mimeTypeForFile(path.basename(createdFilePath), file.type);
    const mediaKind = mimeType?.startsWith("image/") ? "image" : mimeType?.startsWith("video/") ? "video" : "file";
    let width: number | null = null;
    let height: number | null = null;
    let durationMs: number | null = null;
    if (mediaKind === "image") {
      try {
        const metadata = await sharp(buffer).metadata();
        width = metadata.width ?? null;
        height = metadata.height ?? null;
      } catch { /* Invalid or unsupported images remain downloadable. */ }
    } else if (mediaKind === "video") {
      try {
        const { stdout } = await execFileAsync("ffprobe", ["-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration", "-of", "json", createdFilePath], { timeout: 10000, windowsHide: true, maxBuffer: 65536 });
        const probe = JSON.parse(stdout);
        const stream = probe.streams?.[0];
        if (Number.isInteger(stream?.width) && stream.width > 0) width = stream.width;
        if (Number.isInteger(stream?.height) && stream.height > 0) height = stream.height;
        const duration = Number(probe.format?.duration);
        if (Number.isFinite(duration) && duration > 0 && duration * 1000 <= 2147483647) durationMs = Math.round(duration * 1000);
      } catch { /* ffprobe is optional and unsupported videos remain downloadable. */ }
    }
    const insertMetadata = async () => {
      const values = {
        nodeId: access.node.id,
        fileName: path.basename(createdFilePath),
        filePath: relativePath,
        mimeType,
        mediaKind,
        width,
        height,
        durationMs,
        sortOrder: 0,
        sizeBytes: buffer.byteLength,
        attachmentMetadata: {},
        createdBy: user.id,
      };
      if (typeof db.transaction !== "function") {
        // Lightweight route-test doubles may predate transaction support;
        // production always takes the locked branch below.
        return (await db.insert(knowledgeAttachments).values(values).returning())[0];
      }
      return db.transaction(async (tx) => {
        // Acquire a Project row before the target node for project-bound
        // Docs. This is the same Project->node order used by task writes and
        // canonical repairs; the policy helper then re-reads the locked
        // chain and actor ACL.
        await lockAndAssertGenericDocsMutationAllowed(access.node, tx, user);
        if (typeof tx.select === "function") {
          const [lockedNode] = await tx
            .select()
            .from(knowledgeNodes)
            .where(eq(knowledgeNodes.id, access.node.id))
            .limit(1)
            .for("update");
          if (!lockedNode) throw new Error("Docs nodeが同時に削除されました");
          const postPolicyPointers = await tx
            .select({ id: projects.id })
            .from(projects)
            .where(eq(projects.knowledgeNodeId, lockedNode.id));
          const postPolicySystemKey = String(lockedNode.systemKey ?? "").trim();
          if (
            postPolicyPointers.length > 0
            || postPolicySystemKey === "project_information_root"
            || postPolicySystemKey.startsWith("project_information:")
          ) {
            throw new ManagedDocsMutationError("project_information");
          }
        }
        const [ordering] = await tx.select({ next: sql<number>`coalesce(max(${knowledgeAttachments.sortOrder}), -1) + 1` })
          .from(knowledgeAttachments).where(eq(knowledgeAttachments.nodeId, access.node.id));
        const [row] = await tx.insert(knowledgeAttachments).values({ ...values, sortOrder: Number(ordering?.next ?? 0) }).returning();
        return row;
      });
    };
    const row = await insertMetadata();
    if (!row) throw new Error("添付ファイル情報を保存できませんでした");
    return NextResponse.json(serializeAttachment(row), { status: 201 });
  } catch (error) {
    if (createdPath) {
      try {
        const info = fs.lstatSync(createdPath);
        if (
          info.isFile() &&
          !info.isSymbolicLink() &&
          isPathInsideProjectStorageRoot(workspacesRoot, createdPath)
        ) {
          fs.rmSync(createdPath, { force: true });
        }
      } catch {
        console.warn("Docs添付ファイルの孤立ファイルを削除できませんでした", createdPath);
      }
    }
    if (error instanceof ManagedDocsAccessError) {
      return NextResponse.json({ detail: error.message }, { status: error.status });
    }
    if (error instanceof ManagedDocsMutationError) {
      return NextResponse.json({ detail: error.message }, { status: error.status });
    }
    throw error;
  }
}
