import { RefreshOnReturn } from '../../../shell/RefreshOnReturn';
import { createMemo, createSignal, For, lazy, Loading, Match, Show, Switch } from 'solid-js';

import { ApiError, type ScreenProps } from '../../../platform';
import { MessageBody } from '../../chat/MessageBody';
import { action, createGuard, createQuery, createTabGuard } from '../../operations/async';
import { Assets, type Binding } from './Assets';
import { command, confirmed, media, mediaItem, sourceUrl } from '../opportunities/business';
import { blockerText, date, segment, type Schema } from '../../operations/domain';
import { bodyText } from './DraftPayload';
import css from '../../operations/dots.module.css';
import { PaneHead, PaneScroll } from '../../operations/Frame';
import {
  accountInScope, accountList, belongs, checkVariant, digest, mediaLabels, readyForReview, scopedContent,
  type Account, type Content, type Person, type Scope, type Variant,
} from './media';
import { Facts, Labeled, Section, toneClass } from '../../operations/parts';
import { PreviewText } from './PreviewText';
import { ActionState, ReadState } from '../../operations/shared';
import { itemState, when, type SnsProps, type Stock } from './sns';
import form from './sns.module.css';

type Detail = Schema['ContentVariantDetailResponse'];
type Ready = Schema['ContentVariantReadinessResponse'];
type Reading = Binding & { item: Detail; version: Variant; account: Account | undefined; edit: () => void };
const Generate = lazy(() => import('./Generate'));
const Publication = lazy(() => import('./Publication'));
const Editor = lazy(() => import('./VariantEditor'));
const Assessment = lazy(() => import('../opportunities/Assessment').then(module => ({ default: module.Assessment })));
const results: Record<string, string> = { passed: '合格', failed: '不合格', cleared: '確認済み', blocked: '利用不可', review_required: '要確認' };
const result = (value?: string | null) => value && Object.hasOwn(results, value) ? results[value]! : '未確認';

function Version(props: { version: Variant }) {
  return <>
    <div class={form.meta}>第{props.version.version}版 · {date(props.version.created_at)}</div>
    <PreviewText value={props.version.payload} />
    <Show when={props.version.generation_output_refs?.length}>{count => <p class={form.meta}>添付素材 {count()}件</p>}</Show>
    <details><summary>設定と出典</summary><div class={form.stack}>
      <For each={props.version.generation_output_refs}>{entry => <p class={form.meta}>素材 {entry.ordinal}　{entry.generation_output_id} · {entry.sha256}</p>}</For>
      <p class={form.meta}>照合用の値　{props.version.content_hash}</p>
      <pre class={form.code}>{JSON.stringify({ payload: props.version.payload, source_evidence: props.version.source_evidence }, null, 2)}</pre>
    </div></details>
  </>;
}

type View = 'qa' | 'rights' | 'history' | 'publication';
const views: [View, string][] = [['qa', '品質の確認'], ['rights', '権利の確認'], ['publication', '投稿'], ['history', '変更履歴']];

