import { createSignal, For, Show } from 'solid-js';
import { api, ApiError, json } from '../../../platform';
import type { LoreBook } from '../../characters/Lorebooks';
import { lorebookPath } from '../../characters/Lorebooks';
import { path } from '../conversation';
import type { ToolContext, ToolDialog } from '../tools';
import style from '../chat.module.css';

type Selection = { lorebook_ids: string[] };

/** 会話の LoreBook（Vellium ChatScreen の lorebook 選択）。会話の全話者が同じ本を使う。 */
export function createLorebookDialog(host: ToolContext): ToolDialog {
  const [books, setBooks] = createSignal<LoreBook[]>([]);
  const [chosen, setChosen] = createSignal<string[]>([]);
  // Checking a book appends it, like toggleLorebookForChat; the order is the prompt order.
  const toggle = (id: string, on: boolean) => setChosen(prev => on ? [...prev.filter(v => v !== id), id] : prev.filter(v => v !== id));
  return {
    title: 'LoreBook',
    submitLabel: '保存',
    async load(signal) {
      const [list, current] = await Promise.all([
        api<LoreBook[]>(lorebookPath, { signal }),
        api<Selection>(path(host.id()) + '/lorebooks', { signal }),
      ]);
      setBooks(list);
      setChosen(current.lorebook_ids);
    },
    body: () => <>
      <Show when={books().length} fallback={<p>LoreBook はまだありません。</p>}>
        <div class={style.members}>
          <For each={books()}>{book => <label>
            <input type="checkbox" checked={chosen().includes(book.id)} onChange={e => toggle(book.id, e.currentTarget.checked)} />
            {book.name}
            <Show when={chosen().includes(book.id)}><span class="muted">（{chosen().indexOf(book.id) + 1}番目）</span></Show>
          </label>}</For>
        </div>
      </Show>
      <button type="button" class="outline" onClick={() => host.navigate('characters', 'lorebooks')}>LoreBook を編集</button>
    </>,
    async save(signal) {
      const result = await api<Selection>(path(host.id()) + '/lorebooks', { ...json('PUT', { lorebook_ids: chosen() }), signal });
      if (JSON.stringify(result.lorebook_ids) !== JSON.stringify(chosen())) {
        throw new ApiError(409, 'LoreBook の保存結果を確認できませんでした。');
      }
    },
  };
}
