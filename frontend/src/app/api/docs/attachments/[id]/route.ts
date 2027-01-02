import { lstat, realpath, rename, stat, unlink } from "node:fs/promises";
import { createReadStream } from "node:fs";
import { Readable } from "node:stream";
import { randomUUID } from "node:crypto";
import { isAbsolute, relative, resolve } from "node:path";
import { NextResponse } from "next/server";
import { eq } from "drizzle-orm";
import { db } from "@/db";
import { docsMediaRoot, isDocsMedia, safeDocsMediaKey } from "@/lib/server/docs-media-root";
import { getWorkspacesBaseDir, isPathInsideProjectStorageRoot } from "@/lib/server/project-workspace-management";
import { knowledgeAttachments, knowledgeNodes, projects } from "@/db/schema";
import { getSession } from "@/lib/auth";
import { isInlineAttachmentMime, normalizedAttachmentMime } from "@/lib/docs-attachment-mime";
import { requireDocsNode } from "@/lib/server/knowledge-docs-utils";
import {
  assertGenericDocsMutationAllowed,
  lockAndAssertGenericDocsMutationAllowed,
  ManagedDocsAccessError,
  ManagedDocsMutationError,
} from "@/lib/server/managed-docs-policy";

function workspaceRoots() {
  return Array.from(new Set([
    process.env.AOITALK_WORKSPACES_DIR,
    resolve(process.cwd(), "workspaces"),
    resolve(/* turbopackIgnore: true */ process.cwd(), "../workspaces"),
  ]
    .filter((root): root is string => Boolean(root))
    .map((root) => resolve(root))));
}

function isWithinRoot(root: string, target: string) {
  const child = relative(root, target);
  return child !== "" && !child.startsWith("..") && !isAbsolute(child);
}

/** Resolve only relative paths and legacy absolute paths inside workspaces. */
function attachmentPathCandidates(filePath: string, mediaRoot: string | null, nodeId: string) {
  const raw = filePath.trim();
  if (!raw) return [] as Array<{ path: string; root: string }>;
  const normalized = raw.replace(/\\/g, "/");
  if (mediaRoot) {
    let key = normalized;
    if (isAbsolute(raw)) {
      const oldRoot = getWorkspacesBaseDir();
      if (normalized.split("/").includes("..") || !isWithinRoot(oldRoot, resolve(raw))) return [];
      key = relative(oldRoot, resolve(raw)).replace(/\\/g, "/");
    } else if (/^[A-Za-z]:/.test(normalized) || normalized.startsWith("/")) {
      return [];
    }
    if (!safeDocsMediaKey(key)) return [];
    const parts = key.split("/");
    if (parts[2].toLowerCase() !== nodeId.toLowerCase()) return [];
    return [{ root: mediaRoot, path: resolve(mediaRoot, ...parts) }];
  }
  if (/^[A-Za-z]:/.test(normalized)) return [];
  const roots = workspaceRoots();
  if (isAbsolute(raw) || normalized.startsWith("/")) {
    const target = resolve(raw);
    const root = roots.find((candidate) => isWithinRoot(candidate, target));
    return root ? [{ path: target, root }] : [];
  }
  const parts = normalized.split("/").filter(Boolean);
  if (parts.some((part) => part === "." || part === "..")) return [];
  return roots
    .map((root) => ({ path: resolve(root, ...parts), root }))
    .filter(({ path, root }) => isWithinRoot(root, path));
}

async function resolveAttachmentPath(filePath: string, mimeType: string | null, nodeId: string) {
  const mediaRoot = isDocsMedia(mimeType) ? docsMediaRoot(getWorkspacesBaseDir()) : null;
  for (const candidate of attachmentPathCandidates(filePath, mediaRoot, nodeId)) {
    try {
      if (mediaRoot && !isPathInsideProjectStorageRoot(candidate.root, candidate.path)) continue;
      const info = await lstat(candidate.path);
      // Reject symlinks rather than following them (including an escaped
      // symlinked directory component resolved by realpath below).
      if (info.isSymbolicLink()) continue;
      const [rootReal, targetReal] = await Promise.all([
        realpath(candidate.root),
        realpath(candidate.path),
      ]);
      if (!isWithinRoot(rootReal, targetReal)) continue;
      return { ...candidate, path: targetReal, info };
    } catch {
      // Try the next configured root for relative paths.
    }
  }
  return null;
}

