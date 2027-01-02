import { Show } from 'solid-js';

import { api, ApiError, json } from '../../../platform';
import { action } from '../../operations/async';
import css from '../../operations/dots.module.css';
import { Field } from '../../operations/parts';
import { StoreState, type ItemProps } from '../../operations/settingsShared';
import { createSaved, saveSetting } from '../../operations/settingsStore';
import { ActionState } from '../../operations/shared';

const path = '/api/aoidots/gpt-dots';
type Connection = { can_update: boolean; target: string | null; bot_id: string | null };

const slackIds = {
  target: ['宛先のメンバーIDまたはDM ID', '[DU][A-Z0-9]+'],
  bot_id: ['Bot ID', 'B[A-Z0-9]+'],
} as const;

export function GptDots(props: ItemProps) {
  const access = createSaved<Connection>(() => path);
  const check = action();
  const locked = () => !props.screen.online || !access.data()?.can_update;
  const id = (key: keyof typeof slackIds) => {
    const [name, pattern] = slackIds[key];
    return <Field name={name}><input type="text" class={css.num} aria-label={name} value={access.data()?.[key] ?? ''} pattern={pattern} required
      spellcheck="false" autocomplete="off" disabled={locked()} onKeyDown={e => { if (e.key === 'Enter' && !e.isComposing) e.currentTarget.blur(); }}
      onChange={e => {
        const input = e.currentTarget, text = input.value.trim(), saved = access.data()?.[key] ?? '';
        input.value = text;
        if (!input.validity.valid) { input.reportValidity(); input.value = saved; return; }
        check.clear();
        if (text !== saved) access.change(now => ({ ...now, [key]: text }), async (_, next) => { await saveSetting('gpt_dots.' + key, next[key] ?? ''); }, undefined, { label: name, display: '新しいID' });
      }} /></Field>;
  };
  const test = () => void check.run(async () => {
    const result = await api<{ ok: boolean; message: string }>('/api/settings', json('PATCH', { key: 'gpt_dots.test', value: true, persist: false }));
    if (!result?.ok) throw new ApiError(502, result?.message ?? '接続の結果を確認できませんでした。');
    return result.message;
  }, check.setNotice);
  return <>
    <StoreState store={access} />
    <Show when={access.data()?.can_update}>
      {id('target')}{id('bot_id')}
      <Field name="接続テスト">
        <ActionState state={check} />
        <button type="button" class={css.btn} disabled={locked() || check.busy() || access.busy()} onClick={test}>{check.busy() ? '確認中…' : '接続を確かめる'}</button></Field>
    </Show>
  </>;
}
