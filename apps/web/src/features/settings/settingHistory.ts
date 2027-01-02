import { createContext, onSettled, useContext } from 'solid-js';
import { sessionSignal } from '../../platform';
import { showFeedback } from '../../shell/copyFeedback';

export type Snapshot = {
  label: string;
  value: unknown;
  display?: string | undefined;
  scope?: string | undefined;
  restore: () => void | false;
  before?: () => Snapshot | undefined;
};

type Entry = {
  valid: () => boolean;
  apply: (redo: boolean) => Promise<boolean>;
  text: string;
};
type Pending = { pending: () => boolean; flush: () => Promise<boolean> };
export const History = createContext<ReturnType<typeof createHistory> | null>(null);

function editing(event: KeyboardEvent) {
  const el = event.composedPath()[0];
  if (!(el instanceof HTMLElement)) return false;
  if (el.isContentEditable || el.closest('textarea,[role=textbox],[contenteditable]:not([contenteditable=false])')) return true;
  return el instanceof HTMLInputElement && !['radio','checkbox','button','submit','range','color'].includes(el.type);
}

export function createHistory(online: () => boolean) {
  const session = sessionSignal();
  const undo: Entry[] = [], redo: Entry[] = [];
  const editors = new Set<Pending>();
  let notice: ReturnType<typeof showFeedback> | undefined;
  let active = true;
  let chain = Promise.resolve();

  function move(forward: boolean, clicked?: Entry) {
    chain = chain.then(async () => {
      if (!active || session.aborted || !online()) return;
      for (const editor of editors) {
        if (editor.pending() && !await editor.flush()) return;
      }
      const from = forward ? redo : undo;
      while (from.length && !from.at(-1)!.valid()) from.pop();
      const entry = from.at(-1);
      if (!entry || (clicked && clicked !== entry) || !active || session.aborted) return;
      if (!await entry.apply(forward) || !active || session.aborted) return;
      if (from.at(-1) !== entry) return;
      from.pop();
      (forward ? undo : redo).push(entry);
      notice?.dismiss();
      notice = showFeedback(forward ? entry.text : '設定を元に戻しました', {
        actions: [{ label: forward ? '元に戻す' : 'やり直す', run: () => move(!forward, entry) }],
      });
    }).catch(() => { if (active && !session.aborted) showFeedback('設定を保存できませんでした。', { alert: true }); });
  }

  function keydown(event: KeyboardEvent) {
    if (event.defaultPrevented || event.isComposing || !event.ctrlKey || event.altKey || event.metaKey ||
        event.key.toLowerCase() !== 'z' || editing(event)) return;
    event.preventDefault();
    move(event.shiftKey);
  }
  onSettled(() => {
    window.addEventListener('keydown', keydown);
    return () => {
      active = false;
      notice?.dismiss();
      window.removeEventListener('keydown', keydown);
    };
  });

  return {
    editors,
    record(entry: Entry) {
      if (!active || session.aborted || !entry.valid()) return;
      undo.push(entry);
      if (undo.length > 60) undo.shift();
      redo.length = 0;
      notice = showFeedback(entry.text, { actions: [{ label: '元に戻す', run: () => move(false, entry) }] });
    },
  };
}

/** 同じ編集画面とセッションが有効な間だけ、保存済みの変更を戻せる。 */
export function useSettingChange() {
  const history = useContext(History);
  let mounted = true;
  onSettled(() => () => { mounted = false; });
  return (label: string, display: string, apply: Entry['apply'], valid = () => true) =>
    history?.record({ text: label + 'を' + display + 'に変えました', apply, valid: () => mounted && valid() });
}

/** 自動保存を使わない一括保存でも、応答待ちの途中に押された Ctrl+Z を取りこぼさない。 */
export function usePendingWrite() {
  const history = useContext(History);
  const writes = new Set<Promise<boolean>>();
  const editor = {
    pending: () => writes.size > 0,
    flush: async () => (await Promise.all(writes)).every(Boolean),
  };
  onSettled(() => {
    history?.editors.add(editor);
    return () => { history?.editors.delete(editor); };
  });
  return (write: Promise<boolean>) => {
    writes.add(write);
    return write.finally(() => writes.delete(write));
  };
}

export function field<T>(label: string, read: () => T, set: (next: T) => void, format?: (value: T) => string) {
  return (): Snapshot => {
    const value = read();
    return { label, value, display: format?.(value), restore: () => { set(value); } };
  };
}
