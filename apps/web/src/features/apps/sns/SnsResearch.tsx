import { RefreshOnReturn } from '../../../shell/RefreshOnReturn';
import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';

import { ApiError, type ScreenProps } from '../../../platform';
import { action, createGuard, createQuery, operationKey } from '../../operations/async';
import { command, confirmed, media, mediaItem, sourceUrl, stateName } from '../opportunities/business';
import { date, segment, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { PaneHead, PaneScroll } from '../../operations/Frame';
import { Facts, Labeled, Section, Select } from '../../operations/parts';
import { ActionState, ReadState } from '../../operations/shared';
import type { Channel, Routine, SnsProps } from './sns';

type Run = Schema['ResearchRunSummaryResponse'];
type Candidate = Schema['ResearchCandidateResponse'];
const routines = media + '/research-routines';
const candidatePath = media + '/research-candidates';
const runs = media + '/research-runs';
const lines = (value: string) => value.split('\n').map(row => row.trim()).filter(Boolean);

/** 調査の条件。直すと新しい版になり、前の版の記録はそのまま残る。 */
export function RoutineForm(props: { screen: ScreenProps; row?: Routine | undefined; channel?: Channel | undefined; done: (id?: string) => void; refresh: () => void }) {
  const [prior, setPrior] = createSignal<Routine>();
  const [name, setName] = createSignal('');
  const [objective, setObjective] = createSignal('');
  const [questions, setQuestions] = createSignal('');
  const [queries, setQueries] = createSignal('');
  const [dirty, setDirty] = createSignal(false);
  const changes = action();
  const send = command();
  let saved = false;
  createGuard(() => props.screen, () => !saved && dirty(), () => !saved && changes.busy());
  onSettled(() => {
    if (!props.row) return;
    const version = props.row.current_revision;
    setPrior(props.row);
    setName(version.name); setObjective(version.objective); setQuestions(version.questions.join('\n')); setQueries(version.search_queries.join('\n'));
  });
  function submit() {
    if (!props.screen.online || changes.busy() || !dirty()) return;
    const common = { name: name().trim(), objective: objective().trim(), questions: lines(questions()), search_queries: lines(queries()) };
    if (!common.name || !common.objective || !common.questions.length || common.questions.length > 20) {
      changes.setError('調査名、目的、1〜20件の問いを入力してください。');
      return;
    }
    const old = prior(), channel = props.channel;
    async function update() {
      if (!old) {
        const input: Schema['ResearchRoutineCreateRequest'] = {
          ...common, state: 'draft', enabled: false, persona_id: channel?.id ?? null,
          project_id: channel?.project_id ?? null, target_platforms: channel?.current_revision.platforms ?? [],
        };
        return confirmed(await send<Routine>(routines, 'POST', input)).id;
      }
      const version = old.current_revision;
      const body: Schema['ResearchRoutineRevisionCreateRequest'] = {
        ...common, expected_version: version.version, cadence: version.cadence, domains: version.domains, exclusions: version.exclusions,
        follow_accounts: version.follow_accounts, follow_tags: version.follow_tags, freshness_hours: version.freshness_hours,
        max_candidates: version.max_candidates, review_policy: version.review_policy, schedule: version.schedule,
        source_types: version.source_types, target_platforms: version.target_platforms, timezone: version.timezone,
      };
      const response = await send<Schema['ResearchRoutineRevisionResponse']>(mediaItem('research-routines', old.id) + '/revisions', 'POST', body);
      if (response.research_routine_id !== old.id || response.version !== version.version + 1) throw new ApiError(502, '保存した調査の版を確認できません。');
      return old.id;
    }
    function done(id: Awaited<ReturnType<typeof update>>) { saved = true; props.refresh(); props.done(id); }
    void changes.run(update, done);
  }
  return <form onInput={() => setDirty(true)} onSubmit={e => { e.preventDefault(); submit(); }}>
    <fieldset class={css.fieldset} disabled={changes.busy() || !props.screen.online}>
      <Labeled name="調査名"><input class={css.tin} name="name" required maxlength={255} value={name()} onInput={e => setName(e.currentTarget.value)} /></Labeled>
      <Labeled name="目的"><textarea class={css.tin} name="objective" required rows={3} maxlength={4000} value={objective()} onInput={e => setObjective(e.currentTarget.value)} /></Labeled>
      <Labeled name="調べる問い"><textarea class={css.tin} name="questions" required rows={5} value={questions()} onInput={e => setQuestions(e.currentTarget.value)} /></Labeled>
      <Labeled name="検索語"><textarea class={css.tin} name="queries" rows={3} value={queries()} onInput={e => setQueries(e.currentTarget.value)} /></Labeled>
      <ActionState state={changes} />
      <div class={css.opts}>
        <button type="submit" class={css.go} disabled={!dirty()}>調査を保存</button>
        <Show when={props.row}><button type="button" class={css.btn} onClick={() => { if (!dirty() || window.confirm('保存していない入力を破棄しますか？')) { saved = true; props.done(); } }}>キャンセル</button></Show>
      </div>
    </fieldset>
  </form>;
}

export function reviewInput(row: Candidate, status: 'triaged' | 'accepted' | 'rejected', reason: string) {
  const current = row.status;
  if ((current !== 'discovered' && current !== 'triaged' && current !== 'accepted') ||
    (status === 'triaged' && current !== 'discovered') || status === current) {
    throw new ApiError(409, 'すでに処理された候補です。');
  }
  return {
    expected_candidate_hash: row.candidate_hash, expected_decision_version: row.decision_version,
    expected_status: current, status, reason: reason.trim() || null,
  } satisfies Schema['ResearchCandidateTriageRequest'];
}

export function acceptance(row: Candidate) {
  const entry = row.decision;
  if (row.status !== 'accepted' || !entry || entry.candidate_id !== row.id ||
      entry.candidate_hash !== row.candidate_hash || entry.event_type !== 'accept' ||
      entry.sequence !== row.decision_version || !entry.decision_hash || !entry.id) return undefined;
  return {
    accepted_decision_id: entry.id, expected_decision_version: row.decision_version, expected_decision_hash: entry.decision_hash,
  } satisfies Schema['ResearchCandidatePromoteRequest'];
}

const candidateState: Record<string, string> = { discovered: '未確認', triaged: '確認済み', accepted: '採用', rejected: '見送り', promoted: '企画に追加済み', expired: '期限切れ' };
const stateText = (value: string) => Object.hasOwn(candidateState, value) ? candidateState[value]! : stateName(value);

function CandidateReview(props: { screen: ScreenProps; item: Candidate; refresh: () => void; openItem: (id: string) => void }) {
  const [reason, setReason] = createSignal('');
  const [expanded, setExpanded] = createSignal(false);
  const [made, setMade] = createSignal('');
  const changes = action();
  const send = command();
  createGuard(() => props.screen, () => !!reason().trim(), changes.busy);
  const history = createQuery<Schema['ResearchCandidateDecisionPageResponse']>(() => expanded() ? mediaItem('research-candidates', props.item.id) + '/decisions' : undefined);
  const eligible = createMemo(() => acceptance(props.item));
  const disabled = () => changes.busy() || !props.screen.online;
  function triage(status: 'triaged' | 'accepted' | 'rejected') {
    if (disabled()) return;
    const row = props.item, memo = reason();
    async function request() { return send<Candidate>(mediaItem('research-candidates', row.id) + '/triage', 'POST', reviewInput(row, status, memo)); }
    function done(value: Awaited<ReturnType<typeof request>>) {
      confirmed(value, row.id);
      if (value.status !== status) throw new ApiError(409, '判断の記録を確認できません。');
      setReason(''); setExpanded(false); props.refresh();
    }
    void changes.run(request, done);
  }
  function promote() {
    const body = eligible();
    if (disabled() || !body) return;
    function request() { return send<Schema['ContentItemDetailResponse']>(mediaItem('research-candidates', props.item.id) + '/promote', 'POST', body); }
    function done(value: Awaited<ReturnType<typeof request>>) {
      setMade(confirmed(value).id);
      changes.setNotice('企画に追加しました。');
      setExpanded(false);
      props.refresh();
    }
    void changes.run(request, done);
  }
  return <details class={css.item}>
    <summary>{props.item.title} · {stateText(props.item.status)}</summary>
    <div class={css.fieldset} style={{ 'margin-top': '8px' }}>
      <p class={css.pre}>{props.item.summary}</p>
      <p>発見 {date(props.item.discovered_at)} · 期限 {date(props.item.expires_at)}</p>
      <Show when={sourceUrl(props.item.source_url)}>{url => <a class={css.lnk} href={url()} target="_blank" rel="noopener noreferrer">出典を開く ↗</a>}</Show>
      <Show when={props.item.ranking_rationale}><p>{props.item.ranking_rationale}</p></Show>
      <Show when={props.item.reason}><p>前回の理由　{props.item.reason}</p></Show>
      <Show when={['discovered', 'triaged', 'accepted'].includes(props.item.status)}>
        <Labeled name="判断の理由"><textarea class={css.tin} name="triage_note" rows={2} maxlength={4000} value={reason()} onInput={e => setReason(e.currentTarget.value)} /></Labeled>
        <div class={css.opts}>
          <Show when={props.item.status !== 'accepted'}><button type="button" class={css.go} disabled={disabled()} onClick={() => triage('accepted')}>採用</button></Show>
          <Show when={eligible() && !made()}><button type="button" class={css.go} disabled={disabled()} onClick={promote}>企画に追加</button></Show>
          <Show when={props.item.status === 'discovered'}><button type="button" class={css.btn} disabled={disabled()} onClick={() => triage('triaged')}>確認済みにする</button></Show>
          <button type="button" class={css.btn} disabled={disabled()} onClick={() => triage('rejected')}>見送り</button>
        </div>
      </Show>
      <ActionState state={changes} />
      <Show when={made()}>{id => <button type="button" class={css.lnk} onClick={() => props.openItem(id())}>追加した企画を開く ›</button>}</Show>
      <button type="button" class={css.lnk} aria-expanded={expanded() ? 'true' : 'false'} onClick={() => setExpanded(value => !value)}>{expanded() ? '判断の履歴を閉じる' : '判断の履歴'}</button>
      <ReadState busy={history.busy()} error={history.error()} retry={() => void history.reload()} />
      <For each={history.data()?.items}>{event => <p>{date(event.decided_at)} · {stateText(event.to_status)}{event.reason ? ' · ' + event.reason : ''}</p>}</For>
    </div>
  </details>;
}

type Finding = Schema['ResearchFindingKind'] | 'candidate';
const findingNames: Record<Finding, string> = { fact: '事実', signal: '兆候', hypothesis: '仮説', candidate: '企画の候補' };

function Findings(props: { screen: ScreenProps; run: Run; refresh: () => void }) {
  const url = createMemo(() => mediaItem('research-runs', props.run.id) + '/findings');
  const list = createQuery<Schema['ResearchFindingResponse'][]>(url);
  const [kind, setKind] = createSignal<Finding>('fact');
  const [statement, setStatement] = createSignal('');
  const [title, setTitle] = createSignal('');
  const [link, setLink] = createSignal('');
  const [note, setNote] = createSignal('');
  const createKey = operationKey();
  const changes = action();
  const send = command();
  createGuard(() => props.screen, () => !!(statement() || link() || title() || note()), changes.busy);
  function save() {
    if (changes.busy() || !props.screen.online || !statement().trim()) return;
    const address = sourceUrl(link());
    if (!address) { changes.setError('根拠のURLを確認してください。'); return; }
    const evidence: Schema['UrlFindingEvidenceRequest'][] = [{ type: 'url', url: address, note: note().trim() || null }];
    const type = kind(), content = statement().trim(), name = title().trim(), id = props.run.id, target = url();
    async function submit() {
      if (type === 'candidate') {
        const data = { research_run_id: id, title: name, summary: content, source_url: address ?? null, evidence };
        const body: Schema['ResearchCandidateCreateRequest'] = { ...data, candidate_key: createKey.claim(data) };
        return confirmed(await send<Candidate>(candidatePath, 'POST', body));
      }
      return confirmed(await send<Schema['ResearchFindingResponse']>(target, 'POST', { kind: type, statement: content, evidence } satisfies Schema['ResearchFindingCreateRequest']));
    }
    function done() {
      createKey.clear(); setStatement(''); setTitle(''); setLink(''); setNote('');
      changes.setNotice('保存しました。');
      void list.reload();
      props.refresh();
    }
    void changes.run(submit, done);
  }
  return <Section title="確認した情報">
    <ReadState busy={list.busy()} error={list.error()} retry={() => void list.reload()} present={!!list.data()} />
    <For each={list.data()} fallback={<Show when={list.data()}><p class={css.dimt}>まだありません。</p></Show>}>{item => <div class={css.item}>
      <b>{item.statement}</b><p>{findingNames[item.kind]} · {date(item.created_at)}</p>
      <For each={item.evidence}>{proof => <Show when={proof.provenance.type === 'url' && sourceUrl((proof.provenance as { url?: string }).url)}>{href =>
        <a class={css.lnk} href={href()} target="_blank" rel="noopener noreferrer">{href()}</a>}</Show>}</For>
    </div>}</For>
    <details style={{ 'margin-top': '8px' }}><summary>情報を追加</summary>
      <form style={{ 'margin-top': '8px' }} onSubmit={e => { e.preventDefault(); save(); }}>
        <fieldset class={css.fieldset} disabled={!props.screen.online || changes.busy()}>
          <Labeled name="種類"><select name="finding_kind" value={kind()} onChange={e => setKind(e.currentTarget.value as Finding)}>
            <For each={Object.entries(findingNames)}>{([key, name]) => <option value={key}>{name}</option>}</For></select></Labeled>
          <Show when={kind() === 'candidate'}><Labeled name="候補名"><input class={css.tin} required name="candidate" maxlength={500} value={title()} onInput={e => setTitle(e.currentTarget.value)} /></Labeled></Show>
          <Labeled name="内容"><textarea class={css.tin} required name="statement" maxlength={8000} rows={3} value={statement()} onInput={e => setStatement(e.currentTarget.value)} /></Labeled>
          <Labeled name="根拠のURL"><input class={css.tin} name="source" maxlength={4000} type="url" required value={link()} onInput={e => setLink(e.currentTarget.value)} /></Labeled>
          <Labeled name="根拠の補足"><input class={css.tin} name="evidence" value={note()} onInput={e => setNote(e.currentTarget.value)} /></Labeled>
          <div class={css.opts}><button type="submit" class={css.btn}>追加</button></div>
        </fieldset>
      </form>
      <ActionState state={changes} />
    </details>
  </Section>;
}

/** 右の欄で開く調査。条件、記録、確認した情報、企画の候補。 */
export function ResearchPane(props: SnsProps & { id: string }) {
  const data = createQuery<Schema['ResearchRoutineDetailResponse']>(() => mediaItem('research-routines', props.id));
  const list = createQuery<Run[]>(() => runs + '?research_routine_id=' + segment(props.id));
  const candidates = createQuery<Candidate[]>(() => candidatePath + '?research_routine_id=' + segment(props.id));
  const [selectedRun, setRun] = createSignal('');
  const [editing, setEditing] = createSignal(false);
  const [focus, setFocus] = createSignal('');
  const selected = createMemo(() => list.data()?.find(row => row.id === selectedRun()) ?? list.data()?.[0]);
  const changes = action();
  const send = command();
  createGuard(() => props.screen, () => !!focus().trim(), changes.busy);
  const channel = () => props.sns.channels().find(row => row.id === data.data()?.persona_id);
  const name = () => channel()?.current_revision.display_name;
  function start() {
    const latest = data.data();
    if (!latest || !props.screen.online || changes.busy()) return;
    const body: Schema['ResearchRunCreateRequest'] = {
      research_routine_id: latest.id, routine_version: latest.current_revision.version, focus_note: focus().trim() || null, status: 'recorded',
    };
    function request() { return send<Run>(runs, 'POST', body); }
    function done(row: Awaited<ReturnType<typeof request>>) {
      if (row.research_routine_id !== body.research_routine_id || row.research_routine_revision_id !== latest?.current_revision.id) throw new ApiError(409, '調査の条件が新しくなっています。');
      setRun(row.id); setFocus(''); void list.reload();
      changes.setNotice('調査の記録を追加しました。');
    }
    void changes.run(request, done);
  }
  return <>
    <PaneHead back={name() ?? 'SNS'} onBack={() => props.dots.setLevel('main')} path={['SNS', name() ?? '', '調査'].filter(Boolean)} title={data.data()?.current_revision.name ?? '調査'} />
    <PaneScroll>
      <ReadState busy={data.busy()} error={data.error()} retry={() => void data.reload()} present={!!data.data()} />
      <Show when={data.data()}>{current => <Show when={!editing()} fallback={
        <RoutineForm screen={props.screen} row={current()} refresh={() => void props.sns.routines.reload()} done={id => { setEditing(false); if (id) void data.reload(); }} />}>
        <Facts rows={[['目的', current().current_revision.objective],
          ['調べる問い', <ol><For each={current().current_revision.questions}>{row => <li>{row}</li>}</For></ol>],
          ['検索語', current().current_revision.search_queries.join('、')], ['版', '第' + current().current_revision.version + '版']]} />
        <div class={css.opts}><button type="button" class={css.btn} disabled={!props.screen.online} onClick={() => setEditing(true)}>条件を編集</button>
          <RefreshOnReturn blocked={data.busy() || list.busy() || candidates.busy()} run={() => { void data.reload(); void list.reload(); void candidates.reload(); }}/></div>
        <Section title="調査の記録">
          <ReadState busy={list.busy()} error={list.error()} retry={() => void list.reload()} present={!!list.data()} />
          <Show when={list.data()?.length} fallback={<Show when={list.data()}><p class={css.dimt}>記録はまだありません。</p></Show>}>
            <Select label="調査の記録" value={selected()?.id ?? ''} change={setRun}
              options={(list.data() ?? []).map(row => [row.id, date(row.created_at) + ' · ' + (row.focus_note || stateName(row.status))] as const)} /></Show>
          <details style={{ 'margin-top': '8px' }}><summary>記録を追加</summary>
            <form style={{ 'margin-top': '8px' }} class={css.fieldset} onSubmit={e => { e.preventDefault(); start(); }}>
              <Labeled name="今回の観点"><textarea class={css.tin} name="focus" rows={2} maxlength={4000} value={focus()} onInput={e => setFocus(e.currentTarget.value)} /></Labeled>
              <div class={css.opts}><button class={css.btn} type="submit" disabled={changes.busy() || !props.screen.online}>追加</button></div>
            </form>
          </details>
          <ActionState state={changes} />
        </Section>
        <Show when={selected()?.id} keyed>{id => <Findings run={selected()!} screen={props.screen} refresh={() => { if (selected()?.id === id) void candidates.reload(); }} />}</Show>
        <Section title="企画の候補">
          <ReadState busy={candidates.busy()} error={candidates.error()} retry={() => void candidates.reload()} present={!!candidates.data()} />
          <Show when={candidates.data()}>{rows => <For each={rows()} keyed={row => row.id} fallback={<p class={css.dimt}>候補はありません。</p>}>{row =>
            <CandidateReview item={row()} screen={props.screen} refresh={() => void candidates.reload()} openItem={id => props.sns.open('item~' + id, 'sub')} />}</For>}</Show>
        </Section>
      </Show>}</Show>
    </PaneScroll>
  </>;
}
