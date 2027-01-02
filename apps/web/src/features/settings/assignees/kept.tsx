import { untrack } from 'solid-js';

import { message, type ScreenProps } from '../../../platform';
import { createDraft, deleteDraft, DraftNotice } from '../../../shell/draft';
import { createLeaveNotice } from '../autosave';

type Stored<T> = { base: string; value: T };

/**
 * 保存ボタンのある欄の入力。移動も再読み込みも止めない代わりに、入力途中の値を残し、開き直した時に続きから始める。
 * 元の値（base）が変わっていた時は、古い内容の上書きを避けるため、残した入力を使わない。
 */
export function createKept<T extends object>(
  screen: () => ScreenProps,
  key: () => string,
  initial: () => T,
  base: () => unknown = initial,
) {
  const actor = () => screen().user?.id;
  const full = () => 'assignees:' + key();
  const start = (): Stored<T> => ({ base: JSON.stringify(base()) ?? '', value: initial() });
  const same = (a: Stored<T>, b: Stored<T>) => JSON.stringify(a.value) === JSON.stringify(b.value);
  const draft = createDraft<Stored<T>>({
    actor, key: full, initial: start, isEmpty: same,
    validate: (raw, now) => {
      const stored = raw as Partial<Stored<T>> | null;
      return stored && stored.base === now.base && stored.value ? stored as Stored<T> : undefined;
    },
  });
  const leftWith = createLeaveNotice();
  const value = () => draft.value().value;
  const set = (change: Partial<T> | ((old: T) => T)) => draft.set(old => ({
    base: old.base,
    value: typeof change === 'function' ? change(old.value) : { ...old.value, ...change },
  }));
  return {
    value,
    set,
    dirty: draft.dirty,
    clear: draft.clear,
    /** 1つの欄を [読む, 書く] の組で取り出す。 */
    field: <K extends keyof T>(name: K) => [
      () => value()[name],
      (next: T[K]) => { set({ [name]: next } as unknown as Partial<T>); },
    ] as const,
    /** 保存を包む。画面を離れた後に終わっても残した入力を片付け、失敗した時は入力を残して知らせる。 */
    send: <R,>(operation: () => Promise<R>) => {
      const owner = untrack(actor), place = untrack(full);
      return async () => {
        try {
          const result = await operation();
          deleteDraft('session', owner, place);
          return result;
        } catch (reason) {
          leftWith('担当の設定を保存できませんでした。入力は残してあります。' + message(reason));
          throw reason;
        }
      };
    },
    Notice: () => <DraftNotice resumed={draft.resumed()} onDiscard={draft.discard} />,
  };
}
