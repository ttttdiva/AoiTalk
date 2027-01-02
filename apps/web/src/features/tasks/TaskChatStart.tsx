import { createSignal, For, Show, onSettled, untrack } from 'solid-js';
import { ApiError } from '../../platform';
import type { Schema } from '../work/api';
import { FetchState, FormDialog } from './Controls';
import { useCommand, useLoad } from './data';
import { field, type TaskDetail, type Workspace } from './model';

function Options(props: {items: Schema['MemberChoice'][]}) {
  return <>
    <option value="">自動</option>
    <For each={props.items.filter(item => !item.disabled_by)}>{item =>
      <option value={item.id} disabled={!!item.off}>
        {item.label}{item.off ? '（' + item.off + '）' : item.back_at ? '（' + new Date(item.back_at).toLocaleString('ja-JP') + 'から）' : ''}
      </option>}
    </For>
  </>;
}

export default function TaskChatStart(props: {ctx: Workspace; task: TaskDetail; close: () => void}) {
  const submit = useCommand(() => props.ctx);
  const [assignee, setAssignee] = createSignal('');
  const work = untrack(() => props.ctx.work!);
  const choices = useLoad(() => 'choices', work.api.choices);

  function send(data: FormData, committed: () => void) {
    const task = props.task;
    const selected = field(data, 'assignee');
    const model = field(data, 'model');
    void submit.createRequest(async () => {
      const chat = await work.start({
        task_id: task.id, project_id: task.project_id, text: String(data.get('body') ?? ''),
        ...(selected ? {assignee: selected} : model && {model}),
      });
      if (!chat.id || chat.task_id !== task.id) throw new ApiError(502, 'このタスクのチャットを確認できません。');
      return chat.id;
    }, id => {
      committed();
      props.close();
      onSettled(() => { props.ctx.navigate('work', id); });
    });
  }
  return <FormDialog inline hideHeading ctx={props.ctx} title="チャットで頼む" submit="頼む" busy={submit.busy()}
    error={submit.error()} close={props.close} save={send}>
    <label>追加の指示（任意）<textarea name="body" rows={3} maxlength={100000}/></label>
    <Show when={!props.ctx.online}><span role="status">オフライン</span></Show>
    <FetchState query={choices}/>
    <Show when={choices.data()}>{list => <>
      <label>担当<select name="assignee" value={assignee()} onChange={event => setAssignee(event.currentTarget.value)}>
        <Options items={list().members}/>
      </select></label>
      <Show when={!assignee() && list().models.some(item => !item.disabled_by)}><label>モデル<select name="model">
        <Options items={list().models}/>
      </select></label></Show>
    </>}</Show>
  </FormDialog>;
}
