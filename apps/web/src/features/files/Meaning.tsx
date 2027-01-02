import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import type { components } from '../../openapi';
import { api, ApiError, apiUrl, json } from '../../platform';
import { Feedback, Modal, operations } from './Controls';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { parent, sourceRoot, type Location } from './locations';
import css from './files.module.css';

type Hit = components['schemas']['MediaUnifiedHit'];
type Results = components['schemas']['MediaUnifiedSearchResponse'];
type Status = components['schemas']['FilesIndexStatusResponse'];
type Settings = components['schemas']['FilesIndexSettingsResponse'];
type Entries = components['schemas']['FilesIndexEntriesResponse'];
type Rules = components['schemas']['FilesIndexOwnerRules'];
type FileHit = {path:string; positions:Hit[]};

export function fileHits(data: Results, location: Location, under:boolean):FileHit[] {
  const groups = new Map<string,FileHit>();
  const {source,path} = location;
  if (source.kind !== 'user' && source.kind !== 'workspace') return [];
  const root = sourceRoot(source);
  for (const hit of data.results) {
    const loc = hit.files_location;
    if (!loc || hit.target_kind !== 'files') continue;
    if (source.kind === 'user' ? loc.scope !== 'user' || loc.project_id :
      loc.scope !== 'project' || loc.project_id !== source.id) continue;
    const relative = loc.relative_path.replaceAll('\\','/');
    if (loc.path.replaceAll('\\','/') !== root + '/' + relative ||
      relative.split('/').some(v => !v || v === '.' || v === '..' || v.includes(':'))) continue;
    if (under && path && !relative.startsWith(path+'/')) continue;
    const group = groups.get(relative) ?? {path:relative,positions:[] as Hit[]};
    group.positions.push(hit);
    groups.set(relative, group);
  }
  for (const row of groups.values()) row.positions.sort((a,b) => b.score-a.score);
  return [...groups.values()].sort((a,b) => b.positions[0]!.score-a.positions[0]!.score);
}

function original(hit:Hit, project:string | null) {
  if (!hit.unit_id || ['.','..'].includes(hit.unit_id)) return;
  const projectQuery = project ? '?' + new URLSearchParams({project_id:project}) : '';
  const position = hit.page_number && hit.page_number > 0 ? '#page='+hit.page_number :
    hit.start_seconds != null && hit.start_seconds >= 0 ? '#t='+hit.start_seconds+
      (hit.end_seconds && hit.end_seconds > hit.start_seconds ? ','+hit.end_seconds : '') : '';
  return apiUrl('/api/search/media/'+encodeURIComponent(hit.unit_id)+'/content'+projectQuery)+position;
}

function patterns(value:FormDataEntryValue|null) {
  return String(value || '').split('\n').map(line => line.trim()).filter(Boolean);
}

