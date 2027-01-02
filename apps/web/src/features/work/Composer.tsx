import { createEffect, createMemo, createSignal, createUniqueId, For, onCleanup, onSettled, Show, untrack } from 'solid-js';
import { Icon } from '../../Icon';
import type { ScreenProps } from '../../platform';
import { ComboBox } from '../../shell/ComboBox';
import { createCompletion } from '../../shell/Snippets';
import { draftFilesError, upload } from '../chat/conversation';
import { chatSuggestions, createMentions, token, type Mention, type Person } from '../chat/Mentions';
import { Glyph } from '../chat/MessageBody';
import { modelLabel } from '../modelAvailability';
import { action, createQuery } from '../operations/async';
import { DraftFiles } from '../chat/Files';
import { fileKey, MAX_WORDS, pasted } from '../operations/DeskFiles';
import type { Project } from '../tasks/model';
import type { Ref, Schema } from './api';
import { startsAt } from './Time';
import { displayName, Face } from './Face';
import { createFolderCheck, FolderInput, validateFolder } from './FolderInput';
import { RefChip, StoredFile } from './RefChip';
import { mentions, readers } from './rules';
import type { Draft, Work } from './store';
import css from './Composer.module.css';

type Thread = ReturnType<Work['chat']>;
type Choice = Schema['MemberChoice'];
type Settings = Pick<Schema['ChatStart'],'assignee'|'model'|'folder'>;
const saved = new WeakMap<File,Schema['AoidotsAttachment']>();
const pending = new WeakMap<Thread,{files:File[]; settings:Settings; retry?:{id:string; draft:Draft}}>();

export function sendKey(e:KeyboardEvent, composing:boolean) {
  return e.key==='Enter' && !e.defaultPrevented && !e.isComposing && !composing &&
    e.keyCode!==229 && !e.repeat && !e.altKey && !e.shiftKey;
}

function reference(item:Mention):Ref|undefined {
  const label=item.name.slice(0,300);
  if (item.type==='docs') return {kind:'doc',node_id:item.id,label};
  if (item.type==='task') return {kind:'task',task_id:item.id,label};
  if (item.type==='file') return {kind:'file',path:item.id,label};
}

function reason(choice:Choice) {
  return choice.off || (choice.back_at ? startsAt(choice.back_at) : '');
}

export function NewChat(props:ScreenProps & {compact?:boolean}) {
  return <Show when={props.work?.chat('new')} keyed>{chat=>
    <Composer {...props} route={{section:'work',id:'new'}} chat={chat}/>
  }</Show>;
}

