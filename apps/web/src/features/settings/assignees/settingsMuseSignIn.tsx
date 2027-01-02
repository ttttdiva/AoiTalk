import { Show } from 'solid-js';

import { api } from '../../../platform';
import { action, createLiveRefresh, createQuery } from '../../operations/async';
import css from '../../operations/dots.module.css';
import { Field } from '../../operations/parts';
import type { ItemProps } from '../../operations/settingsShared';
import { admin } from '../../operations/settingsStore';
import { ActionState } from '../../operations/shared';

const path = '/api/settings/remote-targets/muse/sign-in';
const shown = { ok: 'サインイン済み', sign_in_required: 'サインインが必要です', signing_in: 'サインインを待っています', unknown: 'まだ確かめていません' };
type MuseSignInState = { status: keyof typeof shown };

/** Museのサインイン。ログイン画面はこのPCの別の窓に開き、終わると状態が変わる。 */
export function MuseSignIn(props: ItemProps) {
  const state = createQuery<MuseSignInState>(() => admin(props.screen) ? path : undefined);
  const change = action();
  const waiting = () => state.data()?.status === 'signing_in';
  createLiveRefresh(waiting, () => void state.reload(), 3000);
  const send = (method: 'POST' | 'DELETE') => void change.run(() => api<MuseSignInState>(path, { method }), state.replace);
  return <Show when={state.data()}>{data => <>
    <Field name="サインイン">
      <span>{shown[data().status]}</span>
      <button type="button" class={css.btn} disabled={!props.screen.online || change.busy()} onClick={() => send('POST')}>
        {waiting() ? '窓をもう一度出す' : data().status === 'ok' ? 'サインインし直す' : 'Museにサインイン'}</button>
      <Show when={waiting()}>
        <button type="button" class={css.btn} disabled={!props.screen.online || change.busy()} onClick={() => send('DELETE')}>やめる</button></Show>
    </Field>
    <ActionState state={change} />
  </>}</Show>;
}