export default function Meaning(props:{location:Location; initial:string; close:()=>void; visit:(path:string)=>void}) {
  const [status,setStatus] = createSignal<Status>();
  const [settings,setSettings] = createSignal<Settings>();
  const [entries,setEntries] = createSignal<Entries>();
  const [results,setResults] = createSignal<Results>();
  const [under,setUnder] = createSignal(true);
  const [phrase,setPhrase] = createSignal(() => props.initial);
  const search = operations();
  const index = operations();
  const [filter,setFilter] = createSignal('');
  const project = () => props.location.source.kind === 'workspace' ? props.location.source.id : null;
  const scope = () => project() ? 'project' : 'user';
  const parameters = () => new URLSearchParams({scope:scope(),...(project() && {project_id:project()!})});
  const base = '/api/search/files/';
  const matches = createMemo(() => results() ? fileHits(results()!,props.location,under()) : []);
  async function refresh(signal:AbortSignal) {
    setStatus(await api<Status>(base+'status?'+parameters(),{signal}));
  }
  onSettled(() => { void index.createOperation(refresh); });
  function inspect(offset:number) {
    const params = parameters();
    if (filter()) params.set('state',filter());
    params.set('offset',String(offset));
    params.set('limit','50');
    void index.createOperation(async signal => {
      setEntries(await api<Entries>(base+'entries?'+params,{signal}));
    });
  }
  function rescan(retry:boolean) {
    if (!window.confirm(retry ? '失敗したファイルの索引作成を再試行しますか？' : 'この保存先の索引を再スキャンしますか？')) return;
    void index.createOperation(async signal => {
      await api(base+'rescan',{...json('POST',{scope:scope(),project_id:project(),retry_failed:retry}),signal});
      await refresh(signal);
      return 'スキャンを要求しました。';
    });
  }
  function lookup() {
    const text = phrase().trim();
    if (!text || search.busy()) return;
    setResults(undefined);
    void search.createOperation(async signal => {
      const request = {
        plan:{version:1,instruction:text,sources:[],mode:'combined',scope:project() ? 'project' : 'current_context',
          targets:['files'],limit:50},project_id:project(),space_id:null,query:'',image:null,limit:50,
        use_current_attachments:false,attachment_indices:null,session_id:null,message_id:null,
      };
      const data = await api<Results>('/api/search/media',{...json('POST',request),signal});
      if (!Array.isArray(data.results)) throw new ApiError(502,'検索結果を確認できません。');
      setResults(data);
    });
  }
  function config() {
    void index.createOperation(async signal => {
      const owner = project();
      const data = await api<Settings>(base+'settings'+(owner ? '?project_id='+encodeURIComponent(owner) : ''),{signal});
      if ((data.project_id ?? null) !== owner) throw new ApiError(409,'保存先が変わりました。');
      setSettings(data);
    });
  }
  const rules = createMemo((): Rules => (project() ? settings()?.project_override : settings()?.user_override) ?? {});
  function update(data:FormData) {
    const state = data.get('enabled');
    const settings = {
      enabled:state === 'inherit' ? null : state === 'yes',
      include_roots:data.has('inherit') ? null : patterns(data.get('roots')),
      exclude_patterns:patterns(data.get('exclude')),include_patterns:patterns(data.get('include')),
    };
    void index.createOperation(async signal => {
      await api(base+'settings',{...json('PUT',{target:scope(),project_id:project(),settings}),signal});
      setSettings(undefined);
      await refresh(signal);
      return '索引の設定を保存しました。';
    });
  }
  return <Modal title="内容（意味）検索" close={props.close}>
    <form class={css.form} onSubmit={e=>{e.preventDefault();lookup();}}>
      <label>探したい内容<input data-initial-field value={phrase()} disabled={search.busy()} maxlength={2000}
        onInput={e=>{setPhrase(e.currentTarget.value);setResults(undefined);}}/></label>
      <label><input type="checkbox" checked={under()} onChange={e=>setUnder(e.currentTarget.checked)}/>現在のフォルダ配下のみ</label>
      <button class="primary" disabled={!phrase().trim() || search.busy()}>内容を検索</button>
    </form>
    <Feedback state={search}/>
    <Show when={results()}>{data => <>
      <For each={data().warnings}>{warning => <p role="status">{warning}</p>}</For>
      <Show when={!data().complete || data().weak_match}><p role="status">{!data().complete ? '検索範囲が一部のみ' : '一致度が低い結果'}</p></Show>
      <For each={matches()} fallback={<p>{status()?.semantic_available && data().complete ?
        '索引済みの範囲に一致するファイルはありません。' : '該当なし'}</p>}>{file =>
        <section class={css.semanticFile}>
          <button onClick={()=>{props.close();props.visit(parent(file.path));}} title="フォルダを開く">{file.path}</button>
          <For each={file.positions}>{hit => <div>
            <p>{hit.text || hit.title}</p>
            <Show when={original(hit,project())}>{url =>
              <a href={url()} target="_blank" rel="noreferrer">{hit.page_number ? hit.page_number+'ページ' :
                hit.start_seconds != null ? hit.start_seconds+'秒' : '原本を開く'}</a>}
            </Show>
          </div>}</For>
        </section>}
      </For>
    </>}</Show>
    <Show when={status()}>{state => <>
      <p>索引済み {state().counts.ready} / {state().counts.indexable}件　待機 {state().queue_waiting}件　失敗 {state().counts.failed}件</p>
      <Show when={!state().enabled || !state().semantic_available}>
        <p role="status">意味検索は現在利用できません。</p>
      </Show>
      <Show when={state().scanner_error}><p role="alert">{state().scanner_error}</p></Show>
    </>}</Show>
    <Feedback state={index}/>
    <details><summary>索引状況と設定</summary>
      <div class={css.buttons}>
        <RefreshOnReturn blocked={index.busy()} run={() => void index.createOperation(refresh)} />
        <button disabled={index.busy()} onClick={()=>rescan(false)}>再スキャン</button>
        <button disabled={index.busy()} onClick={()=>rescan(true)}>失敗分を再試行</button>
        <button disabled={index.busy()} onClick={config}>設定</button>
      </div>
      <Show when={settings()}>{value =>
        <form class={css.form} onSubmit={e=>{e.preventDefault();update(new FormData(e.currentTarget));}}>
          <fieldset disabled={index.busy() || !!project() && !value().can_edit_project}>
            <legend>{project() ? 'プロジェクト' : '個人'}の索引</legend>
            <label>索引作成<select name="enabled" value={rules().enabled == null ? 'inherit' : rules().enabled ? 'yes' : 'no'}>
              <option value="inherit">既定に従う</option><option value="yes">有効</option><option value="no">無効</option>
            </select></label>
            <label><input name="inherit" type="checkbox" checked={rules().include_roots == null}/>対象フォルダを継承</label>
            <label>対象フォルダ<textarea name="roots" value={rules().include_roots?.join('\n') || ''}/></label>
            <label>除外パターン<textarea name="exclude" value={rules().exclude_patterns?.join('\n') || ''}/></label>
            <label>再対象パターン<textarea name="include" value={rules().include_patterns?.join('\n') || ''}/></label>
            <button class="primary">設定を保存</button>
          </fieldset>
        </form>}
      </Show>
      <select aria-label="索引の状態" disabled={index.busy()} onChange={e=>{setFilter(e.currentTarget.value);setEntries(undefined);}}>
        <option value="">すべて</option><option value="failed">失敗</option><option value="ready">索引済み</option>
        <option value="pending">待機</option><option value="running">処理中</option><option value="excluded">除外</option>
        <option value="pending_hash">ハッシュ待ち</option><option value="unsupported">対象外</option>
      </select>
      <button disabled={index.busy()} onClick={()=>inspect(0)}>対象ファイルを確認</button>
      <Show when={entries()}>{data => <>
        <For each={data().entries}>{row=><p>{row.rel_path}　{row.index_state}　{row.error || row.excluded_reason}</p>}</For>
        <button disabled={index.busy() || !data().offset} onClick={()=>inspect(Math.max(0,data().offset-50))}>前へ</button>
        <button disabled={index.busy() || data().offset+50 >= data().total} onClick={()=>inspect(data().offset+50)}>次へ</button>
      </>}</Show>
    </details>
  </Modal>;
}
