/** timezone指定のないバックエンドISO日時はUTCとして解釈する。 */
export function parseServerTimestamp(value?: string | null): number | null {
  if (!value) return null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  const iso = trimmed.replace(/^(\d{4}-\d{2}-\d{2})\s+(?=\d{2}:)/, "$1T");
  const withOffset = iso.replace(/([+-]\d{2})$/, "$1:00");
  const normalized =
    withOffset.includes("T") && !/[zZ]$|[+-]\d{2}:?\d{2}$/.test(withOffset)
      ? `${withOffset}Z`
      : withOffset;
  const milliseconds = new Date(normalized).getTime();
  return Number.isNaN(milliseconds) ? null : milliseconds;
}