/** 1つの媒体の原稿。確認の記録と投稿は、いま表示している版だけに結び付く。 */
function Draft(props: Reading) {
  const guard = createTabGuard(() => props.screen);
  const [view, setView] = createSignal<View>();
  const url = () => mediaItem('content-variants', props.item.id);
  const ready = createQuery<Ready>(() => url() + '/readiness');
  const history = createQuery<Variant[]>(() => view() === 'history' ? url() + '/revisions?limit=100' : undefined);
  const revision = createMemo(() => {
    const data = ready.data();
    return data && data.content_variant_id === props.item.id && data.revision_id === props.version.id &&
      data.revision_hash === props.version.content_hash && !ready.error() ? data : undefined;
  });
  const valid = createMemo(() => checkVariant(props.version, props.content, props.account, props.scope));
  const canReview = createMemo(() => { const record = revision(); return valid() && !!record && readyForReview(props.version, record); });
  const allowed = createMemo(() => !['published', 'archived'].includes(props.content.status));
  const account = createMemo(() => valid() && allowed() && props.account?.status === 'active' ? props.account : undefined);
  const flags = createMemo(() => [...new Set([...(revision()?.blockers ?? []), ...(revision()?.blocking_reasons ?? [])])]);
  function select(key: View) { if (guard.allowed()) setView(old => old === key ? undefined : key); }
  return <section class={form.lineItem}>
    <div class={form.line}>
      <h3>{mediaLabels[props.version.platform]}　{props.account?.account_ref}</h3>
      <div class={form.row}>
        <Show when={allowed()}><button type="button" class="outline" onClick={() => props.edit()}>原稿を修正</button></Show>
        <RefreshOnReturn blocked={ready.busy()} run={() => void ready.reload()}/>
      </div>
    </div>
    <Version version={props.version} />
    <ReadState busy={ready.busy()} error={ready.error()} retry={() => void ready.reload()} />
    <Show when={ready.data() && !revision()}><p class={form.problem}>原稿が新しくなっています。</p></Show>
    <Show when={!valid()}><p class={form.problem}>企画かチャンネル設定が新しくなっています。</p></Show>
    <Show when={revision()}>{data => <>
      <div class={form.meta}><span>品質 {result(data().qa_result)}</span><span>権利 {result(data().rights_result)}</span><Show when={canReview()}><strong>確認済み</strong></Show></div>
      <For each={flags()}>{flag => <p class={form.problem}>{blockerText(flag)}</p>}</For>
    </>}</Show>
    <div class={form.tabs} role="group" aria-label="原稿の操作">
      <For each={views.filter(([key]) => key === 'history' || account())}>{([key, title]) =>
        <button type="button" aria-pressed={view() === key ? 'true' : 'false'} onClick={() => select(key)}>{title}</button>}</For>
    </div>
    <Show when={account()}>{current => <>
      <Show when={view() === 'publication'}>
        <Loading fallback={<p class={form.info}>投稿の記録を読み込み中…</p>}>
          <Publication screen={guard.screen()} scope={props.scope} content={props.content} version={props.version}
            account={current()} ready={canReview() && !ready.busy() && revision()?.publication_allowed === true} />
        </Loading>
      </Show>
      <Show when={(view() === 'qa' || view() === 'rights') && view()} keyed>{kind =>
        <Loading fallback={<p class={form.info}>確認の記録を読み込み中…</p>}>
          <Assessment {...props} screen={guard.screen()} kind={kind as 'qa' | 'rights'} account={current()} reload={() => void ready.reload()} />
        </Loading>}</Show>
    </>}</Show>
    <Show when={view() === 'history'}>
      <ReadState busy={history.busy()} error={history.error()} retry={() => void history.reload()} />
      <For each={history.data()?.filter(row => row.content_variant_id === props.item.id && row.content_item_id === props.content.id && belongs(row, props.scope))}>{row =>
        <details><summary>第{row.version}版 · {date(row.created_at)}</summary><div class={form.stack}><Version version={row} /></div></details>}</For>
    </Show>
  </section>;
}

function createVariants(content: () => Content, scope: () => Scope) {
  const data = createQuery<Detail[]>(() => media + '/content-variants?content_item_id=' + segment(content().id) + '&limit=100');
  const entries = createMemo(() => data.data()?.filter(row => belongs(row, scope()) && row.content_item_id === content().id && row.current_revision &&
    belongs(row.current_revision, scope()) && row.current_revision.content_variant_id === row.id && row.current_revision.content_item_id === content().id &&
    row.current_revision.platform === row.platform && digest(row.current_revision.content_hash)));
  return { data, entries };
}

