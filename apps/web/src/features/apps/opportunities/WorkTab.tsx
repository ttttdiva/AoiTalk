import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';

import { api } from '../../../platform';
import { action, createLiveRefresh, createQuery } from '../../operations/async';
import { entity, root, sourceUrl, stateName } from './business';
import { date, dueText, timestamp, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import type { TabProps } from '../../operations/dots';
import { Body, MainHead, MainScroll, PaneHead, PaneScroll } from '../../operations/Frame';
import { Chip, Group, Pick, Posting, Row, Section, type Tone } from '../../operations/parts';
import { nonempty } from '../../operations/protocol';
import { ActionState, ReadState } from '../../operations/shared';
import { Attachments, CreateWork, DraftRecords, draftPrice, Evaluations, Fulfillment, Propose, type Detail } from './WorkRecords';

type Work = Schema['WorkItemResponse'];
type View = 'current' | 'passed' | 'archived';
const path = root + '/worklist';
type Place = Work['group'] | 'late';
const groups: [Place, string, Tone][] = [['confirm', '要確認', 'wait'], ['active', '進行中', 'run'], ['reply', '先方の返事待ち', undefined], ['new', '新着', undefined], ['late', '締切切れ', undefined]];
/** 一覧での置き場所。応募の締切が過ぎた確認待ちは、もう答えても間に合わないので分ける。 */
export const placeOf = (row: Pick<Work, 'group' | 'state' | 'deadline_passed'>): Place =>
  row.group === 'confirm' && row.deadline_passed && row.state === 'proposed' ? 'late' : row.group;
const names: Record<Place, string> = { late: '締切切れ', confirm: '要確認', active: '進行中', reply: '先方の返事待ち', new: '新着', passed: '見送り', archived: '見送り' };
export const workStages = ['新着', '選定', '応募文作成', '確認', '応募済み', '制作', '納品'];
const states: Record<string, string> = {
  proposed: '応募の承認待ち', uncertain: '応募の結果を確認中', failed: '応募に失敗', approved: '承認済み · 送信待ち', attempting: '送信中', applied: '応募済み',
  contract: '契約中', review: '納品物の確認待ち', drafted: '応募文あり', adopted: '候補', pending: '判定待ち', registered: '未判定', unread: '募集文を未取得',
  rejected: '見送り', archived: '自分で見送り', cancelled: '取り消し',
};
export const workState = (row: Pick<Work, 'state'>) => Object.hasOwn(states, row.state) ? states[row.state]! : stateName(row.state);

/** 今いる段階。2つ目の値は、本人の確認で止まっているかどうか。 */
export function workStage(row: Pick<Work, 'group' | 'state'>): [number, 'wait' | 'run' | undefined] {
  switch (row.group) {
    case 'confirm': return [3, 'wait'];
    case 'reply': return [4, 'run'];
    case 'active': return row.state === 'contract' ? [5, 'run'] : row.state === 'review' ? [6, 'wait'] : [3, 'run'];
    case 'new': return row.state === 'drafted' ? [2, 'run'] : [1, 'run'];
    default: return [1, undefined];
  }
}
export function reward(row: Work) {
  const text = row.reward_text?.replace(/^固定報酬制\s*/, '').replace(/^時間単価制\s*/, '時給 ');
  if (text) return text;
  if (row.reward_yen != null) return (row.reward_unit === 'hour' || row.reward_kind === 'hourly' ? '時給 ' : '') + row.reward_yen.toLocaleString() + '円';
  return '';
}
const day = (value?: string | null) => { const at = timestamp(value); return Number.isFinite(at) ? new Date(at).toLocaleDateString('ja-JP', { month: 'numeric', day: 'numeric' }) : ''; };
const note = (row: Work) => placeOf(row) === 'late' ? '締切切れ' : [row.deadline_at ? row.deadline_passed ? '締切切れ' : day(row.deadline_at) + 'まで' : '', workState(row)].filter(Boolean).join(' · ');

function createList(view: () => View, word: () => string) {
  const [pages, setPages] = createSignal(1);
  const query = createQuery<{ items: Work[]; more: boolean; passed: number; archived: number }>(() => path + '?' + new URLSearchParams({ view: view(), ...(word() && { query: word() }), pages: String(pages()) }),
    async (url, signal) => {
      const params = new URL(url, location.origin).searchParams, count = Number(params.get('pages'));
      params.delete('pages');
      const items = new Map<string, Work>();
      let last: Schema['WorkListResponse'] | undefined;
      for (let page = 0; page < count; page++) {
        last = await api<Schema['WorkListResponse']>(path + '?' + params + '&limit=100&offset=' + page * 100, { signal });
        for (const row of last.items) items.set(row.id, row);
        if (!last.more) break;
      }
      return { items: [...items.values()], more: !!last?.more, passed: last?.passed_count ?? 0, archived: last?.archived_count ?? 0 };
    });
  return { query, more: () => setPages(value => value + 1), reset: () => setPages(1) };
}
type List = ReturnType<typeof createList>;

function WorkList(props: TabProps & { list: List; view: View; setView: (view: View) => void; word: string; setWord: (text: string) => void; current: string | undefined; open: (id: string) => void }) {
  let timer: number | undefined;
  function search(text: string) { clearTimeout(timer); timer = window.setTimeout(() => { props.list.reset(); props.setWord(text.trim()); }, 350); }
  function show(view: View) { props.list.reset(); props.setView(view); }
  const rows = () => props.list.query.data()?.items ?? [];
  const item = (row: () => Work) => <Row title={row().title || '案件名なし'} time={reward(row())} status={note(row())} tone={placeOf(row()) === 'confirm' ? row().state === 'failed' ? 'bad' : 'wait' : undefined}
    current={props.current === row().id} open={() => props.open(row().id)} />;
  return <>
    <div style={{ display: 'flex', 'align-items': 'center', 'padding-inline-end': '10px' }}>
      <input type="search" class={css.find} style={{ flex: '1' }} name="work_search" placeholder="案件を検索" aria-label="案件を検索" autocomplete="off" onInput={e => search(e.currentTarget.value)} />
      <button type="button" class={css.sq} aria-label="案件を登録" title="案件を登録" aria-current={props.current === 'new' ? 'true' : undefined} onClick={() => props.open('new')}>
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14" /></svg></button>
    </div>
    <Show when={!props.word && props.view !== 'current'}>
      <button type="button" class={css.lnk} style={{ margin: '4px 12px 0' }} onClick={() => show('current')}>‹ 今の案件</button>
      <div class={css.chips} style={{ padding: '4px 12px 6px' }} role="group" aria-label="見送りの種類">
        <Chip on={props.view === 'passed'} click={() => show('passed')}>条件外（直近7日間） {props.list.query.data()?.passed}</Chip>
        <Chip on={props.view === 'archived'} click={() => show('archived')}>自分で見送り {props.list.query.data()?.archived}</Chip>
      </div>
    </Show>
    <div class={css.scroll}>
      <ReadState busy={props.list.query.busy()} error={props.list.query.error()} retry={() => void props.list.query.reload()} present={!!props.list.query.data()} />
      <Show when={props.list.query.data()}>{data => <>
        <Show when={props.view === 'current' && !props.word} fallback={<For each={rows()} keyed={row => row.id} fallback={<p class={css.g}>該当する案件はありません</p>}>{item}</For>}>
          <For each={groups}>{([key, name, tone]) => { const own = () => rows().filter(row => placeOf(row) === key); return <Show when={own().length}>
            <Group name={name} count={own().length} tone={tone}><For each={own()} keyed={row => row.id}>{item}</For></Group></Show>; }}</For>
          <Show when={!rows().length}><p class={css.g}>今の案件はありません</p></Show>
        </Show>
        <Show when={data().more}><button type="button" class={css.lnk} style={{ margin: '10px 14px' }} disabled={props.list.query.busy()} onClick={props.list.more}>続きを表示</button></Show>
        <Show when={props.view === 'current' && !props.word}>
          <button type="button" class={css.lnk} style={{ margin: '12px 14px' }} onClick={() => show('passed')}>見送り {data().passed + data().archived}件 ›</button></Show>
      </>}</Show>
    </div>
  </>;
}

function Steps(props: { row: Work }) {
  const now = () => workStage(props.row);
  return <div class={css.steps} role="img" aria-label={'今の段階：' + (now()[1] ? workStages[now()[0]] : '見送り')}><For each={workStages}>{(name, i) =>
    <span data-s={i() < now()[0] ? 'done' : i() === now()[0] ? now()[1] : undefined}>{name}</span>}</For></div>;
}

function Center(props: TabProps & { query: ReturnType<typeof createDetail>; asked: string | undefined; ask: (text: string) => void; changed: () => void }) {
  const changes = action();
  const refresh = () => { void props.query.reload(); props.changed(); };
  const row = () => props.query.data();
  const work = () => row()?.work;
  const latest = () => row()?.drafts?.find(draft => nonempty(draft.message));
  const estimate = () => row()?.evaluations?.find(entry => typeof entry.estimated_effort_hours === 'number');
  const label = () => '案件「' + (row()?.title ?? '') + '」（番号 ' + (row()?.id ?? '') + '）';
  const contract = () => props.screen.user?.role === 'admin' && row()?.status === 'contract_accepted' && /^https?:\/\/(?:www\.)?crowdworks\.jp\//i.test(sourceUrl(row()?.source_url) ?? '');
  function archive(back: boolean) {
    const id = row()?.id ?? '';
    if (!id || !props.screen.online || changes.busy()) return;
    function request() { return api(entity('opportunities', id) + (back ? '/restore' : '/archive'), { method: 'POST' }); }
    void changes.run(request, refresh);
  }
  /** AoiDotsに頼む。送れなかった時は、頼んだことにしない。 */
  function ask(text: string, done: string) {
    if (props.dots.tell(text)) props.ask(done);
    else changes.setError('AoiDotsに送れません。');
  }
  const deciding = () => work()?.group === 'new' && !latest() && !props.asked;
  /** 選ばれなかった時の理由は、応募に進んだ案件には出さない。 */
  const why = () => { const now = work(); return now?.reason && !(now.reason.startsWith('この巡回では') && ['confirm', 'active', 'reply'].includes(now.group)) ? now.reason : undefined; };
  return <>
    <MainHead back="案件の一覧" onBack={() => props.dots.setLevel('list')} path={['案件', work() ? names[placeOf(work()!)] : ''].filter(Boolean)} title={row()?.title || '案件'} status={why()} />
    <MainScroll>
      <ReadState busy={props.query.busy()} error={props.query.error()} retry={refresh} present={!!row()} />
      <Show when={row()}>{current => <>
        <Show when={work()}>{now => <>
          <Steps row={now()} />
          <div class={css.kv}>
            <div>報酬<b>{reward(now()) || '記載なし'}</b></div>
            <div>納期<b>{now().delivery_text || (nonempty(latest()?.delivery_estimate) ? String(latest()!.delivery_estimate) : '記載なし')}</b></div>
            <div>想定時間<b>{estimate() ? String(estimate()!.estimated_effort_hours) + '時間' : '未評価'}</b></div>
            <Show when={now().deadline_at}>{at => <div>応募の締切<b class={now().deadline_passed ? css.bd : undefined}>{dueText(at())}{now().deadline_passed ? '（終了）' : ''}</b></div>}</Show>
            <div>状況<b>{props.asked ?? workState(now())}</b></div>
          </div>
        </>}</Show>
        <Section title="応募文">
          <Show when={latest()} fallback={<p class={css.dimt}>応募文はまだありません。</p>}>{draft => <>
            <p class={[css.box, css.pre]}>{String(draft().message)}</p>
            <Show when={draftPrice(draft())}><p class={css.dimt} style={{ 'margin-top': '6px' }}>{draftPrice(draft())}</p></Show>
            <Attachments ids={draft().artifact_version_ids} />
          </>}</Show>
        </Section>
        <ActionState state={changes} />
        <Show when={deciding()} fallback={<>
          <Show when={work()?.group === 'new' && work()?.state === 'drafted'}><Propose screen={props.screen} row={current()} refresh={refresh} done={() => { void props.dots.actions.reload(); refresh(); }} /></Show>
          <div class={css.opts}>
            <Show when={work()?.group === 'confirm' && work()?.action_id}>{id => <button type="button" class={css.go} onClick={() => props.dots.open('confirm', 'act~' + id())}>「確認」で開く</button>}</Show>
            <Show when={props.dots.desk}><button type="button" class={css.btn} onClick={() => props.dots.consult(label() + 'について、')}>AoiDotsに相談</button></Show>
            <button type="button" class={css.btn} disabled={!props.screen.online || changes.busy()} onClick={() => archive(current().status === 'archived')}>{current().status === 'archived' ? '一覧に戻す' : work()?.group === 'passed' ? '自分で見送り' : '見送り'}</button>
          </div>
        </>}>
          <Pick disabled={!props.screen.online} busy={changes.busy()} answerLabel="質問"
            options={[...(props.dots.desk ? [{ value: 'write', label: '応募文の作成' }] : []), { value: 'pass', label: '見送り' }]}
            choose={value => value === 'write' ? ask(label() + 'の応募文を作り、送信する前に「確認」に出してください。', '応募文を作成中') : archive(false)}
            write={props.dots.desk ? text => ask(label() + 'について：' + text, 'AoiDotsに質問中') : undefined} />
        </Show>
        <Show when={props.asked}><p class={css.gone}>AoiDotsに送りました。</p></Show>
        <Show when={contract()}><Fulfillment screen={props.screen} row={current()} refresh={refresh} openCard={id => props.dots.openCard(id)} /></Show>
        <div class={css.fieldset}>
          <DraftRecords screen={props.screen} row={current()} refresh={refresh} />
          <Evaluations screen={props.screen} row={current()} refresh={refresh} />
        </div>
        <button type="button" class={[css.lnk, css.src]} onClick={() => props.dots.setLevel('sub')}>募集文 ›</button>
      </>}</Show>
    </MainScroll>
  </>;
}

function createDetail(id: () => string | undefined) {
  return createQuery<Detail>(() => { const value = id(); return value ? entity('opportunities', value) : undefined; });
}

function Source(props: TabProps & { query: ReturnType<typeof createDetail> }) {
  const row = () => props.query.data();
  const site = (url: string) => /(^|\.)crowdworks\.jp$/i.test(new URL(url).hostname) ? 'CrowdWorksで開く ↗' : '募集ページを開く ↗';
  return <>
    <PaneHead back={row()?.title || '案件'} onBack={() => props.dots.setLevel('main')} path={['案件', row()?.work ? names[placeOf(row()!.work!)] : ''].filter(Boolean)} title="募集文" />
    <PaneScroll><Show when={row()} fallback={<ReadState busy={props.query.busy()} error={props.query.error()} retry={() => void props.query.reload()} />}>{current => <>
      <Show when={current().source_text} fallback={<p class={css.dimt}>募集文は保存されていません。</p>}>{text => <Posting text={text()} />}</Show>
      <Show when={sourceUrl(current().source_url)}>{url => <a class={css.lnk} href={url()} target="_blank" rel="noopener noreferrer">{site(url())}</a>}</Show>
      <Show when={current().actions?.length}><Section title="応募の履歴"><div class={css.tb}><For each={current().actions}>{entry => <Show when={nonempty(entry.id)}>
        <button type="button" class={[css.li, css.c2]} style={{ 'grid-template-columns': 'minmax(0, 1fr) auto' }} onClick={() => props.dots.open('confirm', 'act~' + String(entry.id))}>
          <b>{stateName(nonempty(entry.status) ? entry.status : null)}</b><span>{date(nonempty(entry.updated_at) ? entry.updated_at : nonempty(entry.created_at) ? entry.created_at : null, true)}</span></button></Show>}</For></div></Section></Show>
    </>}</Show></PaneScroll>
  </>;
}

/** 案件。左は段階ごとの一覧、中央は受けるかどうかの判断と応募文、右は募集文。 */
export default function WorkTab(props: TabProps) {
  const [view, setView] = createSignal<View>('current');
  const [word, setWord] = createSignal('');
  const list = createList(view, word);
  const first = () => groups.map(([key]) => list.query.data()?.items.find(row => placeOf(row) === key)).find(Boolean)?.id ?? list.query.data()?.items[0]?.id;
  // 一覧を読み直しても、開いている案件は変えない。
  const [kept, setKept] = createSignal<string>();
  const current = createMemo(() => props.dots.target() || kept() || first());
  createEffect(current, id => { if (id && id !== 'new') setKept(id); });
  const query = createDetail(() => current() === 'new' ? undefined : current());
  createLiveRefresh(() => props.screen.online, () => { if (!list.query.busy()) void list.query.reload(); if (!query.busy()) void query.reload(); }, 60_000);
  const [asked, setAsked] = createSignal<Record<string, string>>({});
  const open = (id: string) => props.dots.open('work', id, 'main');
  return <Body level={props.dots.level()}
    list={<WorkList {...props} list={list} view={view()} setView={setView} word={word()} setWord={setWord} current={current()} open={open} />}
    main={<Show when={current()} keyed fallback={<><MainHead back="案件の一覧" onBack={() => props.dots.setLevel('list')} path={['案件']} title="案件" />
      <MainScroll><ReadState busy={list.query.busy()} error={list.query.error()} retry={() => void list.query.reload()} />
        <Show when={list.query.data()}><p class={css.dimt}>表示する案件はありません。</p></Show></MainScroll></>}>{id =>
      <Show when={id !== 'new'} fallback={<><MainHead back="案件の一覧" onBack={() => props.dots.setLevel('list')} path={['案件', '登録']} title="案件の登録" />
        <MainScroll><CreateWork screen={props.screen} refresh={() => void list.query.reload()} saved={open} /></MainScroll></>}>
        <Center screen={props.screen} dots={props.dots} query={query} asked={asked()[id]} ask={text => setAsked(rows => ({ ...rows, [id]: text }))} changed={() => void list.query.reload()} /></Show>}</Show>}
    pane={<Show when={current() && current() !== 'new'}><Source screen={props.screen} dots={props.dots} query={query} /></Show>} />;
}
