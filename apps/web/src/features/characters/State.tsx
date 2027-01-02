import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { createDraft, deleteDraft, DraftNotice } from '../../shell/draft';
import { dateTime, Read } from '../../shell/Read';
import { VelliumHistory, VelliumSettings, active, canAnalyze, defaults, validSettings, type Settings, type History } from './VelliumSettings';
import { VelliumControls, type Control } from './VelliumControls';
import { VelliumTools, validTools, type CharacterTools } from './VelliumTools';
import { part } from './api';
import css from './characters.module.css';

const traits = { openness: '開放性', conscientiousness: '計画性', extraversion: '社交性', agreeableness: '協調性', neuroticism: '不安の感じやすさ' };
const feelings = { joy: '喜び', sadness: '悲しみ', anger: '怒り', fear: '恐れ', affection: '親しみ', embarrassment: '恥ずかしさ', curiosity: '好奇心' };
const relationships = { trust: '信頼', affection: '好意', resentment: '反感' };
const categories = { episodic: '出来事', semantic: '知識', social: '対人', emotional: '感情', reflective: '内省', prospective: '将来' };
const beliefs = { observed: '目撃', hearsay: '伝聞', suspicion: '疑念', assumption: '思い込み', secret: '秘密' };
const kinds = { memory: '記憶', emotion: '感情', relationship: '関係', belief: '信念', goal: '目標', reflection: '内省', development: '成長' };
const statusLabels: Record<string, string> = { idle: '待機中', running: '分析中', completed: '分析済み', failed: '分析失敗' };

type Change = { kind: keyof typeof kinds; text?: string; delta?: number; confidence?: number; importance?: number;
  completed?: boolean; id?: string; target?: string; attitude?: string; trait_name?: string;
  emotion?: string; basis?: string; category?: string };
type Event = { change: Change; source: { message_id: string } };
interface Policy {
  vellium?: Settings;
  tools?: CharacterTools;
  engine?: 'classic' | 'vellium';
  analysis_model?: string;
  enabled: boolean;
  present: boolean;
  traits: Record<string, number>;
  locked_traits: string[];
  development_enabled: boolean;
  budget_chars: number;
  analyze_automatically: boolean;
  interval: number;
}
interface Source {
  generation: number;
  revision: number;
  message_id: string;
  role: string;
  visible: boolean;
  changes: Change[];
  kind: string;
  created_at: string;
  versions: number;
  pinned: boolean;
  forgotten: boolean;
}
type Levels = Record<string,number>;
type Anchored = { anchorMessageId:string };
export interface VelliumView extends History {
  frozen?:string[];
  state: {
    emotions: { values:Levels; mood:number };
    relationships: { target:string; targetName:string; effective:Levels; interactions:number; lastInterpretation?:string }[];
    development: { effective:Levels; notes:{note:string}[] };
    moodSummary:string;
  };
  salient:{key:string;value:number}[];
  profile:{ traits:Levels; lockedTraits:string[] };
  context:{text:string; usedTokens:number; includedMemoryIds:string[]};
  data:{
    memories:(Anchored & {id:string; content:string; importance:number; confidence:number; pinned:boolean; sceneLabel?:string})[];
    beliefs:(Anchored & {id:string; statement:string; confidence:number; truth?:string})[];
    goals:(Anchored & {id:string; title:string; description?:string; priority:number; status?:string})[];
    events:(Anchored & {kind:string; reason:string; reverted:boolean; position:number; seq:number})[];
    done:string[];
  };
}

interface State {
  character: { owner_id?:string; name: string; character_id: string; session_id: string; group: boolean };
  generation: number;
  policy: Policy;
  shared_profile?: null | { traits: Record<string, number>; locked_traits: string[] };
  analysis_status: string;
  sources: Source[];
  projection: null | { vellium?:VelliumView; notes: string; state: {
    traits: Record<string, number>; emotions: Record<string, number>; mood: number;
    relationships: Record<string, Record<string, number>>;
    memories: { category: keyof typeof categories; text: string; confidence: number; importance: number; pinned: boolean;
      recalled: boolean; archived: boolean; source: { message_id: string } }[];
    beliefs: Event[]; goals: Record<string, Event>; reflections: Event[]; development: Event[];
  } };
}