export async function GET(
  request: Request,
  { params }: { params: Promise<{ id: string }> },
) {
  const errorResponse = (detail: string, status: number) => NextResponse.json(
    { detail }, { status, headers: { "X-Content-Type-Options": "nosniff" } },
  );
  const user = await getSession();
  if (!user) return errorResponse("認証が必要です", 401);

  const { id } = await params;
  const [attachment] = await db
    .select()
    .from(knowledgeAttachments)
    .where(eq(knowledgeAttachments.id, id))
    .limit(1);
  if (!attachment) return errorResponse("添付ファイルが見つかりません", 404);

  const access = await requireDocsNode(attachment.nodeId, user, "read");
  if (!access) return errorResponse("添付ファイルを閲覧できません", 404);

  try {
    const resolvedAttachment = await resolveAttachmentPath(attachment.filePath, attachment.mimeType, attachment.nodeId);
    if (!resolvedAttachment || !resolvedAttachment.info.isFile()) throw new Error("invalid attachment path");
    const info = await stat(resolvedAttachment.path);
    if (!info.isFile()) throw new Error("not a file");
    let start = 0;
    let end = info.size - 1;
    const range = request.headers.get("range");
    if (range) {
      const match = /^bytes=(\d*)-(\d*)$/.exec(range);
      if (!match || (!match[1] && !match[2]) || !info.size) {
        return new NextResponse(null, { status: 416, headers: { "Content-Range": `bytes */${info.size}` } });
      }
      if (!match[1]) {
        const suffix = Number(match[2]);
        if (!Number.isSafeInteger(suffix) || suffix <= 0) return new NextResponse(null, { status: 416, headers: { "Content-Range": `bytes */${info.size}` } });
        start = Math.max(0, info.size - suffix);
      } else {
        start = Number(match[1]);
        if (match[2]) end = Math.min(Number(match[2]), end);
      }
      if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start >= info.size || end < start) {
        return new NextResponse(null, { status: 416, headers: { "Content-Range": `bytes */${info.size}` } });
      }
    }
    const mimeType = normalizedAttachmentMime(attachment.mimeType);
    const inline = isInlineAttachmentMime(mimeType);
    const headers: Record<string, string> = {
      "Content-Type": inline ? mimeType : "application/octet-stream",
      "Content-Length": String(info.size ? end - start + 1 : 0),
      "Accept-Ranges": "bytes",
      "Content-Disposition": `${inline ? "inline" : "attachment"}; filename*=UTF-8''${encodeURIComponent(attachment.fileName)}`,
      "Cache-Control": "private, no-store",
      "X-Content-Type-Options": "nosniff",
    };
    if (mimeType.toLowerCase() === "image/svg+xml") {
      // Keep SVG preview support while preventing a same-origin attachment
      // opened in a new tab from executing embedded script or loading remote
      // active content.
      headers["Content-Security-Policy"] = "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'";
    }
    if (range) headers["Content-Range"] = `bytes ${start}-${end}/${info.size}`;
    const stream = info.size ? Readable.toWeb(createReadStream(resolvedAttachment.path, { start, end })) as ReadableStream<Uint8Array> : null;
    return new NextResponse(stream, { status: range ? 206 : 200, headers });
  } catch {
    return errorResponse("添付ファイルの実体がありません", 404);
  }
}

