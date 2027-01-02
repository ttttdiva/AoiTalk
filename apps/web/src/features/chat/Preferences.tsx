import { type createLocalStartup, runtimeLabel, providerName, modelName, type LocalModel } from '../localModels';
import { ComboBox } from '../../shell/ComboBox';
import { Choice as Selection } from '../../Choice';
import { showDropdown, showModal } from '../../shell/layers';
import { createMemo, createSignal, For, Match, onSettled, Show, Switch } from 'solid-js';
import { Icon } from '../../Icon';
import { api, ApiError, json, message } from '../../platform';
import type { CharacterEntry, CharacterPicker, ToolDialog } from './tools';
import { type ChatPreferences, type Conversation, path, type RouteChoice } from './conversation';
import { ImageList, type ImageRow } from './ImageList';
import style from './chat.module.css';
import ui from './route.module.css';
import { persona } from '../../shell/persona';

interface Agent {
  id: string;
  display_name: string;
  state: string;
}
interface Provider {
  id: string;
  label: string;
  available?: boolean;
  disabled_by?: Model['disabled_by'];
  disabled?: boolean;
  unavailable?: boolean;
  chat_status?: { selectable?: boolean; message?: string };
  chat_models?: Model[];
  available_models?: Model[];
  models?: Model[];
}
interface Model extends LocalModel {
  reasoning_effort_options?: string[];
}
interface Catalog {
  providers: Provider[];
  deployment?: {fixed?: boolean; effective_provider: string; effective_model: string};
  paid_route_providers?: string[];
  provider_visibility?: { hidden_provider_ids?: string[] };
}
interface Choice {
  metadata: Model;
  id: string;
  label: string;
  route: RouteChoice;
  efforts: string[];
}
interface Settings {
  settings?: { main_route?: RouteChoice };
  effective_main?: RouteChoice | null;
  warnings?: string[];
}

type StandardPanel = 'model' | 'project' | 'agent';
export type Panel = StandardPanel | ToolDialog;
const names: Record<StandardPanel, string> = { model: '応答モデル', project: 'プロジェクト', agent: '担当エージェント' };
const defaultCharacter = `既定の${persona.noun}`;

function routeKey(route: RouteChoice) {
  return JSON.stringify([route.provider, route.model, route.billing === 'paid']);
}

export function modelChoices(catalog: Catalog, free: string[]): Choice[] {
  const choices: Choice[] = [];
  const hidden = new Set(catalog.provider_visibility?.hidden_provider_ids ?? []);
  for (const p of catalog.providers) {
    if (p.id === 'routing-profile' || p.disabled_by || p.disabled || p.unavailable || p.available === false || p.chat_status?.selectable === false || hidden.has(p.id)) continue;
    for (const model of p.chat_models ?? p.available_models ?? p.models ?? []) {
      if (model.disabled_by || model.runtime_state === 'not_installed') continue;
      const paidCapable = p.id === 'openai' || p.id === 'openrouter';
      const freeRoute = p.id === 'openai' ? free.includes(model.id)
        : p.id === 'openrouter' && (model.id === 'openrouter/free' || model.id.endsWith(':free'));
      function push(billing?: 'paid' | 'free') {
        const route = { provider: p.id, model: model.id, ...(billing ? { billing } : {}) };
        const tag = billing === 'paid' ? '（従量課金）' : billing === 'free' ? '（無料枠）' : '';
        choices.push({
          id: routeKey(route),
          label: `${providerName(p.id, p.label)} / ${modelName(p.id, model)}${tag}`, route, metadata: model,
          efforts: model.reasoning_effort_options ?? [],
        });
      }
      if (!paidCapable) push();
      if (freeRoute) push('free');
      if (catalog.paid_route_providers?.includes(p.id) && paidCapable && !(p.id === 'openrouter' && freeRoute)) push('paid');
    }
  }
  return choices;
}

