// Scroll-follow for the upload list: keep the row being sent in view so its
// spinner, row bar and completion check are actually seen, without yanking
// the list away from someone who scrolled off to look at earlier rows.

export type FollowStatus = 'スキップ' | '待機中' | '送信中' | '完了' | '登録済み' | '失敗' | '中断';

// The row the camera follows: the one being sent, or — once nothing is
// waiting or sending any more — the last row, so the final check (or the
// failure) is shown instead of wherever the list happened to stop.
export function followRowIndex(statuses: readonly FollowStatus[]): number {
  const sending = statuses.indexOf('送信中');
  if (sending >= 0) return sending;
  if (!statuses.length || statuses.includes('待機中')) return -1;
  return statuses.length - 1;
}

// Where to scroll so the followed row sits a little above the middle:
// a few completed rows stay visible above it (their check animation is
// the point) and the next waiting rows show below.
export function followScrollTop(rowTop: number, viewportHeight: number, scrollHeight: number): number {
  const wanted = rowTop - viewportHeight * 0.38;
  return Math.max(0, Math.min(wanted, Math.max(0, scrollHeight - viewportHeight)));
}

// Whether the followed row is close enough to the visible area that a
// manual scroll counts as "back to following" rather than looking away.
export function rowInFollowZone(
  rowTop: number, rowHeight: number, scrollTop: number, viewportHeight: number,
): boolean {
  const center = rowTop + rowHeight / 2;
  return center >= scrollTop - rowHeight && center <= scrollTop + viewportHeight + rowHeight;
}
