import { ComboBox } from '../../shell/ComboBox';
import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { api, message } from '../../platform';
import { segment } from './conversation';
import { referenceCommands, referenceHints } from './Mentions';
import { ComposerDialog } from './ComposerActions';
import style from './chat.module.css';

export const actions = {
  help:'aoitalk_help', inbox:'work_intake', search:'web_search', image:'image_generation',
  db:'project_db_update', progress:'project_progress_review', tasks:'task_update', wbs:'wbs_sync',
} as const;
export type Action = keyof typeof actions;
export type AppChoice = {id:string; name:string; target:string; key:string};
interface App {id:string; name:string; default_target_key?:string}
interface Target {id:string; app_id:string; display_name:string; target_key:string}
export const labels = {
  help:'AoiTalkの使い方', inbox:'問い合わせ・依頼を整理', masking:'機密情報をマスキング',
  cloud:'クラウドに依頼',
  document:'XLSX手順書を作成・更新',template:'資料からテンプレートを作成',app:'Appを作成',macro:'マクロを作成',
  search:'Web検索',image:'画像生成',db:'案件情報Docsの更新',progress:'案件進捗を調査',tasks:'タスクを更新',
  wbs:'WBSの同期',project:'プロジェクトの文脈を切り替え',research:'Deep Researchを切り替え',
};
const builtins = Object.entries(labels);
const reserved = new Set([...Object.keys(labels),...Object.keys(referenceCommands),'weather_check','weekly_report']);
interface Skill {name:string;trigger_mode?:string}

// Arbitrary pasted text is never split into multiple commands. Only explicit
// menu choices and the product's reserved first-line forms can select a tool.
export function resolveCommand(text:string,selected:Action|undefined) {
  const trimmed = text.trim();
  const head = trimmed.split(/\r?\n/,1)[0]?.trim().toLowerCase() ?? '';
  // /masking と /cloud は本文の先頭に残し、サーバーが解釈する。
  if (/^\/(?:masking|cloud)(?:\s|$)/.test(head)) return {text:trimmed};
  const direct = /^\/help(?:\s|$)/.test(head) ? 'help' : head === '/inbox' ? 'inbox' : undefined;
  if (direct && selected && direct !== selected) return {text:trimmed,error:'複数の組み込みコマンドを同時には実行できません。'};
  const action = direct || selected;
  const content = direct === 'inbox' ? trimmed.slice(6).trim() :
    !direct && selected === 'help' ? ('/help ' + trimmed).trim() : trimmed;
  return {text:content,action};
}

export interface CommandListOptions {
  field:()=>HTMLTextAreaElement;
  extra?: [string, string][];
  idPrefix?: string;
}

export function createCommandList(
  text:()=>string,
  project:()=>string|undefined,
  choose:(name:string)=>void,
  options:CommandListOptions,
) {
  const extra = options?.extra ?? [];
  const idPrefix = options?.idPrefix ?? 'chat-command-';
  const [index,setIndex] = createSignal(0);
  const [hidden,hide] = createSignal(false);
  const [skills,setSkills] = createSignal<[string,string][]>([]);
  const trimmed = createMemo(() => text().trimStart());
  const token = createMemo(() => !hidden() && /^\/[^\s/]*$/u.test(trimmed()));
  const matches = createMemo(() => {
    if (!token()) return [];
    const prefix = trimmed().slice(1).toLowerCase();
    return [...extra,...builtins,...referenceHints,...skills()].filter(([name]) => name.toLowerCase().startsWith(prefix))
      .sort(([a],[b])=>Number(b===prefix)-Number(a===prefix));
  });
  createEffect(() => token() ? project() ?? '' : null, id => {
    setSkills([]);
    if (id === null) return;
    const controller = new AbortController();
    void api<{skills:Skill[]}>('/api/skills'+(id ? '?project_id='+segment(id):''),{signal:controller.signal}).then(data => {
      if (controller.signal.aborted) return;
      const names = new Set([...reserved,...extra.map(([name]) => name.toLowerCase())]);
      const commands:[string,string][] = [];
      for (const item of data.skills ?? []) {
        const name = item.name.trim().replace(/^\/+/, '');
        if (!name || /[\s/]/u.test(name) || names.has(name.toLowerCase()) || item.trigger_mode === 'auto') continue;
        names.add(name.toLowerCase());
        commands.push([name,'スキル']);
      }
      setSkills(commands);
    }).catch(() => { /* Built-ins continue working when skill discovery is unavailable. */ });
    return () => controller.abort();
  });
  function change() { hide(false); setIndex(0); }
  function pick(name:string) {
    hide(true);
    if (Object.hasOwn(referenceCommands,name)) {
      const field=options?.field?.();
      if (field && !field.readOnly) {
        field.value='/'+name+' ';
        field.dispatchEvent(new Event('input',{bubbles:true}));
        field.focus();
      }
    } else choose(name);
  }
  function key(e:KeyboardEvent,field:HTMLTextAreaElement) {
    const options = matches();
    if (!options.length || e.isComposing || e.keyCode === 229 || e.defaultPrevented || e.altKey || e.metaKey || e.ctrlKey || e.shiftKey) return;
    const current = options[index()] ?? options[0]!;
    if (e.key === 'Escape') hide(true);
    else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
      const at = (index() + (e.key === 'ArrowUp' ? -1 : 1) + options.length) % options.length;
      setIndex(at);
      document.getElementById(idPrefix+at)?.scrollIntoView?.({block:'nearest'});
    } else if (e.key === 'Enter' && !e.repeat && trimmed().toLowerCase() !== '/help') pick(current[0]);
    else if (e.key === 'Tab' || e.key === 'ArrowRight' && field.selectionStart === field.value.length &&
      field.selectionEnd === field.value.length) {
      if (trimmed().toLowerCase() === '/' + current[0].toLowerCase()) return;
      field.value = '/' + current[0];
      field.dispatchEvent(new Event('input',{bubbles:true}));
    } else return;
    e.preventDefault();
  }
  function list() {
    return <Show when={matches().length}><div class={style.commands} role="listbox" aria-label="チャットコマンド">
      <For each={matches()}>{([name,label],at) =>
        <button type="button" role="option" aria-selected={index() === at() ? 'true':'false'}
          id={idPrefix+at()} onMouseDown={e => e.preventDefault()} onClick={() => pick(name)}>
          <strong>/{name}</strong><span>{label}</span>
        </button>}
      </For>
    </div></Show>;
  }
  return {change,key,list};
}

