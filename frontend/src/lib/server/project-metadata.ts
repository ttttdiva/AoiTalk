export function parseProjectMetadata(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? { ...(value as Record<string, unknown>) } : {};
}

export function visibleProjectMetadata(value: unknown, ownerId: unknown, userId: string) {
  const metadata = parseProjectMetadata(value);
  if (ownerId !== userId && metadata.repository_id) {
    delete metadata.repository_id;
    delete metadata.repo_path;
  }
  return metadata;
}

// Repository selection is validated by FastAPI; ordinary BFF writes must not
// replace or clear that selection. Legacy path-only metadata remains editable.
export function mergeOrdinaryProjectMetadata(current: unknown, incoming: unknown) {
  const existing = parseProjectMetadata(current);
  const changes = parseProjectMetadata(incoming);
  if (existing.repository_id || Object.hasOwn(changes, "repository_id")) {
    delete changes.repo_path;
  }
  delete changes.repository_id;
  return { ...existing, ...changes };
}
