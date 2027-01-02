import { createSignal, For, onSettled, Show } from 'solid-js';
import { message, sessionSignal } from '../../../platform';
import { formatTime } from '../../docs/model';
import { correctRecord, createTask, filters, isRecord, listRecords, metaEntries, pending,
  personCandidates, requestAoidots, retryRecord, routeLabel, routes, safeLink, searchIntake, statusLabel, tagsOf, targetRoutes,
  type Correction, type Counts, type Filter, type IntakeRecord, type Link, type SearchItem, type TargetRoute } from './api';
import s from './PersonalIntakeSection.module.css';

export { probeIntake, sendIntake } from './api';
export const labels = {
  tab: '振り分け台帳',
};

const PENDING_MS = 4000;
const searchKinds: Record<string, string> = {
  person: '人物', receipt: '家計台帳', finance: '家計台帳', finance_entry: '家計台帳', intake: '受付台帳',
  contract: '契約・サブスク', subscription: '契約・サブスク', purchase: '購入品・家電', appliance: '購入品・家電',
  personal_document: '個人書類', docs: 'Docs', knowledge: 'Docs', file: 'Files',
};

interface Shared {
  online: boolean;
  /** Close the surrounding dialog before an in-app navigation. Returns false when the user keeps it open. */
  leave: () => boolean;
}

function Anchor(props: { link: Link; leave: () => boolean; children: string }) {
  return <Show when={props.link.inApp} fallback={
    <a href={props.link.href} target="_blank" rel="noreferrer">{props.children}</a>}>
    <a href={props.link.href} onClick={(event) => {
      event.preventDefault();
      // Read before closing: the anchor is removed together with the dialog.
      const href = props.link.href;
      if (props.leave()) location.hash = href.slice(1);
    }}>{props.children}</a>
  </Show>;
}

function Links(props: { original?: string | null | undefined; destination?: string | null | undefined;
  label?: string | null | undefined; leave: () => boolean }) {
  return <div class={s.row}>
    <Show when={safeLink(props.original)}>{link => <Anchor link={link()} leave={props.leave}>原本を開く</Anchor>}</Show>
    <Show when={safeLink(props.destination)}>{link =>
      <Anchor link={link()} leave={props.leave}>{props.label ? `振り分け先：${props.label}` : '振り分け先を開く'}</Anchor>
    }</Show>
  </div>;
}

function Meta(props: { meta: Record<string, unknown> | null | undefined }) {
  const generation = () => props.meta?.has_generation_metadata;
  return <>
    <Show when={tagsOf(props.meta).length || typeof generation() === 'boolean'}>
      <ul class={s.tags} aria-label="タグ">
        <For each={tagsOf(props.meta)}>{tag => <li>{tag}</li>}</For>
        <Show when={typeof generation() === 'boolean'}>
          <li class={s.generation}>{generation() ? '生成情報あり' : '生成情報なし'}</li>
        </Show>
      </ul>
    </Show>
    <Show when={metaEntries(props.meta).length}>
      <dl class={s.meta}>
        <For each={metaEntries(props.meta)}>{([key, value]) => <><dt>{key}</dt><dd>{value}</dd></>}</For>
      </dl>
    </Show>
  </>;
}

const text = (value: unknown) => typeof value === 'string' ? value : '';
const routeOf = (value: unknown) => text(value) ||
  (value && typeof value === 'object' ? text((value as { route_kind?: unknown }).route_kind) : '');

function history(entry: Record<string, unknown>) {
  const from = routeOf(entry.from_route ?? entry.previous_route ?? entry.from);
  const to = routeOf(entry.to_route ?? entry.target_route ?? entry.to);
  const when = text(entry.corrected_at ?? entry.at ?? entry.created_at);
  return [when && formatTime(when), from && to ? `${routeLabel(from)} → ${routeLabel(to)}` : to && routeLabel(to),
    text(entry.note), entry.learned === true || entry.learn_hint === true ? '次回の判定に反映' : '']
    .filter(Boolean).join('　') || '訂正を記録しました';
}

/** What an import job sent where, for the job history of the surrounding dialog. */
export function IntakeResults(props: { records: unknown[]; leave: () => boolean }) {
  return <ul class={s.list}>
    <For each={props.records.filter(isRecord)}>{record => <li class={s.result} data-status={record.status}>
      <div class={s.row}>
        <span class={[s.badge, s.status]}>{statusLabel(record.status)}</span>
        <span class={s.badge}>{routeLabel(record.route_kind)}</span>
      </div>
      <Meta meta={record.destination_meta} />
      <Links original={record.original_url} destination={record.destination_url}
        label={record.destination_label} leave={props.leave} />
    </li>}</For>
  </ul>;
}

