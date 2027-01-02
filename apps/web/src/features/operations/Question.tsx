import { Match, Show, Switch } from 'solid-js';

import css from './dots.module.css';
import { Pick } from './parts';
import type { Pending } from './protocol';
import { DecisionBox, type Controller } from './SessionRequests';

/** AoiDotsが操作の前に出す確認。選ぶだけのものは番号つき、文を直せるものは専用の欄で出す。 */
export function SessionQuestion(props: { request: Pending; state: Controller; answered: (text: string) => void; bare?: boolean }) {
  const item = () => props.request.item;
  const tool = () => { const value = item(); return value.kind === 'tool' && value; };
  const question = () => { const value = item(); return value.kind === 'question' && !value.multiple && value; };
  const send: Controller['answer'] = (request, decision) => {
    if (!props.state.answer(request, decision)) return false;
    props.answered(decision.action === 'cancel' ? '中止' : decision.action === 'submit' ? decision.choices[0] ?? decision.text : '許可');
    return true;
  };
  return <div class={props.bare ? css.fieldset : css.q}>
    <Switch fallback={<DecisionBox request={props.request} answer={send} />}>
      <Match when={tool()}>{value => <>
        <Show when={!props.bare}><h3>{value().name}を実行してよいですか？</h3></Show>
        <p>{value().description}</p>
        <Show when={Object.keys(value().args).length}><pre class={css.code}>{JSON.stringify(value().args, null, 2)}</pre></Show>
        <Pick options={[...(value().once ? [{ value: 'once', label: '今回だけ許可' }] : []),
          ...(value().session ? [{ value: 'session', label: 'この会話中は許可' }] : []), { value: 'no', label: '許可しない' }]}
          choose={choice => send(props.request, { action: choice === 'once' ? 'approve' : choice === 'session' ? 'session' : 'cancel' })} />
      </>}</Match>
      <Match when={question()}>{value => <>
        <Show when={!props.bare}><h3>{value().question}</h3></Show>
        <Pick options={value().choices.map(choice => ({ value: choice, label: choice }))}
          choose={choice => send(props.request, { action: 'submit', text: '', choices: [choice] })}
          write={value().free ? text => send(props.request, { action: 'submit', text, choices: [] }) : undefined}
          answerLabel={value().choices.length ? 'その他の回答' : '回答'} />
        <div class={css.opts}><button type="button" class={css.ghost} onClick={() => send(props.request, { action: 'cancel' })}>回答しない</button></div>
      </>}</Match>
    </Switch>
  </div>;
}
