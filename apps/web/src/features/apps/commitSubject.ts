const LEADING_UUID_RE = /^\s*\[[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\]\s*/i;

/**
 * Strip an AoiTalk-prepended leading `[UUID]` prefix from a commit subject/message.
 * Leaves non-UUID bracket prefixes (e.g. `[feat]`, `[123]`) untouched.
 */
export function stripLeadingCommitUuid(subject: string | null | undefined): string {
  if (!subject) return '';
  const stripped = subject.replace(LEADING_UUID_RE, '');
  return stripped || subject;
}