function Entry(props: Shared & {
  record: IntakeRecord;
  replace: (record: IntakeRecord) => void;
  signal: AbortSignal;
}) {
  const [chosen, setChosen] = createSignal<TargetRoute | ''>('');
  const [person, setPerson] = createSignal('');
  const [note, setNote] = createSignal('');
  const [instruction, setInstruction] = createSignal('');
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');
  let lock = false;

  const record = () => props.record;
  const current = () => targetRoutes.find(route => route === record().route_kind) ?? '';
  const target = () => chosen() || current();
  const title = () => record().original_filename || record().source_text?.trim().slice(0, 120) || '（本文なし）';
  const confidence = () => {
    const value = record().confidence;
    return typeof value === 'number' ? Math.round(value <= 1 ? value * 100 : value) : null;
  };

  async function run(work: () => Promise<string>) {
    if (lock || !props.online) return;
    lock = true;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const done = await work();
      if (!props.signal.aborted) setNotice(done);
    } catch (reason) {
      if (!props.signal.aborted) setError(message(reason));
    } finally {
      lock = false;
      if (!props.signal.aborted) setBusy(false);
    }
  }

  function correct() {
    const route = target();
    if (!route) return;
    const request: Correction = { target_route: route, learn_hint: true };
    if (route === 'person' && person() === 'create') request.person_action = 'create';
    else if (route === 'person' && person()) {
      request.person_action = 'merge';
      request.person_id = person();
    }
    if (note().trim()) request.note = note().trim();
    const id = record().id;
    const { replace, signal } = props;
    void run(async () => {
      replace(await correctRecord(id, request, signal));
      setNote('');
      return '訂正を記録しました。次回の判定に反映します。';
    });
  }

  function retry(withInstruction: boolean) {
    const id = record().id;
    const { replace, signal } = props;
    const text = withInstruction ? instruction().trim() : '';
    void run(async () => {
      const updated = await retryRecord(id, text, signal);
      replace(updated);
      setInstruction('');
      return updated.status === 'needs_review' || updated.status === 'failed'
        ? '再試行しましたが、まだ要確認です。理由を確認してください。'
        : '再試行しました。保存先を確認してください。';
    });
  }

  function askAoidots() {
    if (!window.confirm('AoiDotsに依頼しますか？受付IDと失敗した工程、候補の保存先、原本への参照を渡します。')) return;
    const id = record().id;
    const { replace, signal } = props;
    const text = instruction().trim();
    void run(async () => {
      const { record: updated } = await requestAoidots(id, text, signal);
      replace(updated);
      setInstruction('');
      return 'AoiDotsに依頼しました。保存完了にはなりません。チャットで対応します。';
    });
  }

  function makeTask(index: number) {
    const id = record().id;
    const { replace, signal } = props;
    void run(async () => {
      replace(await createTask(id, index, signal));
      return 'タスクを作成しました。';
    });
  }

  return <li class={s.entry} data-status={record().status}>
    <div class={s.row}>
      <span class={[s.badge, s.status]}>{statusLabel(record().status)}</span>
      <span class={s.badge}>{routeLabel(record().route_kind)}</span>
      <Show when={confidence() !== null}><span class={s.support}>信頼度 {confidence()}%</span></Show>
      <Show when={record().created_at}>{created => <time class={s.support}>{formatTime(created())}</time>}</Show>
    </div>
    <strong>{title()}</strong>
    <Show when={(record().status === 'needs_review' || record().status === 'failed') && record().review_explanation}
      fallback={<>
        <Show when={record().review_reason}>{reason => <p class={s.review}>確認してほしい理由：{reason()}</p>}</Show>
        <Show when={record().reason}>{reason => <p class={s.support}>{reason()}</p>}</Show>
      </>}>
      {guide => <>
        <Show when={guide().stage}><p class={s.review}>失敗した工程：{guide().stage}</p></Show>
        <Show when={guide().cause}><p class={s.review}>{guide().cause}</p></Show>
        <Show when={guide().state}><p class={s.support}>{guide().state}</p></Show>
        <Show when={guide().next}><p class={s.support}>{guide().next}</p></Show>
        <Show when={guide().code}><p class={s.support}>コード：{guide().code}</p></Show>
      </>}
    </Show>
    <Show when={record().aoidots_chat_id}><p class={s.support}>AoiDotsに依頼済みです（保存完了とは別です）。</p></Show>
    <Show when={record().model_used}>{model => <p class={s.support}>使用モデル：{model()}</p>}</Show>
    <Meta meta={record().destination_meta} />
    <Links original={record().original_url} destination={record().destination_url}
      label={record().destination_label} leave={props.leave} />

    <Show when={record().status === 'needs_review' || record().status === 'failed'}>
      <div class={s.row}>
        <label>追加指示（任意）
          <input value={instruction()} disabled={busy()} maxlength={1000}
            onInput={(event) => setInstruction(event.currentTarget.value)} />
        </label>
        <button type="button" disabled={busy() || !props.online} onClick={() => retry(false)}>再試行</button>
        <button type="button" disabled={busy() || !props.online || !instruction().trim()}
          onClick={() => retry(true)}>指示して再試行</button>
        <Show when={!record().aoidots_chat_id} fallback={<span class={s.support}>AoiDots依頼済み</span>}>
          <button type="button" class="outline" disabled={busy() || !props.online} onClick={askAoidots}>AoiDots</button>
        </Show>
      </div>
      <p class={s.support}>再試行は保存済みの原本をそのまま使います。追加指示はこの一回だけに付けます。</p>
    </Show>

    <Show when={record().task_candidates?.length}>
      <ul class={s.tasks} aria-label="タスク候補">
        <For each={record().task_candidates ?? []}>{(candidate, index) => <li>
          <span>
            {candidate.title}
            <Show when={candidate.due_hint || candidate.due_date}>{due => <small>期限の目安：{due()}</small>}</Show>
            <Show when={candidate.reason}><small>{candidate.reason}</small></Show>
          </span>
          <Show when={candidate.created_task_id || candidate.task_id} fallback={
            <button type="button" class="outline" disabled={busy() || !props.online}
              aria-label={`「${candidate.title}」をタスク候補から作成`}
              onClick={() => makeTask(index())}>タスク候補から作成</button>}>{task =>
            <Anchor link={{ href: '#/tasks/' + encodeURIComponent(task()), inApp: true }} leave={props.leave}>
              作成済みのタスクを開く
            </Anchor>
          }</Show>
        </li>}</For>
      </ul>
    </Show>

    <Show when={record().correction_history?.length}>
      <ul class={s.history} aria-label="訂正履歴">
        <For each={record().correction_history ?? []}>{entry => <li>{history(entry)}</li>}</For>
      </ul>
    </Show>

    <Show when={!pending(record())}>
      <details open={record().status === 'needs_review' || record().status === 'failed'}>
        <summary>振り分けを訂正</summary>
        <form class={s.correction} onSubmit={(event) => { event.preventDefault(); correct(); }}>
          <label>正しい振り分け先
            <select value={target()} disabled={busy()}
              onChange={(event) => setChosen(event.currentTarget.value as TargetRoute | '')}>
              <option value="" disabled>選んでください</option>
              <For each={targetRoutes}>{route => <option value={route}>{routes[route]}</option>}</For>
            </select>
          </label>
          <Show when={target() === 'person' && personCandidates(record().destination_meta).length}>
            <label>人物の扱い
              <select value={person()} disabled={busy()} onChange={(event) => setPerson(event.currentTarget.value)}>
                <option value="">自動で判断</option>
                <option value="create">新しい人物として登録</option>
                <For each={personCandidates(record().destination_meta)}>{candidate =>
                  <option value={candidate.id}>{candidate.label} に追記</option>
                }</For>
              </select>
            </label>
          </Show>
          <label>メモ（次回の判定の手がかり）
            <input value={note()} disabled={busy()} maxlength={500}
              onInput={(event) => setNote(event.currentTarget.value)} />
          </label>
          <button type="submit" class="outline" disabled={busy() || !props.online || !target()}>訂正して再振り分け</button>
        </form>
      </details>
    </Show>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={notice() || busy()}><p role="status">{busy() ? '処理中…' : notice()}</p></Show>
  </li>;
}