function Drafts(props: Binding & { connect: () => void }) {
  const guard = createTabGuard(() => props.screen);
  const { data, entries } = createVariants(() => props.content, () => props.scope);
  const accounts = createQuery<Account[]>(() => accountList(props.scope));
  const available = createMemo(() => accounts.data()?.filter(row => accountInScope(row, props.scope)) ?? []);
  const [edit, setEdit] = createSignal<'new' | Variant>();
  const [saved, setSaved] = createSignal('');
  const active = () => available().some(row => row.status === 'active');
  const allowed = createMemo(() => !['published', 'archived'].includes(props.content.status) && !accounts.error() && !data.error() && props.screen.online);
  return <>
    <ReadState busy={accounts.busy()} error={accounts.error()} retry={() => void accounts.reload()} />
    <ReadState busy={data.busy()} error={data.error()} retry={() => void data.reload()} />
    <Show when={edit()} keyed fallback={<>
      <Show when={saved() && entries()?.some(row => row.id === saved())}><p role="status" class={form.notice}>原稿を保存しました。</p></Show>
      <Show when={entries()}>
        <For each={entries()} keyed={entry => entry.current_revision!.id} fallback={<p class={css.dimt}>原稿はまだありません。</p>}>{entry =>
          <Draft {...props} screen={guard.screen()} item={entry()} version={entry().current_revision!}
            account={available().find(row => row.id === entry().current_revision?.platform_account_id)}
            edit={() => { if (guard.allowed()) setEdit(entry().current_revision!); }} />}</For>
      </Show>
      <Show when={accounts.data() && !active()} fallback={<Show when={allowed()}>
        <button type="button" class="primary" onClick={() => { if (guard.allowed()) setEdit('new'); }}>原稿を追加</button></Show>}>
        <p class={form.meta}>投稿先のアカウント未連携</p>
        <button type="button" class={form.link} onClick={() => props.connect()}>投稿先を連携 ›</button>
      </Show>
    </>}>{item => <Loading fallback={<p role="status">読み込み中…</p>}>
      <Editor {...props} screen={guard.screen()} accounts={available()} prior={item === 'new' ? undefined : item}
        saved={id => { setSaved(id); setEdit(undefined); void data.reload(); }} cancel={() => setEdit(undefined)} />
    </Loading>}</Show>
  </>;
}

export function adoption(item: Content): Schema['StockAdoptionRequest'] {
  if (!['ready', 'draft'].includes(item.status) || !digest(item.content_hash) || !Number.isSafeInteger(item.version) || item.version <= 0)
    throw new ApiError(409, '企画を');
  return { action: item.status === 'draft' ? 'adopt' : 'withdraw', expected_content_item_hash: item.content_hash, expected_version: item.version };
}

