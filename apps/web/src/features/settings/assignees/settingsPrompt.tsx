import { createMemo, createSignal, Show } from 'solid-js';

import { api, ApiError, json, message, type ScreenProps } from '../../../platform';
import { action, createQuery } from '../../operations/async';
import type { Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { Section } from '../../operations/parts';
import { ActionState, ReadState } from '../../operations/shared';
import type { RoleAgent } from './settingsAgent';
import { createKept } from './kept';

type Prompts = Schema['AoidotsRolePromptsOut'];
type PromptRole = Schema['AoidotsRolePrompt']['role'];
const url = '/api/aoidots/role-prompts';
const stored: Record<string, PromptRole> = { desk: 'desk' };
const limit = 30_000;

/** 役割のプロンプト。秘書と司書は名簿の担当の指示、会話は設定に保存した文を使う。 */
export function RolePrompt(props: { screen: ScreenProps; role: string; agent: RoleAgent }) {
  const prompts = createQuery<Prompts>(() => stored[props.role] ? url : undefined);
  const row = createMemo(() => prompts.data()?.prompts.find(item => item.role === stored[props.role]));
  const text = () => stored[props.role] ? row()?.text : props.agent.text();
  const [editing, setEditing] = createSignal(false);
  const editable = () => stored[props.role] ? prompts.data()?.can_update === true : true;
  async function save(next: string) {
    const role = stored[props.role];
    if (!role) {
      await props.agent.publish({ operational_instructions: next });
      props.agent.reload();
      return;
    }
    const before = row();
    if (!before) return;
    const result = await api<Prompts>(url, json('PATCH', { role, text: next === before.built_in ? '' : next, expected: before.text }));
    if (result.prompts.find(item => item.role === role)?.text !== (next.trim() ? next : before.built_in)) throw new ApiError(502, '保存結果を確認できませんでした。');
    prompts.replace(result);
  }
  return <Section title="プロンプト">
    <Show when={stored[props.role]}><ReadState busy={prompts.busy()} error={prompts.error()} retry={() => void prompts.reload()} present={!!prompts.data()} /></Show>
    <Show when={text() !== undefined}>
      <Show when={editing()} fallback={<>
        <p class={[css.box, css.pre]}>{text() || 'まだ書かれていません。'}</p>
        <Show when={editable()}><p style={{ 'margin-top': '10px' }}>
          <button type="button" class={css.btn} disabled={!props.screen.online} onClick={() => setEditing(true)}>プロンプトを編集</button></p></Show>
      </>}>
        <PromptForm screen={props.screen} role={props.role} text={text()!} builtIn={row()?.built_in} save={save} close={() => setEditing(false)} />
      </Show>
    </Show>
  </Section>;
}

function PromptForm(props: { screen: ScreenProps; role: string; text: string; builtIn: string | undefined; save: (text: string) => Promise<void>; close: () => void }) {
  const kept = createKept(() => props.screen, () => 'prompt:' + props.role, () => ({ text: props.text }));
  const [draft, setDraft] = kept.field('text');
  const work = action();
  function save() {
    if (!props.screen.online) return;
    const text = draft(), send = props.save;
    function saved() { kept.clear(); props.close(); }
    void work.run(kept.send(() => send(text)), saved,
      reason => reason instanceof ApiError && reason.status === 409 ? '別の画面でプロンプトが変わりました。書いた文を控えてから、開き直してください。' : message(reason));
  }
  return <form class={css.fieldset} onSubmit={e => { e.preventDefault(); save(); }}>
    <kept.Notice />
    <textarea class={css.tin} rows={12} maxlength={limit} aria-label="プロンプト" value={draft()} readonly={work.busy()} onInput={e => setDraft(e.currentTarget.value)} />
    <ActionState state={work} />
    <div class={css.opts}>
      <button type="button" class={css.btn} disabled={work.busy()} onClick={() => { kept.clear(); props.close(); }}>キャンセル</button>
      <Show when={props.builtIn !== undefined && draft() !== props.builtIn}>
        <button type="button" class={css.btn} disabled={work.busy()} onClick={() => setDraft(props.builtIn!)}>初期の文に戻す</button></Show>
      <button type="submit" class={css.go} disabled={work.busy() || !props.screen.online || draft() === props.text}>{work.busy() ? '保存中…' : '保存'}</button>
    </div>
  </form>;
}
