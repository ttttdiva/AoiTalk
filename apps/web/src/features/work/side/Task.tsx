import { For, Show } from 'solid-js';
import { api, ApiError } from '../../../platform';
import { Status } from '../../tasks/Controls';
import { pathId, person, priorities, schedule, statusLabel, type TaskDetail } from '../../tasks/model';
import { MessageBody } from '../../chat/MessageBody';
import type { SideProps } from '../Side';
import { Item, Resource } from './resource';
import { taskRef } from './resourcePoint';
import css from './resource.module.css';

async function load(id:string,signal:AbortSignal) {
  const task=await api<TaskDetail>('/api/tasks/'+pathId(id)+'?projection=panel',{signal});
  if (task?.id!==id || !task.title) throw new ApiError(502,'タスクを読み取れませんでした。');
  return task;
}

export default function Task(props:SideProps) {
  return <div class={css.panel}>
    <Resource screen={props.screen} id={props.id} quote={props.target?.quote} load={load}>{task=>{
      const target=taskRef(task);
      const status=task.effective_status??task.status;
      const detail=[task.project_name,priorities[task.priority],schedule(task),
        task.assignees?.map(person).join('、')].filter(Boolean).join('　');
      return <>
        <Item target={target} title>{task.title}</Item>
        <Item target={{...target,quote:statusLabel(status)+'　'+detail}}>
          <Status value={status}/>　{detail}
        </Item>
        <Show when={task.description} keyed>{text=>
          <Item target={{...target,quote:text}}><MessageBody text={text}/></Item>}
        </Show>
        <For each={task.subtasks}>{child=>
          <Item target={taskRef(child)}><Status value={child.status}/>　{child.title}</Item>}
        </For>
        <For each={task.comments}>{comment=>
          <Item target={{...target,quote:comment.content}}><small>{person(comment)}</small><MessageBody text={comment.content}/></Item>}
        </For>
      </>;
    }}</Resource>
  </div>;
}
