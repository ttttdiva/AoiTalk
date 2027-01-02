import { createEffect, createMemo, createSignal, For, Show, untrack } from 'solid-js';

import { api, ApiError, json, message, type ScreenProps } from '../../../platform';
import { ComboBox } from '../../../shell/ComboBox';
import { modelName, providerName as sourceName } from '../../localModels';
import { action, createLiveRefresh, createQuery } from '../../operations/async';
import { automationPath, cardWords, duration, failureNote, label, timestamp, type Automation, type Destination, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { MainHead, MainScroll } from '../../operations/Frame';
import { clearExecution, exclusive, manualExecutionKey, pendingExecution, runOnce } from './manualExecution';
import { Confirm, Facts, Field, Section, Segment, toneClass, type Tone } from '../../operations/parts';
import { editableAutomation, filterTitles, methods, scheduleText } from './schedule';
import { AutomationForm } from './settingsAutomationForm';
import { Note, SettingsPane, when, type ItemProps } from '../../operations/settingsShared';
import { admin } from '../../operations/settingsStore';
import { ActionState, ReadState } from '../../operations/shared';
import { createKept } from './kept';

export type Automations = ReturnType<typeof createQuery<Automation[]>>;
export interface AutomationProps extends ItemProps { list: Automations }
type Run = Schema['AutomationRunView'];
const allowed = (screen: ScreenProps) => screen.capabilities?.features.autonomous_agent_runtime === true;
export const failed = (row: Automation) => row.enabled && ['failed', 'dead_letter'].includes(row.last_run?.state ?? '');
const active = (state: string) => ['pending', 'dispatching', 'running'].includes(state);
const stateText = (state: string) => state === 'dispatching' ? '開始中' : state === 'dead_letter' ? '失敗' : state === 'pending' ? '順番待ち' : label(state);
const tone = (state: string): Tone => ['failed', 'dead_letter'].includes(state) ? 'bad' : state === 'succeeded' || state === 'completed' ? 'ok' : undefined;
const sources: Record<string, string> = { manual: '手動', schedule: '予定', event: 'イベント', task: 'タスク' };

/** 手動の実行を受け付けたか分からない時の番号。端末に残し、同じ番号で送り直す。 */
function createReceipt(screen: () => ScreenProps, id: () => string) {
  const key = createMemo(() => manualExecutionKey(screen().user?.id, id()));
  const [pending, setPending] = createSignal('');
  const [problem, setProblem] = createSignal('');
  function load(storage: string) {
    try { setPending(pendingExecution(storage)); setProblem(''); } catch (reason) { setPending(''); setProblem(message(reason)); }
  }
  createEffect(key, storage => {
    load(storage);
    const changed = (event: StorageEvent) => { if (event.key === storage || !event.key) load(storage); };
    window.addEventListener('storage', changed);
    return () => window.removeEventListener('storage', changed);
  });
  return { key, pending, problem, read: () => load(untrack(key)) };
}
type Receipt = ReturnType<typeof createReceipt>;

function saveEnabled(props: AutomationProps, row: Automation, enabled: boolean, work: ReturnType<typeof action>) {
  void work.run(() => api<Automation>(automationPath(row.id) + '/state', json('PATCH', { enabled })), result => {
    if (result?.id !== row.id || result.enabled !== enabled) { work.setError('保存結果を確認できませんでした。'); return; }
    props.list.replace((props.list.data() ?? []).map(item => item.id === row.id ? result : item));
  });
}

/** 次の実行。予定の時刻を5分過ぎても動いていない時は、時刻ではなくそのことを出す。
 * 予定より後に動いた記録がある時は、残っている予定の時刻が古いだけなので「未定」にする。 */
export function nextRun(row: Pick<Automation, 'next_run_at' | 'last_run'>, now = Date.now()): 'late' | 'unknown' | 'planned' {
  const due = timestamp(row.next_run_at);
  if (!(now - due > 300_000)) return 'planned';
  return timestamp(row.last_run?.created_at) >= due ? 'unknown' : 'late';
}
function Next(props: { row: Automation; off: string }) {
  const state = () => props.row.enabled ? nextRun(props.row) : undefined;
  return <span class={state() === 'late' ? css.wt : undefined} title={state() === 'late' ? '予定は ' + when(props.row.next_run_at) : undefined}>
    {!state() ? props.off : state() === 'late' ? '予定時刻を超過' : state() === 'unknown' ? '未定' : when(props.row.next_run_at) || 'なし'}</span>;
}

function Line(props: AutomationProps & { row: Automation; shown: boolean; work: ReturnType<typeof action> }) {
  const receipt = createReceipt(() => props.screen, () => props.row.id);
  const last = () => props.row.last_run;
  return <div class={[css.li, css.au]} aria-current={props.shown ? 'true' : undefined}>
    <button type="button" class={css.nm} onClick={() => props.go('automation', props.row.id)}>{props.row.name} ›</button>
    <span>{scheduleText(props.row.trigger)}</span>
    <Next row={props.row} off="一時停止中" />
    <span class={last() ? toneClass(tone(last()!.state)) : undefined}>{last() ? stateText(last()!.state) + '（' + when(last()!.created_at) + '）' : '未実行'}</span>
    <Show when={editableAutomation(props.row)} fallback={<span>システム</span>}>
      <button type="button" class={css.sw} role="switch" aria-checked={props.row.enabled ? 'true' : 'false'} aria-label={props.row.name + 'を有効にする'}
        disabled={!allowed(props.screen) || !props.screen.online || props.work.busy() || !!receipt.pending() || !!receipt.problem()}
        onClick={() => saveEnabled(props, props.row, !props.row.enabled, props.work)} />
    </Show>
  </div>;
}

type Selection = Schema['ModelSelectionView'];
const selectionPath = '/api/settings/model-selection';
const createSelection = (on: () => boolean) => createQuery<Selection>(() => on() ? selectionPath : undefined);
const targetName = (row: { provider: string; model: string }, options: Selection['options'] = []) => {
  const known = options.find(item => item.provider === row.provider && item.model === row.model);
  return known ? modelName(known.provider, { ...known, id: known.model }) : row.model;
};

export function AutomationMain(props: AutomationProps & { shown: string | undefined }) {
  const work = action();
  const selection = createSelection(() => admin(props.screen));
  const broken = createMemo(() => props.list.data()?.find(failed));
  const now = () => selection.data()?.project_automation;
  return <>
    <MainHead back="項目の一覧" onBack={() => props.go()} title="自動化"
      action={<Show when={allowed(props.screen)}><button type="button" class={css.go} disabled={!props.screen.online} onClick={() => props.go('automation', 'new')}>新規作成</button></Show>} />
    <MainScroll>
      <Show when={!allowed(props.screen)}><Note>自動化の実行不可</Note></Show>
      <ReadState busy={props.list.busy()} error={props.list.error()} retry={() => void props.list.reload()} present={!!props.list.data()} />
      <Show when={props.list.data()}>{rows => <div class={css.tb}>
        <div class={[css.li, css.au, css.thead]} aria-hidden="true"><span>名前</span><span>開始条件</span><span>次の実行</span><span>前回</span><span>有効</span></div>
        <For each={rows()} keyed={row => row.id} fallback={<p class={css.dimt}>自動化はまだありません。</p>}>{row => <Line {...props} row={row()} shown={props.shown === row().id} work={work} />}</For>
      </div>}</Show>
      <ActionState state={work} />
      <Show when={broken()}>{row => <div class={css.opts}><button type="button" class={css.btn} onClick={() => props.go('automation', row().id)}>エラー詳細</button></div>}</Show>
      <Show when={admin(props.screen)}>
        <ReadState busy={selection.busy()} error={selection.error()} retry={() => void selection.reload()} present={!!selection.data()} />
        <Show when={now()}>{current => <div class={css.form}>
          <Field name="使用モデル">
            <span>{current().mode === 'inherit' ? '会話と同じ' + (current().model ? '（' + targetName(current(), selection.data()?.options) + '）' : '') :
            targetName(current(), selection.data()?.options) + ' · ' + sourceName(current().provider)}</span>
            <button type="button" class={css.btn} onClick={() => props.go('automation', 'model')}>変更</button></Field></div>}</Show>
      </Show>
    </MainScroll>
  </>;
}

const prices: Record<Selection['options'][number]['billing'], string> = { free: '無料', subscription: '定額', local: 'ローカル', paid: '従量課金' };
function ModelChoice(props: AutomationProps) {
  const selection = createSelection(() => admin(props.screen));
  return <SettingsPane item="automation" title="使用モデル" go={props.go}>
    <ReadState busy={selection.busy()} error={selection.error()} retry={() => void selection.reload()} present={!!selection.data()} />
    <Show when={selection.data()?.revision} keyed>{_revision => <ModelForm {...props} data={selection.data()!} saved={value => { selection.replace(value); props.go('automation'); }} />}</Show>
    <Show when={!admin(props.screen)}><Note>管理者専用</Note></Show>
  </SettingsPane>;
}
function ModelForm(props: AutomationProps & { data: Selection; saved: (value: Selection) => void }) {
  const now = () => props.data.project_automation;
  const idOf = (row: { provider: string; model: string }) => JSON.stringify([row.provider, row.model]);
  const kept = createKept<{ mode: 'inherit' | 'dedicated'; picked: string }>(() => props.screen, () => 'automation-model',
    () => ({ mode: now().mode, picked: now().mode === 'dedicated' ? idOf(now()) : '' }));
  const [mode, setMode] = kept.field('mode'), [picked, setPicked] = kept.field('picked');
  const work = action();
  // 専用の接続情報がある間は、同じ提供元のモデルだけを選べる。
  const options = createMemo(() => props.data.options.filter(row => !row.disabled_by && row.automation && (!now().provider_locked || now().mode === 'inherit' || row.provider === now().provider)));
  const target = () => options().find(row => idOf(row) === picked());
  const current = () => props.data.options.find(row => idOf(row) === idOf(now()));
  const dirty = () => mode() !== now().mode || mode() === 'dedicated' && picked() !== idOf(now());
  function save() {
    const row = mode() === 'inherit' ? props.data.inherited : target();
    if (!row || !props.screen.online || !dirty()) return;
    const body: Schema['ModelSelectionUpdate'] = mode() === 'inherit' ? { expected_revision: props.data.revision, mode: 'inherit' } :
      { expected_revision: props.data.revision, mode: 'dedicated', provider: row.provider, model: row.model, billing: row.billing };
    const wanted = mode();
    function saved(result: Selection) {
      if (result.project_automation?.mode !== wanted || result.project_automation.model !== row!.model) { work.setError('保存結果を確認できませんでした。'); return; }
      kept.clear();
      props.saved(result);
    }
    void work.run(kept.send(() => api<Selection>(selectionPath, json('PUT', body))), saved);
  }
  return <form class={css.fieldset} onSubmit={e => { e.preventDefault(); save(); }}>
    <kept.Notice />
    <Segment label="使用モデル" value={mode()} options={[['inherit', '会話と同じ'], ['dedicated', '専用モデル']]} change={value => setMode(value)} />
    <Show when={mode() === 'dedicated'} fallback={<p class={css.dimt}>{now().mode === 'inherit' && current()?.disabled_by ? targetName(now(), props.data.options) : props.data.inherited ? targetName(props.data.inherited, props.data.options) : '会話のモデルを確認できません。'}</p>}>
      <div class={css.fl}><b>専用モデル</b><ComboBox label="専用モデル" value={picked()} placeholder="モデルを選択" change={id => setPicked(id)}
        options={[...options().map(row => ({ value: idOf(row), label: modelName(row.provider, { ...row, id: row.model }), detail: sourceName(row.provider) + ' · ' + prices[row.billing] })),
          ...(now().mode === 'dedicated' && picked() === idOf(now()) && !target() ? [{ value: picked(), label: targetName(now(), props.data.options) }] : [])]} /></div>
      <Show when={target()?.billing === 'paid'}><p role="alert" class={css.none}>実行ごとに従量課金</p></Show>
    </Show>
    <ActionState state={work} />
    <div class={css.opts}>
      <button type="button" class={css.btn} disabled={work.busy()} onClick={() => { kept.clear(); props.go('automation'); }}>キャンセル</button>
      <button type="submit" class={css.go} disabled={work.busy() || !props.screen.online || !dirty() || (mode() === 'dedicated' ? !target() : !props.data.inherited)}>{work.busy() ? '保存中…' : '保存'}</button>
    </div>
  </form>;
}

function Runs(props: AutomationProps & { row: Automation; receipt: Receipt; run: () => void; fresh: () => void; busy: boolean; tick: number }) {
  const history = createQuery<Schema['AutomationHistoryResponse']>(() => automationPath(props.row.id) + '/history');
  const [open, setOpen] = createSignal('');
  createEffect(() => props.tick, (tick, before) => { if (before !== undefined && tick !== before) void history.reload(); });
  createLiveRefresh(() => props.screen.online && !!history.data()?.runs.some(run => active(run.state)), () => { if (!history.busy()) void history.reload(); }, 10_000);
  const spent = (run: Run) => run.finished_at ? duration(run.created_at, run.finished_at) : '';
  return <Section title="実行履歴">
    <ReadState busy={history.busy()} error={history.error()} retry={() => void history.reload()} present={!!history.data()} />
    <div class={css.tb}>
      <Show when={props.receipt.pending()}><div class={[css.li, css.hs]}>
        <span>受付時刻は不明</span><b class={css.bd}>受付を確認できません</b><span>手動</span>
        <p>実行済みの可能性があります。
          <button type="button" class={css.lnk} disabled={props.busy || !props.screen.online || !props.row.enabled} onClick={() => props.run()}>再送</button>　
          <button type="button" class={css.lnk} disabled={props.busy || !props.screen.online || !props.row.enabled} onClick={() => props.fresh()}>新規実行</button></p>
      </div></Show>
      <For each={history.data()?.runs ?? []} keyed={run => run.id}>{run => <div class={[css.li, css.hs]}>
        <span>{when(run().created_at)}</span><b class={toneClass(tone(run().state))}>{stateText(run().state)}</b>
        <span>{[sources[run().source] ?? run().source, spent(run()), run().attempts > 1 && run().attempts + '回目'].filter(Boolean).join(' · ')}</span>
        <Show when={run().error}><p class={css.bd}>{failureNote(run().error)}</p></Show>
        <Show when={allowed(props.screen) && run().card_id}>{id => <p><button type="button" class={css.lnk} onClick={() => props.screen.navigate('work', id())}>チャット ›</button>{run().card_status ? ' ' + ((cardWords as Record<string, string>)[run().card_status!] ?? '') : ''}</p>}</Show>
        <Show when={run().result && !run().card_id}><div style={{ 'grid-column': '1 / -1' }}>
          <button type="button" class={css.lnk} aria-expanded={open() === run().id ? 'true' : 'false'} onClick={() => setOpen(id => id === run().id ? '' : run().id)}>結果 ›</button>
          <Show when={open() === run().id}><pre class={css.code}>{resultText(run().result!)}</pre></Show></div></Show>
      </div>}</For>
    </div>
    <Show when={history.data() && !history.data()!.runs.length && !props.receipt.pending()}><p class={css.dimt}>まだ実行していません。</p></Show>
  </Section>;
}
function resultText(value: Record<string, unknown>) {
  const texts = Object.values(value);
  return texts.length === 1 && typeof texts[0] === 'string' ? texts[0] : JSON.stringify(value, null, 2);
}

function Detail(props: AutomationProps & { row: Automation }) {
  const work = action();
  const [confirm, setConfirm] = createSignal(false);
  const [tick, setTick] = createSignal(0);
  const receipt = createReceipt(() => props.screen, () => props.row.id);
  const projects = createQuery<{ projects: Destination[] }>(() => props.row.project_id ? '/api/projects' : undefined);
  const agents = createQuery<Schema['AgentIdentityListResponse']>(() => props.row.agent_id ? '/api/agents?limit=200' : undefined);
  const editable = () => allowed(props.screen) && editableAutomation(props.row);
  const locked = () => work.busy() || !props.screen.online;
  const uncertain = () => !!receipt.pending() || !!receipt.problem();
  const event = () => props.row.trigger.kind === 'event' ? props.row.trigger : undefined;
  function refresh() { receipt.read(); setTick(value => value + 1); void props.list.reload(); }
  function accepted() { work.setNotice('実行を受け付けました。'); refresh(); }
  function run() {
    if (!editable() || !props.row.enabled || locked() || receipt.problem()) return;
    const id = props.row.id, user = props.screen.user?.id, expected = receipt.pending();
    void work.run(() => runOnce(user, id, expected), accepted, reason => {
      receipt.read();
      return !(reason instanceof ApiError) || !reason.status || reason.status >= 500 ? '応答がなく、受付を確認できません。実行履歴を確認してください。' : message(reason);
    });
  }
  /** 前の番号を捨て、別の実行として送る。 */
  function fresh() {
    if (!editable() || !props.row.enabled || locked() || !receipt.pending()) return;
    const id = props.row.id, user = props.screen.user?.id, key = receipt.key(), old = receipt.pending();
    void work.run(async () => { await exclusive(key, async () => clearExecution(key, old)); return runOnce(user, id, ''); },
      accepted, reason => { receipt.read(); return message(reason); });
  }
  function remove() {
    if (!editable() || locked() || uncertain()) return;
    const id = props.row.id;
    function removed() {
      props.list.replace((props.list.data() ?? []).filter(row => row.id !== id));
      props.go('automation');
    }
    void work.run(() => api(automationPath(id), { method: 'DELETE' }), removed);
  }
  return <SettingsPane item="automation" title={props.row.name} go={props.go}>
    <p class={css.say}>{props.row.goal}</p>
    <Show when={editable()} fallback={<Note>{editableAutomation(props.row) ? '閲覧のみ' : 'システム管理・閲覧のみ'}
      <Show when={props.row.system_key?.startsWith('crowdworks:')}> <button type="button" class={css.lnk} onClick={() => props.go('connections')}>外部連携 ›</button></Show></Note>}>
      <Show when={receipt.problem()}><p class={css.none} role="alert">{receipt.problem()} <button type="button" class={css.lnk} onClick={receipt.read}>再取得</button></p></Show>
      <div class={css.opts}>
        <Show when={props.row.enabled}><button type="button" class={css.go} disabled={locked() || uncertain()} onClick={run}>今すぐ実行</button></Show>
        <button type="button" class={css.btn} disabled={locked() || uncertain()} onClick={() => saveEnabled(props, props.row, !props.row.enabled, work)}>{props.row.enabled ? '一時停止' : '再開'}</button>
        <button type="button" class={css.btn} disabled={locked() || uncertain()} onClick={() => props.go('automation', props.row.id + '~edit')}>編集</button>
        <button type="button" class={[css.btn, css.dn]} disabled={locked() || uncertain()} onClick={() => setConfirm(true)}>削除</button>
      </div>
      <Show when={confirm()}><Confirm text={'「' + props.row.name + '」を削除しますか？ 実行待ちの処理も取り消されます。'} yes="削除する" busy={locked()} cancel={() => setConfirm(false)} run={remove} /></Show>
      <ActionState state={work} />
    </Show>
    <Facts rows={[
      ['状態', props.row.enabled ? '有効' : '一時停止中'],
      ['開始条件', scheduleText(props.row.trigger)],
      ['次の実行', <Next row={props.row} off="なし" />],
      ['実行方法', props.row.execution_mode === 'card' ? 'チャットで進める' : '直接実行'],
      ['プロジェクト', props.row.project_id ? <button type="button" class={css.lnk} onClick={() => props.screen.navigate('projects', props.row.project_id!)}>{projects.data()?.projects.find(row => row.id === props.row.project_id)?.name ?? 'プロジェクトを開く'}</button> : '個人'],
      ['実行者', props.row.agent_id ? agents.data()?.agents.find(row => row.id === props.row.agent_id)?.display_name ?? '登録済みの実行者' : '既定'],
      ['イベントの条件', [...Object.entries(event()?.filters ?? {}).map(([key, value]) => (filterTitles[key] ?? key) + ' ' + value), event()?.semantic_condition].filter(Boolean).join('、')],
      ['手順', props.row.steps?.length ? <ol><For each={props.row.steps}>{step => <li>{step.kind === 'ai' ? methods.ai + '：' + step.instruction : (methods as Record<string, string>)[step.procedure ?? ''] ?? step.procedure}
        <Show when={step.kind === 'procedure' && Object.keys(step.parameters ?? {}).length}><pre class={css.code}>{JSON.stringify(step.parameters, null, 2)}</pre></Show></li>}</For></ol> : ''],
      ['遅延時の扱い', props.row.missed_policy === 'skip' ? '見送る' : '直近の1回を実行'],
      ['重複時の扱い', props.row.overlap_policy === 'skip' ? '見送る' : '完了を待つ'],
      ['通知', { none: 'なし', failure: '失敗時', all: '毎回' }[props.row.notify]],
    ]} />
    <Runs {...props} receipt={receipt} run={run} fresh={fresh} busy={work.busy()} tick={tick()} />
  </SettingsPane>;
}

export function AutomationPane(props: AutomationProps & { shown: string | undefined }) {
  const editing = () => props.id?.endsWith('~edit') === true;
  const row = createMemo(() => props.list.data()?.find(item => item.id === props.shown));
  function saved(value: Automation) {
    props.list.replace([...(props.list.data() ?? []).filter(item => item.id !== value.id), value]);
    void props.list.reload();
    props.go('automation', value.id);
  }
  return <Show when={props.id !== 'model'} fallback={<ModelChoice {...props} />}>
    <Show when={props.id !== 'new' || !allowed(props.screen)} fallback={
      <SettingsPane item="automation" path="新規作成" title="自動化の作成" go={props.go}>
        <AutomationForm screen={props.screen} saved={saved} cancel={() => props.go('automation')} /></SettingsPane>}>
      <Show when={row()?.id} keyed fallback={<Show when={props.id}><SettingsPane item="automation" title="自動化" go={props.go}>
        <ReadState busy={props.list.busy()} error={props.list.error()} retry={() => void props.list.reload()} present={!!props.list.data()} />
        <Show when={props.list.data()}><p class={css.none}>この自動化は見つかりません。</p></Show>
      </SettingsPane></Show>}>{id =>
        <Show when={editing() && allowed(props.screen) && editableAutomation(row()!)} fallback={<Detail {...props} row={row()!} />}>
          <SettingsPane item="automation" path="編集" title="自動化の編集" go={props.go}>
            <AutomationForm screen={props.screen} original={row()!} saved={saved} cancel={() => props.go('automation', id)} /></SettingsPane>
        </Show>}</Show>
    </Show>
  </Show>;
}
