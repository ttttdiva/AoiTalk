import { createSignal, For, onSettled, Show } from 'solid-js';
import { SingleDateField } from '../../DateField';
import { ApiError, json, type ScreenProps } from '../../platform';
import { createDraftGuard, Feedback, Modal, operations } from './Controls';
import { checkedApi } from './locations';
import css from './files.module.css';
import record from './Records.module.css';

type Table = {id:string; name:string; description:string|null; updated_at:string; schema_version:number};
type Field = {id:string; label:string; key:string; fieldType:string; isTitle:boolean; isDue:boolean; updatedAt:string};
type Row = {id:string; updatedAt:string; values:Record<string,unknown>};
type Detail = {table:Table; fields:Field[]; rows:Row[]; more:boolean};
type Edit = {kind:'table'} | {kind:'field'; field?:Field} | {kind:'row'; row?:Row; field?:Field};
const types: Record<string,string> = {text:'テキスト', long_text:'長文', number:'数値', date:'日付', select:'選択',
  multi_select:'複数選択',checkbox:'チェック',url:'URL',file:'ファイル'};

function show(value:unknown) {
  return value == null ? '' : Array.isArray(value) ? value.join('、') :
    typeof value === 'object' ? JSON.stringify(value) : String(value);
}

function readValue(field:Field, raw:FormDataEntryValue|null) {
  if (field.fieldType === 'checkbox') return raw !== null;
  const value = String(raw ?? '');
  if (!value) return null;
  if (field.fieldType === 'number') {
    if (!Number.isFinite(Number(value))) throw new ApiError(422,'数値を入力してください。');
    return Number(value);
  }
  if (field.fieldType === 'multi_select') return value.split(/[、,]/).map(s=>s.trim()).filter(Boolean);
  return value;
}

function Cell(props:{field:Field; row?:Row|undefined}) {
  const value = () => props.row?.values[props.field.key];
  return <label>{props.field.label}
    <Show when={props.field.fieldType === 'long_text'} fallback={
      <Show when={props.field.fieldType === 'checkbox'} fallback={
        <Show when={props.field.fieldType === 'date'} fallback={
          <input name={props.field.id} type={['number','url'].includes(props.field.fieldType) ? props.field.fieldType : 'text'}
            step="any" defaultValue={show(value())}/>
        }>
          <SingleDateField label={props.field.label} name={props.field.id} defaultValue={show(value())} />
        </Show>
      }>
        <input name={props.field.id} type="checkbox" defaultChecked={value() === true}/>
      </Show>
    }>
      <textarea rows={5} name={props.field.id} defaultValue={show(value())}/>
    </Show>
  </label>;
}

function version(value:string) {
  if (!value) throw new ApiError(409,'更新日時を確認できません。再読み込みしてください。');
  return '?' + new URLSearchParams({expected_updated_at:value});
}