/** 企画の概要。状態と、送る文章と、次にできること。 */
function Plan(props: SnsProps & { content: Content; scope: Scope | undefined; stock: Stock | undefined; person: Person | undefined; changed: () => void }) {
  const send = command();
  const changes = action();
  const drafts = createQuery<Detail[]>(() => media + '/content-variants?content_item_id=' + segment(props.content.id) + '&limit=100');
  const text = () => (drafts.data() ?? []).flatMap(row => row.current_revision && row.content_item_id === props.content.id
    ? [{ id: row.id, platform: mediaLabels[row.platform], body: bodyText(row.current_revision.payload) }] : []);
  const state = () => itemState(props.content, props.stock, props.dots.actions.data() ?? []);
  const matching = createMemo(() => props.stock?.content_hash === props.content.content_hash && props.stock?.version === props.content.version);
  const can = createMemo(() => !!props.scope && scopedContent(props.content, props.scope) && (props.content.status === 'ready' ||
    (props.content.status === 'draft' && matching() && props.stock?.stock_status === 'awaiting_adoption' && !props.stock.blockers?.length)));
  const progress = () => {
    const rows = props.stock?.variants ?? [];
    return rows.length ? rows.map(row => mediaLabels[row.platform] + '：品質 ' + result(row.qa_result) + '、権利 ' + result(row.rights_result)).join('\n') : '原稿はまだありません';
  };
  function decide() {
    const scope = props.scope, item = props.content;
    if (!scope || !can() || !props.screen.online || changes.busy()) return;
    const body = adoption(item);
    function request() { return send<Schema['ContentItemStockDecisionResponse']>(mediaItem('content-items', item.id) + '/stock-adoption', 'POST', body); }
    function done(row: Awaited<ReturnType<typeof request>>) {
      if (!scope || confirmed(row).content_item_id !== item.id || row.event_type !== body.action || !belongs(row, scope) || !digest(row.decision_hash))
        throw new ApiError(409, '採用の記録を確認できませんでした。');
      changes.setNotice(body.action === 'adopt' ? '採用しました。' : '採用を取り消しました。');
      props.changed();
    }
    void changes.run(request, done);
  }
  const ask = () => '企画「' + props.content.title + '」（番号 ' + props.content.id + '）について、';
  return <>
    <Facts rows={[
      ['状態', <span class={toneClass(state().tone)}>{state().text}</span>], ['投稿予定', when(props.content.scheduled_at) || '未定'],
      ['進捗', <span style={{ 'white-space': 'pre-line' }}>{progress()}</span>], ['目的', props.content.objective ?? ''],
      ['作成', date(props.content.created_at) + (props.content.input_kind === 'research' ? '（調査から）' : '')],
    ]} />
    <Show when={matching() && props.stock?.blockers?.length}><Section title="採用できない理由"><ul>{<For each={props.stock!.blockers}>{row => <li class={css.bd}>{blockerText(row)}</li>}</For>}</ul></Section></Show>
    <ReadState busy={drafts.busy()} error={drafts.error()} retry={() => void drafts.reload()} present={!!drafts.data()} />
    <Show when={text().length}><Section title="原稿"><For each={text()}>{row => <div style={{ 'margin-bottom': '8px' }}>
      <Show when={text().length > 1}><p class={css.dimt}>{row.platform}</p></Show><p class={[css.box, css.pre]}>{row.body || '文章はありません。'}</p></div>}</For></Section></Show>
    <Section title="企画の内容"><div class={css.box}><MessageBody text={props.content.brief} /></div></Section>
    <Show when={props.content.source_findings?.length}><Section title="調査で確認した情報"><For each={props.content.source_findings}>{row => <div class={css.item}><p>{row.statement}</p></div>}</For></Section></Show>
    <Show when={props.content.source_candidates?.length}><Section title="元の候補"><For each={props.content.source_candidates}>{row => <div class={css.item}><b>{row.title}</b>
      <Show when={sourceUrl(row.source_url)}>{url => <a class={css.lnk} href={url()} target="_blank" rel="noopener noreferrer">出典を開く ↗</a>}</Show></div>}</For></Section></Show>
    <ActionState state={changes} />
    <div class={css.opts}>
      <Show when={state().action}>{id => <button type="button" class={css.go} onClick={() => props.dots.open('confirm', 'act~' + id())}>「確認」で開く</button>}</Show>
      <Show when={can()}><button type="button" class={props.content.status === 'draft' && !state().action ? css.go : css.btn} disabled={changes.busy() || !props.screen.online} onClick={decide}>{props.content.status === 'draft' ? '企画を採用' : '採用を取り消す'}</button></Show>
      <Show when={props.dots.desk}><button type="button" class={css.btn} onClick={() => props.dots.consult(ask())}>AoiDotsに相談</button></Show>
    </div>
  </>;
}

const parts = [['plan', '企画'], ['variants', '原稿'], ['assets', '素材'], ['generation', '生成']] as const;