export function AppPicker(props:{project:string|undefined;initial:string|undefined;choose:(value:AppChoice|null)=>void;close:()=>void}) {
  const [apps,setApps] = createSignal<App[]>([]);
  const [targets,setTargets] = createSignal<Target[]>([]);
  const [id,setId] = createSignal('');
  const [target,setTarget] = createSignal('');
  const [error,setError] = createSignal('');
  const [busy,setBusy] = createSignal(false);
  const scope = createMemo(() => props.project ? '?project_id='+segment(props.project) : '');
  const app = createMemo(() => apps().find(item => item.id === id()));
  const selected = createMemo(() => targets().find(item => item.id === target() && item.app_id === app()?.id));
  createEffect(() => ({query:scope(),initial:props.initial}), key => {
    const controller = new AbortController();
    setError(''); setApps([]); setId('');
    void api<{apps:App[]}>('/api/apps'+key.query,{signal:controller.signal}).then(data => {
      if (controller.signal.aborted) return;
      setApps(data.apps);
      if (key.initial && data.apps.some(item => item.id === key.initial)) setId(key.initial);
    }).catch(reason => { if (!controller.signal.aborted) setError(message(reason)); });
    return () => controller.abort();
  });
  createEffect(() => ({value:app(),query:scope()}),({value,query}) => {
    setTargets([]); setTarget(''); setBusy(false);
    if (!value) return;
    const controller = new AbortController();
    setBusy(true); setError('');
    void api<{targets:Target[]}>('/api/apps/'+segment(value.id)+'/targets'+query,{signal:controller.signal}).then(data => {
      if (controller.signal.aborted) return;
      const rows = data.targets.filter(row => row.app_id === value.id);
      setTargets(rows);
      setTarget((rows.find(row => row.target_key === value.default_target_key) ?? rows[0])?.id ?? '');
    }).catch(reason => { if (!controller.signal.aborted) setError(message(reason)); })
      .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  });
  return <ComposerDialog title="App context" close={props.close}>
    <div class={style.appOption}>App
      <ComboBox label="App" value={id()} change={value=>setId(value)}
        options={[{value:'',label:'未選択'}, ...apps().map(item=>({value:item.id,label:item.name}))]}/>
    </div>
    <div class={style.appOption}>対象
      <ComboBox label="対象" value={target()} disabled={busy() || !targets().length} change={value=>setTarget(value)}
        placeholder={busy() ? '読み込み中…' : '対象なし'} options={targets().map(row=>({value:row.id,label:row.display_name || row.target_key}))}/>
    </div>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <div class={style.dialogActions}>
      <button onClick={() => props.choose(null)}>指定を解除</button>
      <button class="primary" disabled={!selected() || busy()} onClick={() => {
        const row = selected(); const item = app();
        if (item && row) props.choose({id:item.id,name:item.name,target:row.id,key:row.target_key});
      }}>適用</button>
    </div>
  </ComposerDialog>;
}
