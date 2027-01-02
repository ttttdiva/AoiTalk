import { Icon } from '../../Icon';
import { createSignal, For, onSettled, Show } from 'solid-js';
import { api, ApiError, json } from '../../platform';
import { showAttributePicker } from './attributePicker';
import { useCommand } from './data';
import { pathId, resourceColor, type Space, type Tag, type Task, type Workspace } from './model';
import { palette } from './TaskLayout';
import css from './TaskTags.module.css';

export type TagTarget = { task:Task; tag:Tag & {space_id?:string}; anchor:HTMLButtonElement };

export function TaskTags(props:{task:Task;active:TagTarget|undefined;detail?:boolean;disabled?:boolean;manage?:boolean;detach?:((id:string)=>void)|undefined;open:(target:TagTarget)=>void}) {
  return <span class={css.tags} data-detail={props.detail?"yes":undefined}>
    <For each={props.detail ? props.task.tags : props.task.tags?.slice(0,3)}>{tag =>
      <span class={css.unit} style={{'--tag-color':resourceColor(tag.color)}}>
        <Show when={props.manage !== false} fallback={<span class={css.chip} title={tag.name}>{tag.name}</span>}>
          <button type="button" class={css.chip} title={props.detail ? tag.name+' のタグ定義を管理' : tag.name}
            aria-label={'タグ「' + tag.name + '」の操作'} disabled={!!props.disabled}
            aria-expanded={props.active?.task.id === props.task.id && props.active?.tag.id === tag.id ? 'true' : 'false'}
            onClick={e => props.open({task:props.task,tag,anchor:e.currentTarget})}>{tag.name}</button>
        </Show>
        <Show when={props.detach}>
          <button class={css.detach} type="button" disabled={!!props.disabled} title="このタスクから外す"
            aria-label={'「'+tag.name+'」をこのタスクから外す'} onClick={()=>props.detach?.(tag.id)}><Icon name="close"/></button>
        </Show>
      </span>}
    </For>
    <Show when={!props.detail && (props.task.tags?.length ?? 0)>3}>
      <small title={props.task.tags?.slice(3).map(tag=>tag.name).join('、')}>＋{(props.task.tags?.length ?? 0)-3}</small>
    </Show>
  </span>;
}

export function TagOptions(props:{
  ctx:Workspace;target:TagTarget;spaces:Space[];editable:boolean;
  close:()=>void;reload:()=>void;filter?:(name:string)=>void;
}) {
  const tag = () => props.target.tag;
  const command = useCommand(() => props.ctx);
  const [name,setName] = createSignal(() => tag().name);
  const [color,setColor] = createSignal(() => resourceColor(tag().color) ?? '');
  const [deleting,setDeleting] = createSignal(false);
  const changed = () => name().trim() !== tag().name || color() !== (resourceColor(tag().color) ?? '');
  // Tags are owned by the space. Project write access alone cannot grant permission to rename or delete.
  const writable = () => {
    const spaceId = tag().space_id ?? props.ctx.projects.find(p => p.id === props.target.task.project_id)?.space_id;
    return props.editable && props.spaces.some(s => s.id === spaceId && s.can_write);
  };
  let panel!:HTMLDivElement;
  // Popover (top layer) like the tag picker itself, so the editor opens in
  // front of it instead of behind it.
  onSettled(() => showAttributePicker(panel,props.target.anchor,()=>{ if (!command.busy()) props.close(); }));
  function save(remove=false) {
    if (command.busy() || !writable() || (!remove && (!changed() || !name().trim()))) return;
    const current = tag();
    const path = '/api/tags/' + pathId(current.id);
    void command.createRequest(async () => {
      if (remove) return api(path,{method:'DELETE'});
      const patch = {
        ...(name().trim() !== current.name && {name:name().trim()}),
        ...(color() !== (resourceColor(current.color) ?? '') && {color:color() || null}),
      };
      const result = await api<Tag>(path,json('PATCH',patch));
      if (result?.id !== current.id) throw new ApiError(502,'タグの保存を確認できません。');
    }, () => { props.close(); props.reload(); });
  }
  return <div ref={panel} class={css.panel} data-keep-picker role="group" aria-label={'タグ「' + tag().name + '」'}>
    <Show when={props.filter}><button type="button" class={css.filter} disabled={command.busy()} onClick={() => {
      props.close();
      props.filter?.(tag().name);
    }}>「{tag().name}」で絞り込む</button></Show>
    <Show when={writable()}>
      <form onSubmit={event => {event.preventDefault();save();}}>
        <fieldset disabled={command.busy()}>
          <label>タグ名<input data-autofocus onKeyDown={e=>{
            if(e.key==='Enter' && (e.isComposing || e.keyCode===229 || e.repeat))e.preventDefault();
          }} required maxlength={100} value={name()} onInput={e => setName(e.currentTarget.value)}/></label>
          <div class={css.palette}>
            <For each={palette}>{value =>
              <button type="button" aria-label={value} style={{'background-color':value}}
                aria-pressed={color().toUpperCase() === value ? 'true' : 'false'} onClick={() => setColor(value)}/>}
            </For>
          </div>
          <div class={css.row}>
            <input type="color" aria-label="タグのカスタムカラー" value={color() || palette[0]} onInput={e => setColor(e.currentTarget.value)}/>
            <button type="button" disabled={!color()} onClick={() => setColor('')}>色なし</button>
            <button class="primary" type="submit" disabled={!changed() || !name().trim()}>保存</button>
          </div>
          <Show when={deleting()} fallback={<button class={css.danger} type="button" onClick={() => setDeleting(true)}>タグ定義を削除</button>}>
            <p>このスペースのすべてのタスクから「{tag().name}」を削除します。</p>
            <div class={css.row}>
              <button type="button" onClick={() => setDeleting(false)}>キャンセル</button>
              <button type="button" class={css.danger} onClick={() => save(true)}>削除する</button>
            </div>
          </Show>
        </fieldset>
      </form>
    </Show>
    <Show when={command.error()}><p role="alert" class={css.danger}>{command.error()}</p></Show>
  </div>;
}
