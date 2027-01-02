import { createEffect } from 'solid-js';
import { ease, motion, reducedMotion } from '../../shell/motion';

// When a refreshed list drops, adds or reorders rows, the rows that stay glide
// from where they were instead of jumping. The first half runs before the new
// rows reach the page, the second after.
export function createRowGlide(rows: () => readonly unknown[], pane: () => HTMLElement | undefined) {
  const elements = () => [...pane()?.querySelectorAll<HTMLElement>('[role=table] > :not(:first-child)') ?? []];
  createEffect(() => {
    rows();
    return new Map(elements().map(row => [row, row.getBoundingClientRect().top]));
  }, before => {
    const view = pane()?.getBoundingClientRect();
    if (!view || !before.size || reducedMotion()) return;
    const moves = elements().map(row => {
      const { top, bottom } = row.getBoundingClientRect();
      return { row, top, bottom, from: before.get(row) };
    });
    if (!moves.some(move => move.from !== undefined)) return;
    const timing = { duration: motion.slide, easing: ease.enter };
    for (const { row, top, bottom, from } of moves) {
      if (!row.animate || bottom < view.top || top > view.bottom) continue;
      if (from === undefined) row.animate([{ opacity: 0 }, { opacity: 1 }], timing);
      else if (Math.abs(from - top) >= 1) row.animate([{ translate: `0 ${from - top}px` }, { translate: '0 0' }], timing);
    }
  });
}
