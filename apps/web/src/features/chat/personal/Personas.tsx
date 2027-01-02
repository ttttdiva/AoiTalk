import { createSignal, For, Show } from 'solid-js';
import { api, ApiError, json } from '../../../platform';
import { path } from '../conversation';
import type { ToolContext, ToolDialog } from '../tools';
import style from '../chat.module.css';

export type Persona = { id: string; name: string; description: string; personality: string; scenario: string; isDefault: boolean };
type Fields = Omit<Persona, 'id'>;
type Selection = { personaId: string | null; active: (Omit<Persona, 'isDefault'>) | null };

export const personaPath = '/api/character-personas';
const blank = (): Fields => ({ name: '', description: '', personality: '', scenario: '', isDefault: false });
const labels = { description: '説明', personality: '性格', scenario: '状況' } as const;

/** 利用者のペルソナ（Vellium の user personas）。会話ごとに選び、未選択なら既定のペルソナを使う。 */
export function createPersonaDialog(host: ToolContext): ToolDialog {
  const [personas, setPersonas] = createSignal<Persona[]>([]);
  const [chosen, setChosen] = createSignal<string | null>(null);
  const [editing, setEditing] = createSignal<string | null>(null);
  const [draft, setDraft] = createSignal<Fields>(blank());
  const [dirty, setDirty] = createSignal(false);
  const change = (patch: Partial<Fields>) => { setDraft(prev => ({ ...prev, ...patch })); setDirty(true); };
  const edit = (row: Persona | null) => {
    setEditing(row?.id ?? null);
    setDraft(row ? { name: row.name, description: row.description, personality: row.personality, scenario: row.scenario, isDefault: row.isDefault } : blank());
    setDirty(false);
  };
  async function reload(signal: AbortSignal | null = null) {
    const [list, current] = await Promise.all([
      api<Persona[]>(personaPath, { signal }),
      api<Selection>(path(host.id()) + '/persona', { signal }),
    ]);
    setPersonas(list);
    setChosen(current.personaId);
  }
  async function remove(row: Persona) {
    if (!window.confirm(`ペルソナ「${row.name}」を削除しますか？`)) return;
    await api(personaPath + '/' + row.id, { method: 'DELETE' });
    if (editing() === row.id) edit(null);
    await reload();
  }
  return {
    title: 'ペルソナ',
    submitLabel: '保存',
    async load(signal) { await reload(signal); edit(null); },
    body: () => <>
      <div class={style.members} role="radiogroup" aria-label="この会話のペルソナ">
        <label><input type="radio" name="persona" checked={chosen() === null} onChange={() => setChosen(null)} />既定のペルソナに従う</label>
        <For each={personas()}>{row => <div>
          <label>
            <input type="radio" name="persona" checked={chosen() === row.id} onChange={() => setChosen(row.id)} />
            {row.name}<Show when={row.isDefault}><span class="muted">（既定）</span></Show>
          </label>
          <button type="button" class="outline" aria-label={`${row.name}を編集`} onClick={() => edit(row)}>編集</button>
          <button type="button" class="outline" aria-label={`${row.name}を削除`} onClick={() => void remove(row)}>削除</button>
        </div>}</For>
      </div>
      <fieldset>
        <legend>{editing() ? 'ペルソナを編集' : '新しいペルソナ'}</legend>
        <label>名前<input value={draft().name} maxlength={120} autocomplete="off" onInput={e => change({ name: e.currentTarget.value })} /></label>
        <For each={Object.entries(labels) as [keyof typeof labels, string][]}>{([key, name]) =>
          <label>{name}<textarea value={draft()[key]} maxlength={4000} onInput={e => change({ [key]: e.currentTarget.value })} /></label>}
        </For>
        <label><input type="checkbox" checked={draft().isDefault} onChange={e => change({ isDefault: e.currentTarget.checked })} />既定のペルソナにする</label>
        <Show when={editing()}><button type="button" class="outline" onClick={() => edit(null)}>新しいペルソナを作る</button></Show>
      </fieldset>
    </>,
    async save(signal) {
      let target = chosen();
      if (dirty()) {
        if (!draft().name.trim()) throw new ApiError(400, 'ペルソナの名前を入力してください。');
        const id = editing();
        const saved = await api<Persona>(id ? personaPath + '/' + id : personaPath, { ...json(id ? 'PUT' : 'POST', draft()), signal });
        if (!id) target = saved.id;
      }
      const result = await api<Selection>(path(host.id()) + '/persona', { ...json('PUT', { personaId: target }), signal });
      if (result.personaId !== target) throw new ApiError(409, 'ペルソナの保存結果を確認できませんでした。');
    },
  };
}