function Measures(props: { values: Record<string, number>; labels: Record<string, string>; signed?: boolean }) {
  return <div class={css.measures}><For each={Object.entries(props.values)}>{([key, value]) =>
    <div><span>{props.labels[key] ?? key}</span><meter min={props.signed ? -100 : 0} max="100"
      aria-label={props.labels[key] ?? key} value={value} /><span>{Math.round(value)}</span></div>
  }</For></div>;
}

const emotionLabels:Record<string,string> = {
  ...feelings, valence:'快・不快', arousal:'覚醒度', dominance:'主導性', energy:'活力', stress:'ストレス',
  happiness:'幸福感', anxiety:'不安', jealousy:'嫉妬', excitement:'興奮', frustration:'苛立ち', loneliness:'孤独感', boredom:'退屈',
};
const relationLabels = {
  ...relationships, attachment:'愛着', respect:'尊敬', attraction:'魅力', comfort:'安心感', familiarity:'親密さ',
  suspicion:'疑念', fear:'恐れ', loyalty:'忠誠心', rivalry:'対抗心',
};
const eventLabels:Record<string,string> = {...kinds,trait:'人格の変化',trait_note:'成長の記録',time:'時間経過'};
const percent = (value:number) => Math.round(value * 100);
function scale(levels:Levels) {
  return Object.fromEntries(Object.entries(levels).map(([key,value]) => [key,percent(value)]));
}

function VelliumState(props:{view:VelliumView; open:(id:string)=>void}) {
  const [query,setQuery] = createSignal('');
  const state = () => props.view.state;
  const records = () => props.view.data;
  const profile = () => props.view.profile;
  const context = () => props.view.context;
  const memories = createMemo(() => records().memories.filter(row =>
    row.content.toLowerCase().includes(query().trim().toLowerCase())));
  const history = createMemo(() => records().events.toSorted((a,b) => b.position-a.position || b.seq-a.seq));
  const labels = createMemo(() => Object.fromEntries(Object.entries(traits).map(([key,label]) =>
    [key,profile().lockedTraits.includes(key) ? label + '（固定）' : label])));
  return <section class={css.fields} aria-label="Vellium の会話状態">
    <div class={css.line}>
      <h3>感情と気分</h3>
      <span class="muted">分析済みの発言 {records().done.length}件</span>
    </div>
    <For each={props.view.salient}>{item =>
      <span>目立つ感情　{emotionLabels[item.key] ?? item.key} {percent(item.value)}</span>}
    </For>
    <Measures values={{mood:percent(state().emotions.mood)}} labels={{mood:'長期の気分'}} signed/>
    <details>
      <summary>感情の内訳</summary>
      <p>{state().moodSummary}</p>
      <Measures values={scale(state().emotions.values)} labels={emotionLabels} signed/>
    </details>
    <h3>人格と成長</h3>
    <Measures values={scale(state().development.effective)} labels={labels()}/>
    <details><summary>基本の人格</summary><Measures values={scale(profile().traits)} labels={traits}/></details>
    <For each={state().development.notes}>{item => <p>{item.note}</p>}</For>
    <h3>人物との関係</h3>
    <For each={state().relationships} fallback={<span class="muted">記録なし</span>}>{row =>
      <details>
        <summary>{row.targetName}　交流 {row.interactions}回</summary>
        <Show when={row.lastInterpretation}><p>{row.lastInterpretation}</p></Show>
        <Measures values={scale(row.effective)} labels={relationLabels}/>
      </details>}
    </For>
    <h3>記憶</h3>
    <input type="search" aria-label="記憶の検索" placeholder="記憶を絞り込む…" value={query()} onInput={e => setQuery(e.currentTarget.value)} />
    <For each={memories()} fallback={<span class="muted">該当する記憶はありません</span>}>{row =>
      <div class={css.memory}>
        <span class="muted">{row.sceneLabel}　重要度 {percent(row.importance)}　確信度 {percent(row.confidence)}
          {row.pinned ? '　固定' : ''}{context().includedMemoryIds.includes(row.id) ? '　背景文に採用' : ''}</span>
        <p>{row.content}</p>
        <button onClick={() => props.open(row.anchorMessageId)}>発言を確認</button>
      </div>}
    </For>
    <h3>信念と目標の初期記録</h3>
    <Show when={!records().beliefs.length && !records().goals.length}><span class="muted">記録なし</span></Show>
    <For each={records().beliefs}>{row => <div class={css.memory}>
      <span class="muted">信念　確信度 {percent(row.confidence)}</span>
      <p>{row.statement}</p><button onClick={() => props.open(row.anchorMessageId)}>発言を確認</button>
    </div>}</For>
    <For each={records().goals}>{row => <div class={css.memory}>
      <span class="muted">目標　優先度 {percent(row.priority)}</span>
      <p>{row.title}</p><Show when={row.description}><p>{row.description}</p></Show>
      <button onClick={() => props.open(row.anchorMessageId)}>発言を確認</button>
    </div>}</For>
    <details>
      <summary>変化履歴　{history().length}件</summary>
      <For each={history()}>{row => <div class={css.memory}>
        <span class="muted">発言 {row.position}　{eventLabels[row.kind] ?? row.kind}{row.reverted ? '（取消済み）' : ''}</span>
        <p>{row.reason}</p><button onClick={() => props.open(row.anchorMessageId)}>発言を確認</button>
      </div>}</For>
    </details>
    <details><summary>会話で参照する背景文　約{context().usedTokens}トークン</summary>
      <p class={css.pre}>{context().text || '背景文なし'}</p>
    </details>
  </section>;
}

