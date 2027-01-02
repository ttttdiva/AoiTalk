import { createMemo, For, Match, Show, Switch } from 'solid-js';
import type { ScreenProps } from '../../platform';
import { Career } from './Career';
import { Documents } from './Documents';
import { Facts } from './Facts';
import { Finance } from './Finance';
import { HealthScreen } from './health/HealthScreen';
import { Ledger } from './Ledger';
import blue from '../../styles/blue.module.css';
import s from './personal.module.css';

const sections = [
  ['profile','基本情報'], ['deadline','期限'], ['inventory','在庫'], ['finance','家計簿'], ['career','職歴'], ['documents','書類'], ['health','健康'],
  ['drafts','記帳候補'], ['reminders','個人通知'], ['history','台帳履歴'],
] as const;

export default function Screen(props: ScreenProps) {
  const identity = createMemo(() => props.capabilities?.profile === 'personal' && props.user?.id);
  const active = () => props.route.id === 'ledger' ? props.route.sub || 'deadline' : props.route.id || 'profile';
  const finance = () => props.route.id === 'finance';
  function open(key: string) {
    if (key === 'profile') props.navigate('personal');
    else if (key === 'finance' || key === 'career' || key === 'documents' || key === 'health') props.navigate('personal',key);
    else props.navigate('personal','ledger',key);
  }
  return <Show when={identity()} keyed fallback={<p role="alert">本人用の画面を開けません。</p>}>{_owner =>
    <section class={finance() ? `${s.work} ${blue.accentBlue}` : s.work}>
      <header class={s.bar}>
        <h1>ユーザー情報</h1>
        <div class={s.switches} role="group" aria-label="ユーザー情報の種類">
          <For each={sections}>{([key,label]) =>
            <button aria-pressed={active() === key ? 'true' : 'false'} onClick={() => open(key)}>{label}</button>
          }</For>
        </div>
        <span class={s.small}>{props.user?.display_name || props.user?.username} のみ</span>
      </header>
      <div class={finance() ? `${s.content} ${s.wide}` : s.content}>
        <Switch fallback={<Facts ctx={props}/>}>
          <Match when={props.route.id === 'ledger'}><Ledger ctx={props}/></Match>
          <Match when={props.route.id === 'career'}><Career ctx={props}/></Match>
          <Match when={props.route.id === 'finance'}><Finance ctx={props}/></Match>
          <Match when={props.route.id === 'documents'}><Documents ctx={props}/></Match>
          <Match when={props.route.id === 'health'}><HealthScreen ctx={props}/></Match>
        </Switch>
      </div>
    </section>
  }</Show>;
}