export function IntakeLedger(props: Shared & { onCounts?: (counts: Counts) => void }) {
  const [filter, setFilter] = createSignal<Filter>('all');
  const [records, setRecords] = createSignal<IntakeRecord[]>([]);
  const [counts, setCounts] = createSignal<Counts>({});
  const [loading, setLoading] = createSignal(true);
  const [error, setError] = createSignal('');
  const [query, setQuery] = createSignal('');
  const [results, setResults] = createSignal<SearchItem[] | null>(null);
  const [searching, setSearching] = createSignal(false);
  const [searchError, setSearchError] = createSignal('');
  const lifetime = new AbortController();
  const signal = AbortSignal.any([lifetime.signal, sessionSignal()]);
  let shown: Filter = 'all';
  let sequence = 0;
  let searchSequence = 0;
  let timer: number | undefined;

  function report(next: Counts) {
    setCounts(next);
    props.onCounts?.(next);
  }

  // A quiet reload keeps the list on screen: polling and refreshes after an action must not blank it.
  async function load(next: Filter, quiet = false) {
    const request = ++sequence;
    shown = next;
    window.clearTimeout(timer);
    if (!quiet) {
      setLoading(true);
      setError('');
    }
    try {
      const data = await listRecords(next, signal);
      if (request !== sequence || signal.aborted) return;
      setRecords(data.records);
      report(data.counts);
      setError('');
      if (data.records.some(pending)) timer = window.setTimeout(() => void load(shown, true), PENDING_MS);
    } catch (reason) {
      if (request === sequence && !signal.aborted) setError(message(reason));
    } finally {
      if (request === sequence && !signal.aborted) setLoading(false);
    }
  }

  onSettled(() => {
    void load('all');
    return () => {
      window.clearTimeout(timer);
      lifetime.abort();
    };
  });

  function show(next: Filter) {
    setFilter(next);
    setRecords([]);
    void load(next);
  }

  // The corrected entry stays where it is, even when the filter no longer matches, so its result stays readable.
  async function replace(next: IntakeRecord) {
    setRecords(rows => rows.map(row => row.id === next.id ? next : row));
    try {
      const data = await listRecords('all', signal, 1);
      if (!signal.aborted) report(data.counts);
    } catch { /* The count badge is refreshed again by the next list load. */ }
  }

  async function search() {
    const q = query().trim();
    if (!q || !props.online) return;
    const request = ++searchSequence;
    setSearching(true);
    setSearchError('');
    try {
      const items = await searchIntake(q, signal);
      if (request === searchSequence && !signal.aborted) setResults(items);
    } catch (reason) {
      if (request === searchSequence && !signal.aborted) {
        setResults(null);
        setSearchError(message(reason));
      }
    } finally {
      if (request === searchSequence && !signal.aborted) setSearching(false);
    }
  }

  return <section class={s.ledger} aria-label="振り分け台帳">
    <form class={s.search} role="search" onSubmit={(event) => { event.preventDefault(); void search(); }}>
      <input type="search" aria-label="人物・レシート・Docs・画像を横断検索" placeholder="人物・レシート・Docs・画像を横断検索"
        value={query()} onInput={(event) => setQuery(event.currentTarget.value)} />
      <button type="submit" class="outline" disabled={searching() || !props.online || !query().trim()}>検索</button>
    </form>
    <Show when={searchError()}><p role="alert">{searchError()}</p></Show>
    <Show when={results()}>{items =>
      <div class={s.results}>
        <div class={s.row}>
          <span class={s.support}>検索結果 {items().length}件</span>
          <button type="button" onClick={() => { searchSequence += 1; setSearching(false); setResults(null); }}>
            検索結果を閉じる
          </button>
        </div>
        <ul class={s.list} aria-label="検索結果">
          <For each={items()} fallback={<li class={s.support}>一致するものはありません。</li>}>{item =>
            <li class={s.entry}>
              <div class={s.row}>
                <span class={s.badge}>{searchKinds[item.kind] ?? routeLabel(item.kind)}</span>
                <strong>{item.title}</strong>
              </div>
              <Show when={item.snippet}><p class={s.snippet}>{item.snippet}</p></Show>
              <Meta meta={item.metadata} />
              <Links original={item.original_link ?? item.original_url}
                destination={item.destination_url ?? item.url} leave={props.leave} />
            </li>
          }</For>
        </ul>
      </div>
    }</Show>

    <div class={s.filters} role="group" aria-label="台帳の絞り込み">
      <For each={filters}>{([key, name]) =>
        <button type="button" aria-pressed={filter() === key ? 'true' : 'false'} onClick={() => show(key)}>
          {name}
          <Show when={key === 'review' && counts().needs_review}>
            {total => <span class={s.count} aria-label={`${total()}件`}>{total()}</span>}
          </Show>
        </button>
      }</For>
      <button type="button" class="outline" disabled={loading() || !props.online}
        onClick={() => void load(shown)}>一覧を更新</button>
    </div>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={loading()} fallback={
      <ol class={s.list}>
        <For each={records()} keyed={row => row.id} fallback={<li class={s.support}>
          {filter() === 'review' ? '確認待ちはありません。' : '該当する受付はありません。'}
        </li>}>{row =>
          <Entry record={row()} online={props.online} leave={props.leave} signal={signal} replace={replace} />
        }</For>
      </ol>
    }><p role="status">読み込み中…</p></Show>
  </section>;
}
