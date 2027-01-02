const INLINE_TYPES = new Set([
  "image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/bmp",
  "video/mp4", "video/webm", "video/quicktime", "application/pdf", "text/plain",
  "image/svg+xml",
]);

export function normalizedAttachmentMime(mime: string | null | undefined): string {
  return (mime ?? "").split(";", 1)[0].trim().toLowerCase();
}

export function isInlineAttachmentMime(mime: string | null | undefined): boolean {
  const normalized = normalizedAttachmentMime(mime);
  return INLINE_TYPES.has(normalized) || /^audio\/[a-z0-9!#$%&'*+.^_`|~-]+$/.test(normalized);
}