export default function Records(props:{nav:ScreenProps; project:string; tableId:string|undefined; writable:boolean;
  close:()=>void; created:(id:string)=>void; refresh:()=>void}) {
  const [data,setData] = createSignal<Detail>();
  const [page,setPage] = createSignal(0);
  const [edit,setEdit] = createSignal<Edit|undefined>(():Edit|undefined => props.tableId ? undefined : {kind:'table'});
  const [dirty,setDirty] = createSignal(false);
  const task = operations();
  const allow = createDraftGuard(guard => props.nav.registerGuard(guard),dirty);
  const base = () => '/api/projects/' + encodeURIComponent(props.project) + '/records';
  const url = () => base() + '/' + encodeURIComponent(props.tableId || '');
  const disabled = () => !props.writable || task.busy() || !props.nav.online;
  const close = () => { if (!task.busy() && allow()) props.close(); };
  function cancelEdit() {
    if (task.busy() || !allow()) return;
    setDirty(false);
    if (!props.tableId) props.close();
    else setEdit(undefined);
  }
  async function read(signal:AbortSignal, offset:number) {
    const result = await checkedApi<Detail>(url()+'?limit=100&offset='+offset,{signal,cache:'no-store'});
    if (signal.aborted) return;
    if (result.table?.id !== props.tableId || !Array.isArray(result.fields) || !Array.isArray(result.rows))
      throw new ApiError(502,'表を確認できません。');
    setData(result);
    setPage(offset);
  }
  function load(offset:number) {
    void task.createOperation(signal => read(signal,offset));
  }
  onSettled(() => {
    const release = props.nav.registerGuard(() => !task.busy());
    if (props.tableId) load(0);
    return release;
  });
  async function changed(signal:AbortSignal, offset=page()) {
    setDirty(false);
    setEdit(undefined);
    props.refresh();
    setData(undefined);
    await read(signal,offset);
  }
  function save(target:Edit, form:FormData) {
    if (disabled()) return;
    let created: string | undefined;
    void task.createOperation(async signal => {
      const detail = data();
      if (target.kind === 'table') {
        const body = {name:String(form.get('name')).trim(),description:String(form.get('description') || '') || null};
        if (!props.tableId) {
          const reply = await checkedApi<{table:Table}>(base(),{...json('POST',body),signal});
          if (!reply.table?.id || signal.aborted) return;
          setDirty(false);
          props.refresh();
          created = reply.table.id;
          return;
        }
        if (!detail) return;
        await checkedApi(url()+version(detail.table.updated_at),{...json('PATCH',body),signal});
      } else if (detail && target.kind === 'field') {
        const body = {label:String(form.get('name')).trim(),field_type:String(form.get('kind')),
          is_title:form.has('title'), is_due:form.has('due')};
        const field = target.field;
        const suffix = field ? '/'+encodeURIComponent(field.id)+version(field.updatedAt) : '';
        await checkedApi(url()+'/fields'+suffix,{...json(field ? 'PATCH' : 'POST',body),signal});
      } else if (detail && target.kind === 'row') {
        const fields = target.field ? [target.field] : detail.fields;
        const values = Object.fromEntries(fields.map(field=>[field.key,readValue(field,form.get(field.id))]));
        const suffix = target.row ? '/'+encodeURIComponent(target.row.id)+version(target.row.updatedAt) : '';
        await checkedApi(url()+'/rows'+suffix,{...json(target.row ? 'PATCH':'POST',
          {values,schema_version:detail.table.schema_version}),signal});
      } else return;
      await changed(signal);
    }).then(() => { if (created) props.created(created); });
  }
  function remove(label:string,suffix:string,stamp:string) {
    if (disabled() || !window.confirm('「'+label+'」を削除しますか？')) return;
    let deleted = false;
    void task.createOperation(async signal => {
      await checkedApi(url()+suffix+version(stamp),{method:'DELETE',signal});
      if (!suffix) {
        props.refresh();
        setDirty(false);
        deleted = true;
      } else {
        const previous = suffix.startsWith('/rows/') && data()?.rows.length === 1 && page() >= 100;
        await changed(signal,previous ? page()-100 : page());
      }
    }).then(() => { if (deleted) props.close(); });
  }
  const caption=(target:Edit)=>target.kind === 'table' ? props.tableId ? '表の設定' : 'レコード表を作成' :
        target.kind === 'field' ? target.field ? '列を編集' : '列を追加' : target.row ? 'セルを編集' : '行を追加';
  function editor(target:Edit) {
    let form!:HTMLFormElement;
    onSettled(()=>{
      const initial=form.querySelector<HTMLInputElement|HTMLTextAreaElement>('input,textarea');
      initial?.focus({preventScroll:true});
      if(initial?.type==='text')initial.select();
    });
    return (
        <form ref={form} class={css.form} onInput={() => setDirty(true)} onChange={() => setDirty(true)}
          onSubmit={event => {event.preventDefault();save(target,new FormData(event.currentTarget));}}>
          {target.kind === 'table' ? <>
            <label>表の名前<input data-initial-field name="name" required maxlength={200} defaultValue={data()?.table.name || ''}/></label>
            <label>説明<textarea name="description" defaultValue={data()?.table.description || ''}/></label>
            <Show when={data()}>{item =>
              <button type="button" class={css.danger} disabled={disabled()} onClick={() =>
                remove(item().table.name,'',item().table.updated_at)}>表を削除</button>}
            </Show>
          </> : target.kind === 'field' ? <>
            <label>列名<input data-initial-field name="name" required maxlength={200} defaultValue={target.field?.label || ''}/></label>
            <label>種類<select name="kind"><For each={Object.entries(types)}>{([key,label]) =>
              <option selected={target.field?.fieldType===key} value={key}>{label}</option>}</For></select></label>
            <label><input type="checkbox" name="title" defaultChecked={target.field?.isTitle || false}/>タイトル列</label>
            <label><input type="checkbox" name="due" defaultChecked={target.field?.isDue || false}/>期限列</label>
            <Show when={target.field && !target.field.isTitle && target.field}>{field =>
              <button type="button" disabled={disabled()} class={css.danger} onClick={() =>
                remove(field().label,'/fields/'+encodeURIComponent(field().id),field().updatedAt)}>列を削除</button>}
            </Show>
          </> : <For each={target.field ? [target.field] : data()?.fields}>{field => <Cell field={field} row={target.row}/>}</For>}
          <Feedback state={task}/>
          <div class={css.buttons}><button type="button" disabled={task.busy()} onClick={cancelEdit}>キャンセル</button>
            <button class="primary" disabled={disabled()}>保存</button>
          </div>
        </form>
    );
  }
  return <>
    <Show when={props.tableId}>
      <Modal title={data()?.table.name || 'レコード表'} large close={()=>edit()?cancelEdit():close()}>
        <Show when={!edit()} fallback={<Show when={edit()} keyed>{target=>
          <section class={record.editor} aria-label={caption(target)}>
            <h3>{caption(target)}</h3>
            {editor(target)}
          </section>}
        </Show>}>
        <Feedback state={task}/>
        <div class={css.buttons}>
          <button disabled={task.busy() || !props.nav.online} onClick={() => load(page())}>再試行</button>
          <Show when={props.writable && data()}>
            <button disabled={disabled()} onClick={() => setEdit({kind:'table'})}>表の設定</button>
            <button disabled={disabled()} onClick={() => setEdit({kind:'field'})}>列を追加</button>
            <button class="primary" disabled={disabled()} onClick={() => setEdit({kind:'row'})}>行を追加</button>
          </Show>
        </div>
        </Show>
        <Show when={data()}>{result => <>
          <Show when={result().table.description}><p>{result().table.description}</p></Show>
          <div class={css.recordGrid}>
            <table aria-label={result().table.name}>
              <thead><tr><th scope="col">行</th>
                <For each={result().fields}>{field =>
                  <th scope="col"><button disabled={disabled() || !!edit()} onClick={() => setEdit({kind:'field',field})}>
                    {field.label}<small>{types[field.fieldType] || field.fieldType}</small></button></th>}
                </For>
              </tr></thead>
              <tbody><For each={result().rows}>{(row,index) =>
                <tr><th scope="row">{page()+index()+1}
                  <Show when={props.writable}>
                    <button disabled={disabled() || !!edit()} aria-label={(page()+index()+1)+'行目を削除'} onClick={() =>
                      remove((page()+index()+1)+'行目','/rows/'+encodeURIComponent(row.id),row.updatedAt)}>削除</button>
                  </Show>
                </th>
                <For each={result().fields}>{field =>
                  <td><button disabled={disabled() || !!edit()} aria-label={(page()+index()+1)+'行目 '+field.label}
                    onClick={() => setEdit({kind:'row',row,field})}>
                    {field.fieldType==='checkbox' ? row.values[field.key] === true ? '✓':'—' : show(row.values[field.key]) || '—'}
                  </button></td>}
                </For></tr>}
              </For></tbody>
            </table>
            <Show when={!result().rows.length}><p>このページには行がありません。</p></Show>
          </div>
          <div class={css.buttons}>
            <button disabled={!!edit() || task.busy() || page()===0} onClick={() => load(page()-100)}>前の100件</button>
            <span>{page()+Number(result().rows.length>0)}〜{page()+result().rows.length}件</span>
            <button disabled={!!edit() || task.busy() || !result().more} onClick={() => load(page()+100)}>次の100件</button>
          </div>
        </>}</Show>
      </Modal>
    </Show>
    <Show when={!props.tableId && edit()} keyed>{target =>
      <Modal title={caption(target)} close={cancelEdit}>{editor(target)}</Modal>}
    </Show>
  </>;
}