/** 右の欄で開く企画。 */
export function ItemPane(props: SnsProps & { id: string; scope: Scope | undefined; person: Person | undefined; reading: boolean; changed: () => void }) {
  const own = createQuery<Content>(() => props.sns.target().kind === 'item' && props.sns.target().id === props.id ? undefined : mediaItem('content-items', props.id));
  const query = () => props.sns.target().kind === 'item' && props.sns.target().id === props.id ? props.sns.item : own;
  const part = () => props.sns.target().kind === 'item' ? props.sns.target().part : 'plan';
  const content = createMemo(() => {
    const row = query().data();
    return row && row.id === props.id && row.owner_user_id === props.screen.user?.id && digest(row.content_hash) && !query().error() ? row : undefined;
  });
  // 前の版のチャンネル設定で作った企画は、読むことだけできる。
  const scope = createMemo(() => { const row = content(), now = props.scope; return row && now && scopedContent(row, now) ? now : undefined; });
  const stock = () => props.sns.stockOf(props.id);
  const name = () => props.sns.channel()?.current_revision.display_name;
  function changed() { props.changed(); void query().reload(); }
  return <>
    <PaneHead back={name() ?? 'SNS'} onBack={() => props.dots.setLevel('main')} path={['SNS', name() ?? '', '企画'].filter(Boolean)} title={content()?.title ?? '企画'} />
    <div class={css.tabs} role="group" aria-label="企画の表示"><For each={parts}>{([key, title]) =>
      <button type="button" aria-pressed={part() === key ? 'true' : 'false'} onClick={() => props.sns.open('item~' + props.id + (key === 'plan' ? '' : '~' + key), 'sub')}>{title}</button>}</For></div>
    <PaneScroll>
      <ReadState busy={query().busy()} error={query().error()} retry={() => void query().reload()} present={!!query().data()} />
      <Show when={query().data() && !content()}><p role="alert">この企画の所有者を確認できません。</p></Show>
      <Show when={content()}>{row => <>
        <Show when={part() === 'plan'}><Plan {...props} content={row()} scope={scope()} stock={stock()} changed={changed} /></Show>
        <Show when={!scope() && !props.reading}><p class={css.wt}>以前のチャンネル設定（閲覧のみ）</p></Show>
        <Show when={part() !== 'plan' && scope()}>{target => <div class={form.tool}><Switch>
          <Match when={part() === 'variants'}><Drafts screen={props.screen} scope={target()} content={row()} connect={() => props.dots.open('settings', 'connections')} /></Match>
          <Match when={part() === 'assets'}><Assets screen={props.screen} scope={target()} content={row()} /></Match>
          <Match when={part() === 'generation'}><Loading fallback={<p role="status">読み込み中…</p>}>
            <Generate screen={props.screen} scope={target()} content={row()} openAssets={() => props.sns.open('item~' + props.id + '~assets', 'sub')}
              openRules={() => props.sns.open(target().person + '~rules', 'sub')} /></Loading></Match>
        </Switch></div>}</Show>
      </>}</Show>
    </PaneScroll>
  </>;
}

const types: [string, string][] = [['social_content', '投稿'], ['image', '画像'], ['article', '記事'], ['x_post', 'Xの投稿'], ['youtube_video', 'YouTubeの動画'], ['youtube_short', 'ショート動画'], ['music', '音楽']];