function describe(change: Change) {
  const labels: Record<string, string> = { ...traits, ...feelings, ...relationships, ...categories, ...beliefs };
  const key = change.emotion ?? change.basis ?? change.attitude ?? change.trait_name ?? change.category ?? '';
  const target = change.target ? `${change.target}への` : '';
  const detail = change.text || `${(change.delta ?? 0) > 0 ? '+' : ''}${change.delta ?? 0}`;
  return `${target}${labels[key] ?? kinds[change.kind]}　${detail}${change.completed ? '（達成済み）' : ''}`;
}

function Observation(props: { row: Source; save: (change: object) => void; disabled: boolean; open: () => void }) {
  const [edit, setEdit] = createSignal<number>();
  const [draft, setDraft] = createSignal('');
  const [confidence, setConfidence] = createSignal(90);
  const [importance, setImportance] = createSignal(70);
  const [category, setCategory] = createSignal('episodic');

  function save() {
    const changes = [...props.row.changes];
    const index = edit();
    if (index === undefined || !draft().trim()) return;
    const change = changes[index] ?? { kind: 'memory' };
    changes[index] = { ...change, text: draft().trim(),
      ...(change.kind === 'memory' ? { category: category(), importance: importance(), confidence: confidence() } : {}) };
    props.save({ changes });
  }

  function start(index: number) {
    const c = props.row.changes[index];
    setEdit(index);
    setDraft(c?.text || '');
    setImportance(c?.importance ?? 70);
    setConfidence(c?.confidence ?? 90);
    setCategory(c?.category ?? 'episodic');
  }

  return <details class={css.source}>
    <summary>{props.row.role === 'assistant' ? '応答' : '発言'}　{dateTime(props.row.created_at)}　{props.row.versions}版
      {props.row.pinned ? '　固定' : ''}{props.row.forgotten ? '　忘却済み' : props.row.visible ? '' : '　出典の変更により非表示'}
    </summary>
    <For each={props.row.changes}>{(change, index) =>
      <div class={css.line}><span>{describe(change)}</span>
        <Show when={change.text}><button disabled={props.disabled} onClick={() => start(index())}>編集</button></Show>
        <Show when={change.kind === 'goal'}>
          <button disabled={props.disabled} onClick={() => {
            const changes = [...props.row.changes];
            changes[index()] = { ...change, completed: !change.completed };
            props.save({ changes });
          }}>{change.completed ? '再開' : '達成'}</button>
        </Show>
      </div>
    }</For>
    <Show when={edit() !== undefined}>
      <div class={css.fields}>
        <label>観察内容<textarea value={draft()} rows={3} maxlength="1000" onInput={e => setDraft(e.currentTarget.value)} /></label>
        <Show when={!props.row.changes[edit()!] || props.row.changes[edit()!]?.kind === 'memory'}>
          <div class={css.line}>
            <label>分類<select value={category()} onChange={e => setCategory(e.currentTarget.value)}>
              <For each={Object.entries(categories)}>{([id, label]) => <option value={id}>{label}</option>}</For>
            </select></label>
            <label>重要度<input type="number" min="0" max="100" value={importance()} onInput={e => setImportance(e.currentTarget.valueAsNumber)} /></label>
            <label>確信度<input type="number" min="0" max="100" value={confidence()} onInput={e => setConfidence(e.currentTarget.valueAsNumber)} /></label>
          </div>
        </Show>
        <div class={css.line}>
          <button class="primary" disabled={props.disabled || !draft().trim()} onClick={save}>観察を保存</button>
          <button disabled={props.disabled} onClick={() => setEdit(undefined)}>キャンセル</button>
        </div>
      </div>
    </Show>
    <div class={css.line}>
      <button disabled={props.disabled} onClick={() => props.open()}>会話を開く</button>
      <Show when={props.row.visible}>
        <button disabled={props.disabled} onClick={() => start(props.row.changes.length)}>記憶を追加</button>
        <button disabled={props.disabled} onClick={() => props.save({ pinned: !props.row.pinned })}>
          {props.row.pinned ? '固定を解除' : '記憶を固定'}
        </button>
      </Show>
      <Show when={props.row.visible || props.row.forgotten}>
        <button disabled={props.disabled} onClick={() => props.save({ forgotten: !props.row.forgotten })}>
          {props.row.forgotten ? '復元' : 'この出典を忘れる'}
        </button>
      </Show>
    </div>
  </details>;
}