export async function DELETE(
  _request: Request,
  { params }: { params: Promise<{ id: string }> },
) {
  const user = await getSession();
  if (!user) return NextResponse.json({ detail: "認証が必要です" }, { status: 401 });

  const { id } = await params;
  const [attachment] = await db
    .select()
    .from(knowledgeAttachments)
    .where(eq(knowledgeAttachments.id, id))
    .limit(1);
  if (!attachment) return NextResponse.json({ detail: "添付ファイルが見つかりません" }, { status: 404 });

  const access = await requireDocsNode(attachment.nodeId, user, "write");
  if (!access) return NextResponse.json({ detail: "添付ファイルを削除できません" }, { status: 404 });

  // Deleting an attachment mutates the Docs node's content.  Protect the
  // target and every ancestor, including legacy managed Guide descendants.
  try {
    await assertGenericDocsMutationAllowed(access.node);
  } catch (error) {
    if (error instanceof ManagedDocsMutationError) {
      return NextResponse.json({ detail: error.message }, { status: error.status });
    }
    throw error;
  }

  const resolvedAttachment = await resolveAttachmentPath(attachment.filePath, attachment.mimeType, attachment.nodeId).catch(() => null);
  if (!resolvedAttachment) {
    return NextResponse.json({ detail: "添付ファイルの実体が不正です" }, { status: 404 });
  }
  const storedPath = resolvedAttachment.path;
  const isWorkspaceFile = true;

  // DB とファイルシステムは同一トランザクションにできないため、実体を同じ
  // ディレクトリの一時名へ退避してからDB行を消す。DB側が失敗した場合は
  // 元の名前へ戻し、片方だけが確定する orphan / broken reference を避ける。
  let quarantinedPath: string | undefined;
  if (isWorkspaceFile) {
    try {
      const info = await lstat(storedPath);
      if (!info.isFile() && !info.isSymbolicLink()) {
        return NextResponse.json({ detail: "添付ファイルの実体が不正です" }, { status: 500 });
      }
      quarantinedPath = `${storedPath}.deleting-${randomUUID()}`;
      await rename(storedPath, quarantinedPath);
    } catch (error) {
      const code = error && typeof error === "object" && "code" in error
        ? (error as { code?: string }).code
        : undefined;
      if (code !== "ENOENT") {
        console.error("Failed to remove Docs attachment file", storedPath, error);
        return NextResponse.json({ detail: "添付ファイルを削除できません" }, { status: 500 });
      }
    }
  }

  try {
    if (typeof db.transaction !== "function") {
      await db.delete(knowledgeAttachments).where(eq(knowledgeAttachments.id, id));
    } else {
      await db.transaction(async (tx) => {
        // Lock the project (when this is a project-bound node) before the
        // attachment/node rows. Generic Docs writes and task bindings share
        // this Project->node ordering to avoid ACL/node deadlocks.
        await lockAndAssertGenericDocsMutationAllowed(access.node, tx, user);
        const [lockedAttachment] = await tx
          .select()
          .from(knowledgeAttachments)
          .where(eq(knowledgeAttachments.id, id))
          .limit(1)
          .for("update");
        if (!lockedAttachment) throw new Error("添付ファイルが見つかりません");
        const [lockedNode] = await tx
          .select()
          .from(knowledgeNodes)
          .where(eq(knowledgeNodes.id, lockedAttachment.nodeId))
          .limit(1)
          .for("update");
        if (!lockedNode) throw new Error("Docs nodeが見つかりません");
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
        await tx.delete(knowledgeAttachments).where(eq(knowledgeAttachments.id, id));
      });
    }
  } catch (error) {
    if (quarantinedPath) {
      try {
        await rename(quarantinedPath, storedPath);
      } catch (restoreError) {
        console.error("Failed to restore Docs attachment after metadata failure", storedPath, restoreError);
      }
    }
    if (error instanceof ManagedDocsAccessError) {
      return NextResponse.json({ detail: error.message }, { status: error.status });
    }
    if (error instanceof ManagedDocsMutationError) {
      return NextResponse.json({ detail: error.message }, { status: error.status });
    }
    console.error("Failed to remove Docs attachment metadata", id, error);
    return NextResponse.json({ detail: "添付ファイル情報を削除できません" }, { status: 500 });
  }

  if (quarantinedPath) {
    // DB削除が確定した後の最終unlinkに失敗しても、metadataは既に消えて
    // いるので次回のworkspace GCが一時ファイルを回収できる。
    await unlink(quarantinedPath).catch((error) => {
      console.error("Failed to remove quarantined Docs attachment file", quarantinedPath, error);
    });
  }

  return NextResponse.json({ ok: true });
}