type Shown = Partial<RouteChoice> | null | undefined;
const billingTag = (row: Shown) => row?.billing === 'paid' ? '（従量課金）' : row?.billing === 'free' ? '（無料枠）' : '';
const modelWithEffort = (row: Shown) => `${row?.model}${row?.effort ? ' ' + row.effort : ''}`;

export function routeLabel(route?: Shown) {
  return route?.model ? modelWithEffort(route) + billingTag(route) : 'モデルを選択';
}

export function sessionRoute(data: Settings) {
  const chosen = data.settings?.main_route;
  if (chosen?.provider && chosen.model && chosen.provider !== 'routing-profile') return chosen;
  // Only a fixed deployment has an effective model without a session choice.
  const fixed = data.effective_main;
  return fixed?.provider && fixed.model && fixed.provider !== 'routing-profile' ? fixed : undefined;
}

export function Preferences(props: {
  panel: Panel;
  characters?:CharacterPicker | undefined;
  anchor?:()=>HTMLElement|undefined;
  session: Conversation | undefined;
  settings: ChatPreferences;
  close: (applied?:boolean) => void;
  onSettings: (settings: ChatPreferences, projectName?:string) => void;
  onSession: (session: Conversation) => void;
  startup: ReturnType<typeof createLocalStartup>;
  onNotice: (notice: string) => void;
}) {
  let dialog!: HTMLDialogElement;
  const controller = new AbortController();
  const signal = controller.signal;
  const [busy, setBusy] = createSignal(true);
  const [saving, setSaving] = createSignal(false);
  const [loaded, setLoaded] = createSignal(false);
  const [error, setError] = createSignal('');
  const [routeStatus, setRouteStatus] = createSignal('');
  const [disabledCurrent, setDisabledCurrent] = createSignal<RouteChoice>();
  const [choices, setChoices] = createSignal<Choice[]>([]);
  const [filter, setFilter] = createSignal('');
  const [provider,setProvider] = createSignal('');
  const [people,setPeople] = createSignal<CharacterEntry[]>([]);
  const [defaultSlug,setDefaultSlug] = createSignal('');
  const [noDefault,setNoDefault] = createSignal(false);
  const [character,setCharacter] = createSignal('');
  const [characterError,setCharacterError] = createSignal('');
  const providers = createMemo(() => [...new Map(choices().map(c=>[c.route.provider,c.label.split(' / ')[0]])).entries()]);
  let modelField!: HTMLSelectElement;
  let searchField!: HTMLInputElement;
  let initialCharacter = '';
  let initialKey = '';
  let initialEffort = '';
  // A column is a native select (models, effort) or an image list (characters, providers).
  const columnQuery = 'select:enabled,[role="listbox"]:not([aria-disabled="true"])';
  const choiceQuery = 'option:enabled,[role="option"]:not([aria-disabled="true"])';
  function moveColumn(e:KeyboardEvent) {
    if (e.isComposing || e.keyCode===229 || e.altKey || e.metaKey || e.ctrlKey || e.defaultPrevented) return;
    const target=e.target;
    if (saving()) return;
    // The search input belongs to the model column, not an extra Tab stop.
    // Skip an empty character or effort column and retain the current choice.
    if (e.key==='Tab') {
      const options=[...dialog.querySelectorAll<HTMLElement>(columnQuery)].filter(
        column => column===modelField || column.querySelector(choiceQuery));
      const index=options.findIndex(column=>column===(target===searchField?modelField:target));
      if (index<0) return;
      e.preventDefault();
      if (e.repeat) return;
      const next=options[(index+(e.shiftKey?-1:1)+options.length)%options.length];
      if (next===modelField && filter().trim() && !filtered().length) searchField.focus();
      else next?.focus();
      return;
    }
    if (e.shiftKey) return;
    if (target===modelField && e.key==='ArrowUp' && modelField.selectedIndex===0) {
      e.preventDefault(); searchField.focus(); return;
    }
    if (target===modelField && e.key.length===1 && !/^[1-9 ]$/.test(e.key)) {
      e.preventDefault(); searchField.focus();setFilter(filter()+e.key);return;
    }
    if (!(target instanceof HTMLElement)) return;
    const columns = [...dialog.querySelectorAll<HTMLElement>(columnQuery)];
    const index=columns.indexOf(target);
    if (index<0) return;
    if (e.key==='ArrowLeft' || e.key==='ArrowRight' || e.key==='Enter') {
      const next = columns[index + (e.key==='ArrowLeft' ? -1 : 1)];
      e.preventDefault();
      if (e.repeat) return;
      if (next) next.focus();
      else if (e.key==='Enter') dialog.querySelector<HTMLButtonElement>('button[type=submit]')?.focus();
    } else if (/^[1-9]$/.test(e.key)) {
      // In the provider column a number picks a model, as the model list is the numbered one.
      const column=target.dataset.provider ? modelField : target;
      if (column instanceof HTMLSelectElement) {
        const position=Number(e.key)-1;
        const option=[...column.options].filter(row=>!row.disabled)[position];
        if (!option || option.disabled) return;
        e.preventDefault();
        column.value=option.value;
        column.dispatchEvent(new Event('change',{bubbles:true}));
      } else {
        const row=[...column.querySelectorAll<HTMLElement>('[role="option"]:not([aria-disabled="true"])')][Number(e.key)-1];
        if (!row) return;
        e.preventDefault();
        row.click();
      }
    }
  }
  const [selected, setSelected] = createSignal('');
  const [effort, setEffort] = createSignal('');
  const [agents, setAgents] = createSignal<Agent[]>([]);
  const [projects, setProjects] = createSignal<{ id: string; name: string }[]>([]);
  const model = createMemo(() => choices().find(row => row.id === selected()));
  function selectModel(id: string) {
    setSelected(id);
    setEffort('');
    const row = choices().find(item => item.id === id);
    props.startup.select(row?.route.provider || '', row?.metadata, props.session?.id);
  }
  const filtered = createMemo(() => {
    const needle = filter().trim().toLowerCase();
    return choices().filter(row => (!provider() || row.route.provider === provider()) &&
      (!needle || row.label.toLowerCase().includes(needle) || row.route.model.toLowerCase().includes(needle)));
  });
  const characterRows = createMemo((): ImageRow[] => {
    const list = people();
    const rows: ImageRow[] = [];
    const hasModel = (person?: CharacterEntry) => persona.showsModelBadge(person);
    if (!props.session && !noDefault()) {
      // A new chat can follow the default character, which has its own face.
      // When that default belongs to the other chat mode, the new chat names its character instead.
      const fallback = list.find(person => person.slug === defaultSlug());
      rows.push({ value: '', label: fallback ? `${defaultCharacter}（${fallback.name}）` : defaultCharacter,
        hasModel: hasModel(fallback),
        face: { name: fallback?.name ?? defaultCharacter, src: fallback?.avatar_url } });
    } else if (!list.some(person => person.slug === character())) {
      rows.push({ value: character(), label: character() || '現在の設定', face: { name: character() || '?' }, disabled: true });
    }
    for (const person of list) rows.push({
      value: person.slug, label: person.name, hasModel: hasModel(person),
      face: { name: person.name, src: person.avatar_url },
    });
    return rows;
  });
  const providerRows = createMemo((): ImageRow[] => [{ value: '', label: 'すべて' },
    ...providers().map(([id, name]) => ({ value: String(id), label: name || String(id), logo: String(id) }))]);
  const extension = createMemo(() => typeof props.panel === 'object' ? props.panel : undefined);
  let committing = false;

  async function load() {
    setError('');
    setBusy(true);
    try {
      const session = props.session;
      if (typeof props.panel === 'object') {
        await props.panel.load(signal);
      } else if (props.panel === 'model') {
        const picker = props.characters;
        initialCharacter = session?.character_name ?? props.settings.character_name ?? '';
        setCharacter(initialCharacter);
        if (picker) void picker.load(signal).then(list => {
          if (signal.aborted) return;
          setPeople(list.options);
          setDefaultSlug(list.current ?? '');
          setNoDefault(!!list.noDefault);
        }).catch(() => {
          if (!signal.aborted) setCharacterError(`${persona.noun}を取得できませんでした。`);
        });
        const [catalog, free, stored] = await Promise.all([
          api<Catalog>('/api/llm/models', { signal }),
          api<{ models: string[] }>('/api/pricing/openai-free-models', { signal }).catch(() => null),
          session ? api<Settings>(`/api/llm/session-settings?session_id=${encodeURIComponent(session.id)}`, { signal }) : undefined,
        ]);
        if (signal.aborted) return;
        const rows = modelChoices(catalog, free?.models ?? []);
        const fixed = catalog.deployment;
        const applied: RouteChoice | undefined = fixed?.fixed ? {provider: fixed.effective_provider, model: fixed.effective_model}
          : stored ? sessionRoute(stored) : props.settings.main_route;
        const key = applied?.model ? routeKey(applied) : '';
        const source = catalog.providers.find(row => row.id === applied?.provider);
        const current = (source?.chat_models ?? source?.available_models)?.find(row => row.id === applied?.model)
          ?? source?.models?.find(row => row.id === applied?.model);
        setDisabledCurrent(source?.disabled_by || current?.disabled_by ? applied : undefined);
        setChoices(rows);
        initialKey = key;
        initialEffort = applied?.effort ?? '';
        setSelected(key);
        setEffort(applied?.effort ?? '');
        const notes = [applied?.model ? `現在の応答モデルは${routeLabel(applied)}です。` : '応答モデルを選択してください。'];
        if (applied?.model && !disabledCurrent() && !rows.some(row => row.id === key)) {
          notes.push(`選択中の ${routeLabel(applied)} は現在の候補にありません。`);
        }
        if (!free) notes.push('無料枠の対象を確認できないため、OpenAIの無料枠は非表示です。');
        setRouteStatus(notes.join(' '));
      } else if (props.panel === 'agent') {
        const response = await api<{ agents: Agent[] }>('/api/conversation-agents', { signal });
        setAgents(response.agents);
        setSelected(session?.agent_id ?? props.settings.agent_id ?? '');
      } else if (props.panel === 'project') {
        const response = await api<{ projects: { id: string; name: string }[] }>('/api/projects', { signal });
        setProjects(response.projects);
        setSelected(props.settings.project_id ?? '');
      }
      if (!signal.aborted) {
        setLoaded(true);
        if (props.panel==='model') onSettled(() => modelField?.focus({preventScroll:true}));
      }
    } catch (reason) {
      if (!signal.aborted) setError(message(reason));
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  onSettled(() => {
    const anchor=props.anchor?.();
    const cleanup=anchor?showDropdown(dialog,anchor,props.panel==='model'?'bottom-center':'bottom'):undefined;
    if(!anchor)showModal(dialog);
    if (props.panel==='model') {
      dialog.style.width=props.characters ? 'min(64rem,calc(100vw - 24px))' : 'min(46rem,calc(100vw - 24px))';
      dialog.style.maxHeight='min(40rem,88dvh)';
    }
    void load();
    return () => { controller.abort(); if(cleanup)cleanup();else dialog.close(); };
  });

  async function save() {
    if (committing || busy() || !loaded()) return;
    committing = true;
    setSaving(true);
    setError('');
    try {
      const selectedId = selected();
      const session = props.session;
      const next = { ...props.settings };
      if (typeof props.panel === 'object') {
        if (!props.panel.save) return;
        await props.panel.save(signal);
        if (!signal.aborted) props.close();
        return;
      }
      if (props.panel === 'model') {
        const choice = model();
        if (selectedId && !choice && !disabledCurrent()) throw new ApiError(400, '利用可能なモデルを選択してください。');
        if (choice) {
          next.main_route = { ...choice.route, ...(effort() ? { effort: effort() } : {}) };
        } else if (selectedId && disabledCurrent()) {
          next.main_route = disabledCurrent()!;
        } else delete next.main_route;
        const change = character() !== initialCharacter;
        if (change && (!props.characters || !people().some(p=>p.slug===character()) && (!!session || !!character())))
          throw new ApiError(400,`利用可能な${persona.noun}を選択してください。`);
        if (session && (selectedId !== initialKey || effort() !== initialEffort)) {
          const saved = await api<Settings>('/api/llm/session-settings', {
            ...json('PUT', { session_id: session.id, settings: { main_route: next.main_route } }), signal,
          });
          const route = saved.settings?.main_route;
          if (!saved.settings || (route?.model ? routeKey(route) : '') !== selectedId) {
            throw new ApiError(409, saved.warnings?.join(' ') || 'モデル設定が反映されませんでした。再度確認してください。');
          }
          if (saved.warnings?.length) props.onNotice(saved.warnings.join(' '));
          initialKey = selectedId;
          initialEffort = effort();
          if (change && !signal.aborted) props.onSettings(next);
        }
        if (change && !signal.aborted) {
          const slug = character();
          if (session) {
            const updated = await props.characters!.change(session,slug,signal);
            if (!signal.aborted) props.onSession(updated);
          } else if (slug) next.character_name = slug;
          else delete next.character_name;
        }
      } else if (props.panel === 'project') {
        if (selectedId) next.project_id = selectedId;
        else delete next.project_id;
      } else if (session) {
        const data = { agent_id: selectedId || null, expected_agent_id: session.agent_id ?? null };
        const result = await api<{ session: Conversation }>(path(session.id) + '/agent', { ...json('PATCH', data), signal });
        if (result.session?.id !== session.id) throw new ApiError(409, '会話設定を確認できませんでした。');
        props.onSession(result.session);
      } else if (selectedId) next.agent_id = selectedId;
      else delete next.agent_id;
      if (!signal.aborted) {
        props.onSettings(next, projects().find(row => row.id === next.project_id)?.name);
        props.close(true);
      }
    } catch (reason) {
      if (!signal.aborted) setError(message(reason));
    } finally {
      committing = false;
      if (!signal.aborted) setSaving(false);
    }
  }

  return <dialog ref={el => { dialog = el; }} class={[style.dialog, extension()?.wide && style.wideDialog]} aria-labelledby="chat-options-title"
    data-route-menu={props.panel === 'model' ? 'true' : undefined}
    onCancel={event => { event.preventDefault(); if (!committing) props.close(); }}>
    <form onSubmit={event => { event.preventDefault(); void save(); }}>
      <h2 id="chat-options-title">{typeof props.panel === 'object' ? props.panel.title
        : props.panel === 'model' && props.characters ? `${persona.noun}と応答モデル` : names[props.panel]}</h2>
      <Show when={busy()}><p role="status">読み込み中…</p></Show>
      <Show when={loaded()}>
        <Switch>
          <Match keyed when={extension()}>{item => item.body()}</Match>
          <Match when={props.panel === 'model'}>
            <div class={ui.sections} onKeyDown={moveColumn}>
              <Show when={props.characters && people().length}>
                <div class={ui.character} role="group" aria-label={persona.noun}>
                  <span class={ui.caption}>{persona.noun}</span>
                  <ImageList label={persona.noun} rows={characterRows()} value={character()} disabled={saving()}
                    change={value=>setCharacter(value)}/>
                </div>
              </Show>
              <div class={ui.models} role="group" aria-label="応答モデル">
                <div class={[style.routeColumns, ui.columns]}>
                  <div class={ui.list}>
                    <span class={ui.caption}>プロバイダー</span>
                    <ImageList provider label="プロバイダー" rows={providerRows()} value={provider()} disabled={saving()}
                      change={value=>setProvider(value)}/>
                  </div>
                  <div class={style.routeModels}>
                    <input ref={searchField} type="search" data-escape-clear name="model-search" placeholder="モデル名・プロバイダーを検索…" aria-label="モデルを絞り込む"
                      value={filter()} onInput={e => setFilter(e.currentTarget.value)}
                      onKeyDown={e=>{
                        if (!e.isComposing && e.keyCode!==229 && (e.key==='Enter'||e.key==='ArrowDown')) {
                          e.preventDefault();
                          const first=filtered()[0];
                          if (e.key==='Enter' && first && filter().trim()) {
                            selectModel(first.id);
                          }
                          modelField.focus();
                        }
                      }}/>
                    <select ref={modelField} aria-label="応答モデル" value={selected()} size={9} disabled={saving()}
                      onChange={e => selectModel(e.currentTarget.value)}>
                      <Show when={!selected()}><option disabled selected value="">モデルを選択</option></Show>
                      <Show when={selected() && !filtered().some(row=>row.id===selected())}>
                        <option disabled value={selected()} selected>{model() ? '現在の選択は絞り込みの対象外' :
                          disabledCurrent() ? routeLabel(disabledCurrent()) + '（無効になっています）' : '現在は選択できないモデル'}</option>
                      </Show>
                      <For each={filtered()}>{(row,index) => <option value={row.id} selected={row.id===selected()} title={row.label}>
                        {index()<9 ? index()+1+'　' : ''}{row.label}
                      </option>}</For>
                    </select>
                  </div>
                  <Show when={model()?.efforts.length}>
                    <label><span class={ui.caption}>推論の強さ</span>
                      <select size={9} disabled={saving()} value={effort()} onChange={e => setEffort(e.currentTarget.value)}>
                        <option value="">モデルの既定値</option>
                        <For each={model()?.efforts}>{item => <option value={item} selected={effort()===item}>{item}</option>}</For>
                      </select>
                    </label>
                  </Show>
                </div>
              </div>
            </div>
            <Show when={characterError()}><p role="alert">{characterError()}</p></Show>
            <p class={style.statusText} role="status">{routeStatus()}</p>
            <Show when={model()?.metadata.server === 'basalt'}>
              <p role="status">{props.startup.status() || runtimeLabel(model()!.metadata)}</p>
              <Show when={props.startup.retryable() || (!props.startup.status() &&
                ['stopped', 'failed'].includes(model()?.metadata.runtime_state || ''))}>
                <button type="button" class="outline" disabled={saving()}
                  onClick={() => props.startup.select(model()!.route.provider, model()!.metadata, props.session?.id)}>Basalt を起動</button>
              </Show>
            </Show>
          </Match>
          <Match when={props.panel === 'project'}>
            <ComboBox label="プロジェクト" value={selected()} disabled={saving()} placeholder="現在の設定"
              options={[{value:'',label:'プロジェクトなし'}, ...projects().map(project=>({value:project.id,label:project.name}))]}
              change={value=>setSelected(value)}/>
          </Match>
          <Match when={props.panel === 'agent'}>
            <Selection label="担当エージェント" value={selected()} searchable disabled={saving()} placeholder="現在の設定"
              options={[{value:'',label:props.session?'指定を解除':'既定のエージェント'},
                ...agents().map(agent=>({value:agent.id,label:agent.display_name,disabled:agent.state!=='active'}))]}
              onChange={value=>setSelected(value)}/>
          </Match>
        </Switch>
      </Show>
      <Show when={error()}>
        <div role="alert">{error()} <Show when={!loaded()}><button type="button" onClick={() => void load()}>再試行</button></Show></div>
      </Show>
      <div class={style.dialogActions}>
        <button type="button" disabled={saving()} onClick={() => props.close()}>{extension()?.closeLabel ?? 'キャンセル'}</button>
        <Show when={!extension() || extension()?.save}>
          <button type="submit" class="primary" disabled={!loaded() || saving() || props.panel === 'model' && !selected() && character() === initialCharacter}>
            <Icon name={extension()?.submitIcon ?? (extension()?.submitLabel ? 'add' : 'settings')} />
            {saving() ? '保存中…' : extension()?.submitLabel || '適用'}
          </button>
        </Show>
      </div>
    </form>
  </dialog>;
}