function Inspector(props: { initial: State; path: string; page: ScreenProps; reload: () => void; embedded?: boolean | undefined }) {
  const [data, setData] = createSignal(() => props.initial);
  const draftKey = () => 'characters:state:' + props.path;
  const policyDraft = createDraft<Policy>({
    key: draftKey,
    actor: () => props.page.user?.id,
    initial: () => data().policy,
  });
  const policy = () => policyDraft.value();
  const own = () => !!props.page.user?.id && props.page.user.id === data().character.owner_id;
  const valid = () => policy().engine !== 'vellium' || (validSettings(policy().vellium) && validTools(policy().tools));
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');
  const [query, setQuery] = createSignal('');
  const [mode, setMode] = createSignal<'state' | 'sources' | 'policy' | 'controls'>('state');
  const [stale,setStale] = createSignal(false);
  const [future,setFuture] = createSignal(true);
  const controllable = () => own() && data().policy.engine==='vellium' && active(data().policy) && data().projection?.vellium;
  function showMode(next:ReturnType<typeof mode>) {
    if (mode()===next) return;
    setMode(next);
  }
  const changed = () => policyDraft.dirty();
  const disabled = createMemo(() => busy() || !props.page.online || stale());
  let disposed = false;
  let writing = false;
  onSettled(() => () => { disposed = true; });

  async function submitControl(action:Control|'rebuild') {
    if (!controllable() || changed() || disabled() || stale()) return false;
    return save(action==='rebuild' ? {} : {control:action},false,action==='rebuild');
  }
  async function save(update: object, analyze = false, rebuild = false):Promise<boolean> {
    if (writing || !valid() || stale()) return false;
    const adjusting = rebuild || 'control' in update;
    const savingPolicy = 'policy' in update;
    const savedActor = props.page.user?.id;
    const savedKey = draftKey();
    const targetPath = props.path;
    const generation = data().generation;
    const expectedOwner = data().character.owner_id;
    const expectedSession = data().character.session_id;
    const expectedChar = data().character.character_id;
    writing = true;
    setBusy(true);
    setNotice('');
    setError('');
    try {
      const updated = await api<State>(targetPath + (rebuild ? '/rebuild' : analyze ? '/analysis' : ''), {
        ...json(analyze || rebuild ? 'POST' : 'PUT', { generation, ...update }),
        // Analysis waits for the summarize model; the server allows it 180 seconds per call.
        timeoutMs: analyze ? 200_000 : 70_000,
      });
      if ((expectedOwner && updated.character.owner_id!==expectedOwner) ||
          updated.character.session_id!==expectedSession ||
          updated.character.character_id!==expectedChar) {
        if (!disposed) {
          setError('保存先の会話または所有者が一致しません。再取得してください。');
          setStale(true);
        }
        return false;
      }
      if (adjusting && (!(updated.generation > generation) || !updated.projection?.vellium || !own())) {
        if (!disposed) {
          setStale(true);
          setError('変更後の状態を確認できません。再取得してください。');
        }
        return false;
      }
      if (savingPolicy) deleteDraft('session', savedActor, savedKey);
      if (disposed) return true;
      setData(updated);
      if (savingPolicy) policyDraft.clear();
      setNotice(rebuild ? '原本から状態を再構築しました。' : analyze ? '分析を反映しました。' : '変更を保存しました。');
      return true;
    } catch (e) {
      if (!disposed) {
        if (adjusting && e instanceof ApiError && e.status===409) {
          setStale(true);
          setError('別の変更がありました。入力内容を確認し、最新の状態を再取得してください。');
        } else if (adjusting) {
          setError('変更を確認できませんでした。入力は維持しています。再取得して反映状況を確認してください。');
        } else setError(message(e));
      }
      return false;
    } finally {
      writing = false;
      if (!disposed) setBusy(false);
    }
  }

  function update(patch: Partial<Policy>) {
    policyDraft.set(previous => ({ ...previous, ...patch }));
  }

  /** Turns recording on in one step, keeping whatever the owner had already tuned. */
  function start() {
    const current = data().policy;
    const shared = current.engine === 'vellium' ? undefined : data().shared_profile;
    const vellium = current.vellium ?? defaults;
    void save({ policy: { ...current, engine: 'vellium', enabled: true,
      ...(shared && { traits: shared.traits, locked_traits: shared.locked_traits }),
      vellium: { ...vellium, session: { ...vellium.session, enabled: true },
        engine: { ...vellium.engine, enabled: true, enableForNewChats: future() } } } });
  }

  function open(messageId?: string) {
    props.page.navigate('chat', data().character.session_id, messageId);
  }

  return <div class={css.fields}>
    <div class={css.line}>
      <h2>{data().character.name}の会話状態</h2>
      <Show when={!props.embedded}><button class="outline" disabled={busy()} onClick={() => open()}>会話に戻る</button></Show>
    </div>
    <div class={css.line}>
      <span>{data().policy.enabled ? data().policy.present ? '有効・在席' : '有効・不在' : '無効'}</span>
      <span class="muted">{statusLabels[data().analysis_status]}　{data().sources.length}件の出典</span>
      <RefreshOnReturn blocked={busy()} run={() => props.reload()}/>
    </div>
    <div class={css.tabs}>
      <button aria-pressed={mode() === 'state' ? 'true' : 'false'} onClick={() => showMode('state')}>現在の状態</button>
      <button aria-pressed={mode() === 'sources' ? 'true' : 'false'} onClick={() => showMode('sources')}>出典と訂正</button>
      <button aria-pressed={mode() === 'policy' ? 'true' : 'false'} onClick={() => showMode('policy')}>記憶と人格の設定</button>
      <Show when={controllable()}>
        <button aria-pressed={mode()==='controls' ? 'true':'false'} onClick={()=>showMode('controls')}>調整と再構築</button>
      </Show>
    </div>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <p role="status">{busy() ? '反映中…' : notice()}</p>
      <Show when={mode()==='controls' && controllable()}>{view => <>
        <Show when={changed()}><p role="alert">先に「記憶と人格の設定」の変更を保存してください。</p></Show>
        <VelliumControls view={view()} disabled={disabled() || changed()} submit={submitControl}
          actor={props.page.user?.id} draftKey={props.path}
          labels={{emotion:emotionLabels,trait:traits,relationship:relationLabels}}/>
      </>}</Show>
      <Show when={mode() === 'policy'}>
        <DraftNotice resumed={policyDraft.resumed()} disabled={disabled()} onDiscard={() => { policyDraft.discard(); setError(''); }} />
        <fieldset disabled={disabled()} class={css.fields}>
          <legend>この会話での動作</legend>
          <label>状態エンジン
            <select value={policy().engine ?? 'classic'} onChange={e => {
              const engine = e.currentTarget.value === 'vellium' ? 'vellium' : 'classic';
              // Vellium keeps one personality per character, shared by all of its conversations.
              const shared = engine === 'vellium' && data().policy.engine !== 'vellium' ? data().shared_profile : undefined;
              update(shared ? {engine, traits:shared.traits, locked_traits:shared.locked_traits} : {engine});
            }}>
              <option value="classic">従来のエンジン</option>
              <option value="vellium">Vellium</option>
            </select>
          </label>
          <Show when={policy().analysis_model}>
            <div class={css.line}>
              <span>以前のモデル指定　{policy().analysis_model}</span>
              <button type="button" onClick={() => update({analysis_model:''})}>個別指定を解除</button>
            </div>
          </Show>
          <label class={css.check}><input type="checkbox" checked={policy().enabled} onChange={e => update({ enabled: e.currentTarget.checked })} />
            採用した発言から状態を記録して応答に反映する</label>
          <Show when={data().character.group}>
            <label class={css.check}><input type="checkbox" checked={policy().present} onChange={e => update({ present: e.currentTarget.checked })} />
              このキャラクターを在席にする</label>
          </Show>
          <label>応答に加える背景文の上限（文字）
            <input type="number" min="0" max="8192" value={policy().budget_chars} onInput={e => update({ budget_chars: e.currentTarget.valueAsNumber })} />
          </label>
          <Show when={policy().engine !== 'vellium'}>
            <label class={css.check}><input type="checkbox" checked={policy().analyze_automatically}
              onChange={e => update({ analyze_automatically: e.currentTarget.checked })} />
              要約モデル（ローカル／無料枠）で自動分析する</label>
            <Show when={policy().analyze_automatically}>
              <label>分析間隔（応答数）<input type="number" min="1" max="32" value={policy().interval}
                onInput={e => update({ interval: e.currentTarget.valueAsNumber })} /></label>
            </Show>
          </Show>
          <label class={css.check}><input type="checkbox" checked={policy().development_enabled}
            onChange={e => update({ development_enabled: e.currentTarget.checked })} />
            経験による人格の変化を許可する</label>
          <Show when={policy().engine === 'vellium' && own()}>
            <VelliumSettings policy={policy()} change={vellium=>update({vellium})}/>
            <VelliumTools tools={policy().tools} change={tools=>update({tools})}/>
            <h3>キャラクター共通の人格</h3>
          </Show>
          <For each={Object.entries(traits)}>{([key, name]) =>
            <div class={css.line}>
              <label>{name}　{policy().traits[key] ?? 50}
                <input type="range" min="0" max="100" step="1" value={policy().traits[key] ?? 50}
                  onInput={e => update({ traits: { ...policy().traits, [key]: Number(e.currentTarget.value) } })} />
              </label>
              <label class={css.check}><input type="checkbox" checked={policy().locked_traits.includes(key)}
                onChange={e => update({ locked_traits: e.currentTarget.checked ? [...policy().locked_traits, key] : policy().locked_traits.filter(k => k !== key) })} />
                {name}を固定</label>
            </div>
          }</For>
        </fieldset>
        <button class="primary" disabled={disabled() || !changed() || !valid()} onClick={() => void save({ policy: policy() })}>設定を保存</button>
      </Show>
      <Show when={mode() !== 'policy' && !data().policy.enabled}>
        <p>この会話の状態記録は無効です。</p>
        <Show when={own() && !changed()}>
          <label class={css.check}><input type="checkbox" checked={future()} onChange={e => setFuture(e.currentTarget.checked)} />
            これから始めるロールプレイの会話でも記録する</label>
          <button class="primary" disabled={disabled()} onClick={start}>記録を始める</button>
        </Show>
        <button class="outline" onClick={() => showMode('policy')}>記録方法を設定</button>
      </Show>
      <Show when={mode() === 'state' && data().policy.enabled && data().policy.engine !== 'vellium'}>
        <p class="muted">状態エンジン　従来のエンジン</p>
        <button class="outline" onClick={() => showMode('policy')}>状態エンジンを設定</button>
      </Show>
      <Show when={mode() === 'sources' && data().policy.enabled}>
        <For each={[...data().sources].reverse()} fallback={<p>有効化した後で受け取った発言はまだありません。</p>}>{row =>
          <Observation row={row} disabled={disabled() || changed()} open={() => open(row.message_id)}
            save={edit => void save({ observation: { message_id: row.message_id, revision: row.revision, ...edit } })} />
        }</For>
      </Show>
      <Show when={mode() === 'state' && data().projection}>{projection => <>
        <button class="outline" disabled={disabled() || !data().sources.length || changed() || !data().policy.present ||
          (data().policy.engine === 'vellium' && !canAnalyze(data().policy))}
          onClick={() => void save({}, true)}>最後の応答を分析</button>
        <Show when={data().policy.engine === 'vellium'}>
          <Show when={active(data().policy)} fallback={<>
            <p>この会話では Vellium の状態処理を停止しています。</p>
            <button class="outline" onClick={() => showMode('policy')}>動作モードを確認</button>
          </>}>
            <Show when={projection().vellium} fallback={<p role="alert">Vellium の状態を取得できませんでした。</p>}>
              {view => <>
                <Show when={own() && canAnalyze(data().policy) && data().sources.some(row =>
                  row.visible && row.kind==='baseline' && row.role==='assistant' && !view().data.done.includes(row.message_id))}>
                  <p class="muted">停止中の未分析の応答あり</p>
                  <button class="outline" disabled={disabled() || changed()}
                    onClick={() => void save({backfill:true}, true)}>停止中の応答も分析</button>
                </Show>
                <VelliumState view={view()} open={open}/>
                <Show when={own()}>
                  <VelliumHistory history={view()} character={data().character.character_id} open={open}/>
                </Show>
              </>}
            </Show>
          </Show>
        </Show>
        <Show when={data().policy.engine !== 'vellium'}>
        <h3>短期の感情と長期の気分</h3>
        <Measures values={projection().state.emotions} labels={feelings} />
        <Measures values={{ mood: projection().state.mood }} labels={{ mood: '気分' }} signed />
        <h3>人格と成長</h3>
        <Measures values={Object.fromEntries(Object.keys(traits).map(k => [k, projection().state.traits[k] ?? 50]))} labels={traits} />
        <For each={projection().state.development}>{item => <p>{describe(item.change)}</p>}</For>
        <h3>人物への感情</h3>
        <For each={Object.entries(projection().state.relationships)} fallback={<span class="muted">記録なし</span>}>{([target, values]) =>
          <div>{target}<Measures values={values} labels={relationships} signed /></div>
        }</For>
        <h3>記憶</h3>
        <input type="search" aria-label="記憶の検索" placeholder="記憶を絞り込む…" value={query()} onInput={e => setQuery(e.currentTarget.value)} />
        <For each={projection().state.memories.filter(m => m.text.toLowerCase().includes(query().trim().toLowerCase()))}
          fallback={<span class="muted">該当する記憶はありません</span>}>{memory =>
            <div class={css.memory}>
              <span class="muted">{categories[memory.category]}　重要度 {memory.importance}　確信度 {memory.confidence}
                {memory.pinned ? '　固定' : ''}{memory.archived ? '　アーカイブ' : memory.recalled ? '　想起' : ''}</span>
              <p>{memory.text}</p><button onClick={() => open(memory.source.message_id)}>発言を確認</button>
            </div>
          }</For>
        <h3>信念・目標・内省</h3>
        <For each={[...projection().state.beliefs, ...Object.values(projection().state.goals), ...projection().state.reflections]}
          fallback={<span class="muted">記録なし</span>}>{item => <p>{describe(item.change)}</p>}</For>
        <details><summary>会話で参照する背景文</summary><p class={css.pre}>{projection().notes || '背景文なし'}</p></details>
        </Show>
      </>}</Show>
  </div>;
}

export function CharacterState(props: { page: ScreenProps; character: string; session: string; embedded?: boolean }) {
  const path = createMemo(() => `/api/conversations/${part(props.session)}/character-engine/${part(props.character)}`);
  const identity = createMemo(() => ({owner:props.page.user?.id,path:path()}));
  return <Show keyed when={identity()}>{key => <Read<State> path={key.path}>{(data, refresh) =>
    <Show when={(!data.character.owner_id || data.character.owner_id===key.owner) &&
      data.character.character_id===props.character && data.character.session_id===props.session}
      fallback={<p role="alert">会話状態の所有者または対象を確認できません。</p>}>
      <Inspector initial={data} page={props.page} path={path()} reload={refresh} embedded={props.embedded} />
    </Show>
  }</Read>}</Show>;
}
