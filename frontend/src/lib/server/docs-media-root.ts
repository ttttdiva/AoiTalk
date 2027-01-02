import fs from "node:fs";
import path from "node:path";

/** An explicitly configured media root must already exist and contain no links. */
export function docsMediaRoot(workspaceRoot: string): string | null {
  const configured = process.env.AOITALK_DOCS_MEDIA_ROOT?.trim();
  if (!configured) return null;
  if (!path.isAbsolute(configured) || configured.split(/[/\\]/).includes("..") || /^[\\/]{2}[?.][\\/]/.test(configured)) {
    throw new Error("Invalid Docs media root");
  }
  const root = path.resolve(configured);
  if (root === path.parse(root).root) throw new Error("Invalid Docs media root");
  let cursor = path.parse(root).root;
  for (const part of root.slice(cursor.length).split(path.sep).filter(Boolean)) {
    cursor = path.join(cursor, part);
    const info = fs.lstatSync(cursor);
    const attributes = (info as fs.Stats & { st_file_attributes?: number }).st_file_attributes;
    if (info.isSymbolicLink() || (typeof attributes === "number" && (attributes & 0x400) !== 0) || !info.isDirectory()) {
      throw new Error("Invalid Docs media root");
    }
  }
  let workspace = path.resolve(workspaceRoot);
  try {
    workspace = fs.realpathSync.native(workspace);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
  }
  const resolvedRoot = fs.realpathSync.native(root);
  const contains = (base: string, target: string) => {
    const child = path.relative(base, target);
    return child !== ".." && !child.startsWith(`..${path.sep}`) && !path.isAbsolute(child);
  };
  if (contains(workspace, resolvedRoot) || contains(resolvedRoot, workspace)) throw new Error("Invalid Docs media root");
  return root;
}

export function safeDocsMediaKey(key: string): boolean {
  const parts = key.split("/");
  return parts.length >= 4 && parts[0] === "_docs" && parts[1] === "attachments" && parts.every((part) =>
    part && part !== "." && part !== ".." && !/[ .]$/.test(part) && !/[:*?"<>|]/.test(part)
      && !Array.from(part).some((character) => character.charCodeAt(0) < 32)
      && !/^(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)/i.test(part),
  );
}

export function isDocsMedia(mime: string | null | undefined): boolean {
  const value = mime?.trim().toLowerCase() ?? "";
  return value.startsWith("image/") || value.startsWith("video/");
}