export function Composer(props:ScreenProps & {chat:Thread; compact?:boolean}) {
  let field!:HTMLTextAreaElement, picker!:HTMLInputElement;
  let composing=false;
  const chat=untrack(()=>props.chat), work=untrack(()=>props.work!), draft=chat.draft;
  const fresh=()=>!props.route.id || props.route.id==='new';
  const stash=pending.get(chat)??{files:[],settings:{}};
  pending.set(chat,stash);
  const [settings,setSettings]=createSignal<Settings>(stash.settings);
  const [files,setFiles]=createSignal<File[]>(stash.files);
  const [details,setDetails]=createSignal(false);
  const [recipients,setRecipients]=createSignal(false);
  const [drag,setDrag]=createSignal(false);
  const [saving,setSaving]=createSignal(false);
  const [percent,setPercent]=createSignal(0);
  const request=action();
  const locked=()=>saving() || (fresh() && request.busy());
  const abort=new AbortController();
  onCleanup(()=>abort.abort());
  const choices=createQuery(()=>props.online?'members':undefined,()=>work.api.choices());
  const projects=createQuery<{projects:Project[]}>(()=>details() && props.online?'/api/projects':undefined);
  const folder=createFolderCheck(()=>fresh()?settings().folder??'':'',()=>props.online);
  const reply=createMemo(()=>draft().reply_to ? chat.messages().find(row=>row.id===draft().reply_to) : undefined);
  const replyLabel=()=>{
    const row=reply();
    return row ? displayName(row.handle,chat.members().find(m=>m.id===row.by)?.label,row.by)+' − '+row.text : '返信先の発言';
  };
  const available=createMemo(()=>[...choices.data()?.members??[],...choices.data()?.models??[]]
    .filter(c=>!c.disabled_by && !chat.members().some(m=>m.handle===c.handle)));
  const audience=createMemo(()=>{
    const value=draft();
    const makers=(value.refs??[]).flatMap(ref=>{
      const maker='made_id' in ref && ref.made_id && chat.detail()?.made?.find(m=>m.id===ref.made_id)?.member_id;
      return maker?[maker]:[];
    });
    const named=mentions(value.text,available().map(c=>c.handle))[0];
    const invited=available().filter(c=>(named.includes(c.handle) || (fresh() && c.id===settings().assignee)) && !c.off)
      .map(c=>({...c,id:'@'+c.handle,state:'ready' as const}));
    const people=[...chat.members(),...invited];
    const target=reply();
    const {now}=readers('owner',value.text,people,{to:fresh()?invited.map(m=>m.id):value.to??[],reply_to:target?target.by:null,makers});
    return people.filter(person=>now.includes(person.id));
  });
  function toggleRecipient(id:string) {
    const current=draft().to??[];
    const add=current.length?current:audience().filter(m=>!m.id.startsWith('@')).map(m=>m.id);
    patch({to:current.includes(id)?current.filter(m=>m!==id):[...new Set([...add,id])]});
  }
  function chooseReaders() {
    if (fresh()) {setDetails(value=>!value);return;}
    setRecipients(!recipients());
    onSettled(()=>document.getElementById(menuId+'-readers')?.querySelector('button')?.focus());
  }
  function configure(value:Settings) {
    request.clear();
    stash.settings={...stash.settings,...value};
    setSettings(stash.settings);
  }
  function patch(value:Partial<Draft>) {
    request.clear();
    chat.setDraft({...draft(),...value});
  }
  function attach(list:File[]) {
    if (locked()) return;
    const next=[...new Map([...stash.files,...list].map(file=>[fileKey(file),file])).values()];
    const existing=draft().attachments??[];
    const problem=draftFilesError(next) || (existing.length+next.length>12?'一度に添付できるファイルは12件までです。':'');
    if (problem) return request.setError(problem);
    request.clear();
    setFiles(stash.files=next);
  }
  const completion=createCompletion(true);
  const menuId=createUniqueId();
  const suggestions=createMentions({
    field:()=>field, session:()=>chat.detail()?.id??'', actor:()=>props.user?.id??'',
    project:()=>(fresh()?props.projectId:chat.detail()?.project_id)??undefined,
    idPrefix:menuId,menuClass:css.menu!,closeCompletion:completion.close,
    people:()=>{
      const people:Person[]=chat.members().filter(m=>m.handle!=='担当')
        .sort((a,b)=>Number(b.state==='running')-Number(a.state==='running'))
        .map(m=>({label:displayName(m.handle,m.label),handle:m.handle,detail:m.purpose || '参加中',joined:true}));
      if (people.length>1) people.push({label:'全員',detail:'参加者全員'});
      for (const c of available()) people.push({label:displayName(c.handle,c.label),handle:c.handle,detail:reason(c)||'送ると参加',disabled:!!c.off});
      return people;
    },
    replace:item=>{
      if (!reference(item)) return token(item)+' ';
      if ((draft().refs?.length??0)<20) return '';
      request.setError('指せるのは一度に20件までです。');
      return undefined;
    },
    select:(text,item)=>{
      const ref=item && reference(item);
      patch({text,...(ref && {refs:[...draft().refs??[],ref]})});
    },
  });
  const candidates=chatSuggestions(completion,suggestions);
  function search(el:HTMLTextAreaElement) {
    if (!composing) candidates.refresh(el);
  }
  function addMention() {
    field.focus();
    const before=field.value.slice(0,field.selectionStart);
    field.setRangeText(before && !/\s$/.test(before)?' @':'@',field.selectionStart,field.selectionStart,'end');
    patch({text:field.value});
    search(field);
  }
  function key(e:KeyboardEvent & {currentTarget:HTMLTextAreaElement}) {
    if (composing || candidates.key(e)) return;
    if (sendKey(e,composing)) {e.preventDefault();send();}
    else if (e.key==='Enter' && e.repeat) e.preventDefault();
  }
  const disabledChoice=()=>fresh() && (choices.data()?.members.some(row=>row.disabled_by && row.id===settings().assignee)
    || choices.data()?.models.some(row=>row.disabled_by && row.id===settings().model));
  const ready=()=>!disabledChoice() && props.online && !request.busy() && !folder.error() && (fresh() || !!chat.detail()) &&
    !!(draft().text.trim() || draft().refs?.length || draft().attachments?.length || files().length);
  function send() {
    if (!ready()) return;
    candidates.close();
    setRecipients(false);
    const original=draft(), start=fresh(), navigate=props.navigate;
    const selectedFiles=files(), options={...settings(),project_id:props.projectId??null};
    void request.run(async()=>{
      let value=original;
      if (start && options.folder?.trim()) {
        await validateFolder(options.folder.trim(),abort.signal);
        if (abort.signal.aborted) return;
      }
      if (selectedFiles.length) {
        setSaving(true);
        try {
          const attachments=[...original.attachments??[]];
          for (const file of selectedFiles) {
            let item=saved.get(file);
            if (!item) {
              const stored=await upload(file,undefined,abort.signal,setPercent);
              item={name:stored.name,path:stored.path!,size:file.size,mime_type:file.type||null};
              saved.set(file,item);
            }
            attachments.push(item);
          }
          value={...original,attachments};
          if (draft()!==original || abort.signal.aborted) return;
          setFiles(stash.files=[]);
        } finally { setSaving(false); }
      }
      if (start) {
        if (value!==original) chat.setDraft(value);
        const info=await work.start({...options,folder:options.folder?.trim()||null,text:value.text,refs:value.refs??[],attachments:value.attachments??[]});
        if (draft()===value) {
          chat.setDraft({text:''});
          stash.settings={};
        }
        return info.id;
      }
      const previous=stash.retry;
      const retry=previous && JSON.stringify(value)===JSON.stringify(previous.draft) &&
        chat.messages().some(row=>row.id===previous.id && row.failure);
      const failed=new Set(chat.messages().filter(row=>row.failure).map(row=>row.id));
      if (retry || value!==original) chat.setDraft({text:''});
      await (retry?chat.retry(previous.id):chat.send(value));
      onSettled(()=>{
        const row=chat.messages().find(m=>m.failure && (retry?m.id===previous.id:!failed.has(m.id)));
        const current=draft();
        if (row && !current.text && !current.attachments?.length && !current.refs?.length && !current.reply_to && !current.to?.length) {
          stash.retry={id:row.id,draft:value};
          chat.setDraft(value);
        }
      });
    },id=>{
      if (id) navigate('work',id);
      else field.focus({preventScroll:true});
    });
  }
  createEffect(()=>chat.messages(),rows=>{
    const retry=stash.retry;
    if (retry && rows.some(row=>row.client_message_id===retry.id && !row.sending && !row.failure)) {
      if (draft()===retry.draft) chat.setDraft({text:''});
      delete stash.retry;
    }
  });
  const choose=(items:Choice[]|undefined,current?:string|null)=>[{value:'',label:'おまかせ'},
    ...(items??[]).filter(c=>c.disabled_by?c.id===current:!c.off)
      .map(c=>({value:c.id,label:modelLabel(c.label,c.disabled_by),detail:c.disabled_by?c.handle:reason(c)||c.handle}))];
  return <div class={[css.composer,props.compact && css.compact]} data-new={fresh()?'yes':'no'}>
    <Show when={folder.busy() && !locked()}><small role="status">作業フォルダを確認中…</small></Show>
    <Show when={saving() || request.busy()}><small role="status">{saving()?'添付を保存中… '+percent()+'%':'送信中…'}</small></Show>
    <Show when={folder.error()}><div role="alert">{folder.error()}
      <button type="button" onClick={()=>{request.clear();setDetails(true);folder.reload();}}>もう一度確認</button>
    </div></Show>
    <Show when={request.error() && !folder.error()}><div role="alert">{request.error()}</div></Show>
    <Show when={!props.online}><small role="status">オフライン</small></Show>
    <Show when={details() || suggestions.trigger()}>
      <Show when={choices.busy() || projects.busy()}><small role="status">候補を読み込み中…</small></Show>
      <Show when={choices.error()}><span role="alert">{choices.error()}<button onClick={choices.reload}>再試行</button></span></Show>
    </Show>
    <div class={css.box} data-drag={drag()?'yes':'no'}
      onDragOver={e=>{if (e.dataTransfer?.types.includes('Files')) {e.preventDefault();setDrag(true);}}}
      onDragLeave={()=>setDrag(false)}
      onDrop={e=>{setDrag(false);if(e.dataTransfer?.files.length){e.preventDefault();attach([...e.dataTransfer.files]);}}}>
      <div class={css.chips}>
        <Show when={draft().reply_to}>
          <button disabled={locked()} aria-label="返信先を外す" onClick={()=>patch({reply_to:null})}>
            <Icon name="parent"/><span>{replyLabel()}</span> ×
          </button>
        </Show>
        <For each={draft().refs}>{ref=><RefChip target={ref} onRemove={()=>{
          if (!locked()) patch({refs:draft().refs!.filter(r=>r!==ref)});
        }}/>}</For>
        <For each={draft().attachments}>{item=><StoredFile file={item} onRemove={()=>{
          if (!locked()) patch({attachments:draft().attachments!.filter(a=>a!==item)});
        }}/>}</For>
        <DraftFiles files={files()} disabled={locked()} remove={file=>setFiles(stash.files=files().filter(f=>f!==file))}/>
      </div>
      {suggestions.list()}
      <textarea ref={field} rows={1} data-work-composer aria-label={fresh()?'頼むこと':'発言'}
        placeholder={props.compact?'新しいチャットを始める':fresh()?'何を頼みますか？':'続けて頼む'}
        value={draft().text} maxlength={MAX_WORDS} readonly={locked()}
        aria-autocomplete="list" aria-controls={candidates.menu()} aria-activedescendant={candidates.active()}
        onInput={e=>{
          if (!e.isComposing) search(e.currentTarget);
          patch({text:e.currentTarget.value});
        }}
        onFocus={e=>search(e.currentTarget)} onClick={e=>search(e.currentTarget)} onBlur={candidates.close}
        onCompositionStart={()=>{composing=true;candidates.close();}}
        onCompositionEnd={e=>{composing=false;search(e.currentTarget);}}
        onKeyDown={key} onPaste={e=>{
          if (!e.clipboardData) return;
          const list=[...e.clipboardData.files];
          const text=pasted(field,e.clipboardData.getData('text/plain'),files());
          if (text) list.push(text);
          if (list.length) { e.preventDefault();attach(list); }
        }}/>
      {completion.list()}
      <div class={css.tools}>
        <input type="file" multiple hidden ref={picker} onChange={e=>{
          attach([...e.currentTarget.files??[]]);e.currentTarget.value='';field.focus();
        }}/>
        <button class="icon" disabled={locked()} aria-label="ファイルを添付" title="ファイルを添付" onClick={()=>picker.click()}><Icon name="paperclip"/></button>
        <button class="icon" disabled={locked()} aria-label="担当や参照を追加" title="担当や参照を追加" onClick={addMention}>@</button>
        <Show when={fresh()}>
          <button class={css.more} aria-expanded={details()?'true':'false'} onClick={()=>setDetails(!details())}>詳しく <Icon name="chevron"/></button>
        </Show>
        <div class={css.readers} aria-live="polite" onFocusOut={e=>{
          if (!(e.relatedTarget instanceof Node && e.currentTarget.contains(e.relatedTarget))) setRecipients(false);
        }} onKeyDown={e=>{
          if (recipients() && e.key==='Escape') {
            e.preventDefault();setRecipients(false);field.focus();
          }
        }}>
          <For each={audience()}>{person=>
              <button disabled={locked()} onClick={chooseReaders}
                title={person.handle==='担当'?'担当を選んでいます':fresh()?'担当を選ぶ':'読む担当を追加'} aria-expanded={(fresh()?details():recipients())?'true':'false'}>
                <Face member={person}/>{person.handle!=='担当' && displayName(person.handle,person.label)}
                <Show when={person.hears==='asks' || (person.hears==='after' && person.state==='running')}>
                  {person.hears==='asks'?'（見に来た時）':'（この返事の後）'}
                </Show>
              </button>}
          </For>
          <Show when={recipients()}>
            <div id={menuId+'-readers'} role="group" aria-label="宛先を指定" class={css.menu}>
              <For each={chat.members()}>{person=>
                <button aria-pressed={draft().to?.includes(person.id)?'true':'false'} onClick={()=>toggleRecipient(person.id)}>
                  <Face member={person}/>{displayName(person.handle,person.label)}<span>{draft().to?.includes(person.id)?'指定済み':'追加'}</span>
                </button>}
              </For>
              <button onClick={()=>{setRecipients(false);field.focus();}}>閉じる</button>
            </div>
          </Show>
        </div>
        <button class={[css.send,'primary']} disabled={!ready()} aria-label="送信" title="送信（Enter）"
          aria-keyshortcuts="Enter" onClick={send}><Glyph icon="send"/></button>
      </div>
    </div>
    <Show when={fresh() && details()}>
      <div class={css.settings}>
        <ComboBox showLabel label="担当" value={settings().assignee??''} options={choose(choices.data()?.members,settings().assignee)}
          disabled={locked()} change={v=>configure({assignee:v||null})}/>
        <ComboBox showLabel label="モデル" value={settings().model??''} options={choose(choices.data()?.models,settings().model)}
          disabled={locked()} change={v=>configure({model:v||null})}/>
        <label for={menuId+'-folder'}>フォルダ</label>
        <FolderInput id={menuId+'-folder'} value={settings().folder??''} disabled={locked()} online={props.online}
          projects={projects.data()?.projects??[]} invalid={!!folder.error()} change={path=>configure({folder:path||null})}/>
      </div>
      <Show when={projects.error()}><span role="alert">{projects.error()}<button onClick={projects.reload}>再試行</button></span></Show>
    </Show>
  </div>;
}
