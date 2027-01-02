import { createSignal, Show } from 'solid-js';
import { Choice } from '../../Choice';
import { api, ApiError, json } from '../../platform';
import { taskOperation, useCommand } from './data';
import { FormDialog } from './Controls';
import { pathId, schedule, scheduleDisplay, type Occurrence, type Workspace } from './model';
import s from './tasks.module.css';

export const scheduleModes = [{value:'single',label:'この回のみ'},{value:'future',label:'この回と以降の予定'}] as const;

export function canCancelOccurrence(row?: Occurrence): row is Occurrence {
  return !!row && !!row.updated_at && !!row.start_at && (
    row.source_kind === 'recurrence' ||
    row.source_kind?.startsWith('ro:') ||
    row.source_kind?.startsWith('recurrence_override:')
  );
}

export async function saveSchedule(row:Occurrence,changes:Record<string,unknown>,commit:ReturnType<typeof taskOperation>) {
  if(!Object.keys(changes).length)return;
  if(row.source_kind==='task') {
    if(!row.task_updated_at)throw new ApiError(409,'予定を再読み込みしてください。');
    await commit({action:'update',task_id:row.task_id,expected_updated_at:row.task_updated_at,changes});
  } else await api('/api/task-occurrences/'+pathId(row.id),json('PATCH',changes));
}

export function CancelOccurrence(props: {
  ctx: Workspace; row: Occurrence; close: () => void; saved: () => void;
}) {
  const action = useCommand(() => props.ctx);
  const [mode, setMode] = createSignal<'single' | 'future'>('single');
  const anchor = () => props.row.original_start_at || props.row.start_at;
  return <FormDialog danger ctx={props.ctx} title="繰り返し予定の削除" submit={mode() === 'single' ? '今回だけ削除' : '今回以降を削除'}
    close={props.close} busy={action.busy()} error={action.error()}
    save={(_, committed) => {
      const row = props.row;
      const scope = mode();
      void action.createRequest(async () => {
        const response = await api<{task_id:string;occurrence_id:string;mode:string}>(
          '/api/task-occurrences/' + pathId(row.id) + '/cancel',
          json('POST',{task_id:row.task_id,mode:scope,original_start_at:anchor(),expected_updated_at:row.updated_at}));
        if (response.task_id !== row.task_id || response.occurrence_id !== row.id || response.mode !== scope)
          throw new ApiError(502,'反映結果を確認できません。一覧を再読み込みしてください。');
      }, () => { committed(); props.close(); props.saved(); });
    }}>
    <strong>{props.row.title}</strong>
    <p>{schedule(props.row)}</p>
    <div class={s.row}>削除する範囲
      <Choice label="削除する範囲" disabled={action.busy()} value={mode()}
        options={[{value:'single',label:'今回だけ'},{value:'future',label:'今回以降'}]}
        onChange={value=>setMode(value==='future'?'future':'single')}/>
    </div>
    <Show when={mode() === 'future'}>
      <p>元の開始日時 {scheduleDisplay(anchor(), props.row.all_day)} 以降が対象です。別の日に移動した予定も元の日時で判定します。</p>
    </Show>
    <p>タスク本体と記録済みの作業時間は残ります。</p>
  </FormDialog>;
}