/** 企画の追加。制作計画がまだ無いチャンネルでは、先に計画を用意する。 */
export function NewItem(props: { screen: ScreenProps; scope: Scope; person: Person; saved: (id: string) => void }) {
  const records = createQuery<Schema['EditorialProgramSummaryResponse'][]>(() => media + '/editorial-programs?project_id=' + segment(props.scope.project));
  const programs = createMemo(() => records.data()?.filter(row => row.persona_id === props.scope.person && belongs(row, props.scope) && row.state !== 'archived') ?? []);
  const [selection, setSelection] = createSignal('');
  const selected = createMemo(() => programs().find(row => row.id === selection()) ?? programs()[0]);
  const [title, setTitle] = createSignal('');
  const [brief, setBrief] = createSignal('');
  const [type, setType] = createSignal('social_content');
  const [objective, setObjective] = createSignal('');
  const changes = action();
  const send = command();
  let made = false;
  createGuard(() => props.screen, () => !made && !!(title().trim() || brief().trim() || objective().trim()), () => !made && changes.busy());
  const disabled = () => changes.busy() || !props.screen.online;
  function createProgram() {
    if (disabled() || programs().length) return;
    const scope = props.scope;
    const input: Schema['EditorialProgramCreateRequest'] = {
      persona_id: scope.person, name: props.person.current_revision.display_name + 'の制作計画', objective: '制作内容、品質と権利を確認する',
      enabled: false, state: 'draft', cadence: 'manual', content_type: 'social_content', draft_generation_policy: 'human_review',
    };
    function request() { return send<Schema['EditorialProgramDetailResponse']>(media + '/editorial-programs', 'POST', input); }
    function done(result: Awaited<ReturnType<typeof request>>) {
      if (!belongs(result, scope) || result.persona_id !== scope.person) throw new ApiError(409, '制作計画のチャンネルが一致しません。');
      setSelection(result.id); void records.reload();
    }
    void changes.run(request, done);
  }
  function save() {
    const program = selected(), scope = props.scope;
    if (!program || disabled() || !brief().trim() || !title().trim()) return;
    const input: Schema['ContentItemCreateRequest'] = {
      editorial_program_id: program.id, persona_revision_id: scope.revision, input_kind: 'user_authored',
      title: title().trim(), brief: brief(), objective: objective().trim() || null, content_type: type(),
    };
    function request() { return send<Content>(media + '/content-items', 'POST', input); }
    function done(value: Awaited<ReturnType<typeof request>>) {
      if (!scopedContent(value, scope) || value.editorial_program_id !== input.editorial_program_id || value.input_kind !== 'user_authored' || value.brief !== input.brief)
        throw new ApiError(409, '保存した企画の内容を確認できません。');
      made = true;
      props.saved(value.id);
    }
    void changes.run(request, done);
  }
  return <>
    <ReadState busy={records.busy()} error={records.error()} retry={() => void records.reload()} present={!!records.data()} />
    <Show when={records.data() && !records.error()}>
      <Show when={programs().length} fallback={<>
        <p class={css.say}>制作計画なし</p>
        <div class={css.opts}><button type="button" class={css.go} disabled={disabled()} onClick={createProgram}>制作計画を用意</button></div>
      </>}>
        <form onSubmit={e => { e.preventDefault(); save(); }}><fieldset class={css.fieldset} disabled={disabled()}>
          <Show when={programs().length > 1}><Labeled name="制作計画"><select name="program" value={selected()?.id ?? ''} onChange={e => setSelection(e.currentTarget.value)}>
            <For each={programs()}>{row => <option value={row.id}>{row.current_revision.name}</option>}</For></select></Labeled></Show>
          <Labeled name="企画名"><input class={css.tin} name="title" required maxlength={500} value={title()} onInput={e => setTitle(e.currentTarget.value)} /></Labeled>
          <Labeled name="企画の内容"><textarea class={css.tin} name="brief" rows={6} maxlength={8000} required value={brief()} onInput={e => setBrief(e.currentTarget.value)} /></Labeled>
          <Labeled name="目的"><input class={css.tin} name="objective" value={objective()} maxlength={4000} onInput={e => setObjective(e.currentTarget.value)} /></Labeled>
          <Labeled name="形式"><select name="content_type" value={type()} onChange={e => setType(e.currentTarget.value)}>
            <For each={types}>{([key, name]) => <option value={key}>{name}</option>}</For></select></Labeled>
          <div class={css.opts}><button type="submit" class={css.go} disabled={!title().trim() || !brief().trim()}>企画を保存</button></div>
        </fieldset></form>
      </Show>
    </Show>
    <ActionState state={changes} />
  </>;
}
