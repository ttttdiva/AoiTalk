import { createMemo, createSignal, For, Show } from 'solid-js';

import { message, type ScreenProps } from '../../../platform';
import { action, createLiveRefresh, createQuery } from '../../operations/async';
import { command, media, mediaItem } from '../opportunities/business';
import { moment, segment, timestamp, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { MainHead, MainScroll } from '../../operations/Frame';
import { accountList, digest, mediaLabels, type Account } from './media';
import { Field, NumberField, Section, toneClass } from '../../operations/parts';
import { ActionState, ReadState } from '../../operations/shared';
import { accountName, accountState, placeholder, type Credential, type LinkState } from '../../settings/assignees/settingsLinks';
import { itemState, platforms, when, type Channel, type Event, type ItemRow, type SnsProps } from './sns';
import form from './sns.module.css';

const day = 86400000;
const weekday = new Intl.DateTimeFormat('ja-JP', { weekday: 'short' });
const kinds: Record<string, string> = { research: '調査', editorial_draft: '企画', review: '確認', generation: '生成', publication: '投稿' };
const midnight = (value: number) => new Date(value).setHours(0, 0, 0, 0);

function Week(props: SnsProps & { channel: Channel }) {
  const [shift, setShift] = createSignal(0);
  const start = createMemo(() => { const at = new Date(midnight(Date.now())); at.setDate(at.getDate() + shift() * 7); return +at; });
  const days = createMemo(() => Array.from({ length: 7 }, (_, i) => { const at = new Date(start()); at.setDate(at.getDate() + i); return +at; }));
  const events = createQuery<Schema['MediaCalendarResponse']>(() => media + '/calendar?' + new URLSearchParams({
    project_id: props.channel.project_id!, start: new Date(start()).toISOString(), end: new Date(start() + 7 * day - 1).toISOString(), limit: '100' }));
  const on = (at: number) => (events.data()?.items ?? []).filter(row => midnight(timestamp(row.starts_at)) === at);
  function show(event: Event) {
    const { type, id } = event.reference;
    if (type === 'external_action') props.dots.open('confirm', 'act~' + id);
    else if (type === 'research_routine') props.sns.open('research~' + id, 'sub');
    else if (type === 'content_item') props.sns.open('item~' + id, 'sub');
  }
  const opens = (event: Event) => ['external_action', 'research_routine', 'content_item'].includes(event.reference.type);
  const text = (event: Event) => (event.kind === 'publication' ? '' : (kinds[event.kind] ?? event.kind) + '：') + event.title;
  const range = () => new Date(start()).toLocaleDateString('ja-JP', { month: 'numeric', day: 'numeric' }) + '〜' + new Date(days()[6]!).toLocaleDateString('ja-JP', { month: 'numeric', day: 'numeric' });
  return <div>
    <div class={form.weekNav}>
      <h3>週間予定</h3>
      <Show when={shift()}><span class={css.dimt}>{range()}</span><button type="button" class={css.ghost} onClick={() => setShift(0)}>今週</button></Show>
      <button type="button" class={css.sq} aria-label="前の週" title="前の週" onClick={() => setShift(value => value - 1)}>‹</button>
      <button type="button" class={css.sq} aria-label="次の週" title="次の週" onClick={() => setShift(value => value + 1)}>›</button>
    </div>
    <ReadState busy={events.busy()} error={events.error()} retry={() => void events.reload()} present />
    <div class={css.week}><For each={days()}>{at => <div data-today={at === midnight(Date.now()) ? '' : undefined}>
      {new Date(at).getDate()} {weekday.format(at)}
      <For each={on(at)}>{event => <Show when={opens(event)} fallback={<b style={{ display: 'block', color: 'var(--foreground)' }}>{text(event)}</b>}>
        <button type="button" onClick={() => show(event)} title={event.requires_human_action ? '確認が必要' : undefined}>
          <span class={event.requires_human_action ? css.wt : undefined}>{text(event)}</span></button></Show>}</For>
    </div>}</For></div>
    <Show when={events.data()?.has_more}><p class={css.dimt}>先頭100件を表示中</p></Show>
  </div>;
}

function Link(props: SnsProps & { account: Account }) {
  const credential = createQuery<Credential | null>(() => placeholder(props.account) ? undefined : mediaItem('platform-accounts', props.account.id) + '/credential');
  const state = (): LinkState => credential.error() ? ['状態を取得できません', 'bad'] : accountState(props.account, credential.data());
  return <button type="button" class={[css.li, css.c5]} onClick={() => props.dots.open('settings', 'connections~' + props.account.id)}>
    <b>{accountName(props.account)}</b><span>{mediaLabels[props.account.platform]}</span><span class={toneClass(state()[1])}>{state()[0]}</span>
  </button>;
}

export const settings = {
  profile: ['プロフィール', '語り口、テーマ、扱わない話題など'],
  rules: ['制作条件', '画像と動画の形式、プロンプトのひな形など'],
  resources: ['参照資料', '発信ルール、権利、参考画像など'],
} as const;

type Program = Schema['EditorialProgramSummaryResponse'];
/** 制作計画ごとの投稿数の上限。達した計画の投稿は、承認しても送らない。 */
function Limits(props: { screen: ScreenProps; channel: Channel }) {
  const programs = createQuery<Program[]>(() => media + '/editorial-programs?project_id=' + segment(props.channel.project_id!));
  const rows = () => programs.data()?.filter(row => row.persona_id === props.channel.id && row.owner_user_id === props.screen.user?.id && row.state !== 'archived') ?? [];
  const work = action(), send = command();
  function save(row: Program, max_publications: number | null) {
    const { name, objective, content_type, cadence, target_platforms, target_account_refs, content_pillar, required_resources, default_creative_recipe_ref,
      default_qa_policy_ref, experiment_ref, draft_generation_policy, version } = row.current_revision;
    void work.run(() => send(mediaItem('editorial-programs', row.id) + '/revisions', 'POST', { name, objective, content_type, cadence, target_platforms, target_account_refs, content_pillar,
      required_resources, default_creative_recipe_ref, default_qa_policy_ref, experiment_ref, draft_generation_policy, expected_version: version, max_publications }), () => void programs.reload(),
    reason => { void programs.reload(); return message(reason); });
  }
  return <>
    <ReadState busy={programs.busy()} error={programs.error()} retry={() => void programs.reload()} present />
    <div class={css.form}><For each={rows()} keyed={row => row.id}>{row => <Field name={rows().length > 1 ? row().current_revision.name + 'の投稿数の上限' : '投稿数の上限'}>
      <NumberField label={rows().length > 1 ? row().current_revision.name + 'の投稿数の上限' : '投稿数の上限'} placeholder="上限なし" value={row().current_revision.max_publications} min={0} max={10_000} disabled={work.busy() || !props.screen.online} change={value => save(row(), value)} /></Field>}</For></div>
    <ActionState state={work} />
  </>;
}

/** 企画の一覧。右で開いている企画を、一覧でも選んだ状態にする。 */
export function itemList(sns: SnsProps['sns'], channel: () => Channel | undefined) {
  const items = createQuery<ItemRow[]>(() => channel()?.project_id ? media + '/content-items?project_id=' + segment(channel()!.project_id!) + '&limit=100' : undefined);
  const rows = createMemo(() => (items.data() ?? []).filter(row => row.project_id === channel()?.project_id && digest(row.content_hash) &&
    (row.status !== 'archived' || sns.target().id === row.id)));
  return { items, rows };
}

export function ChannelMain(props: SnsProps & { channel: Channel; list: ReturnType<typeof itemList>; shown: string }) {
  const accounts = createQuery<Account[]>(() => accountList({ project: props.channel.project_id!, person: props.channel.id }));
  // 入力中の画面が使う記録は読み直さず、一覧だけを新しくする。
  createLiveRefresh(() => props.screen.online, () => {
    for (const query of [props.list.items, accounts, props.sns.stock, props.sns.coming, props.sns.routines]) if (!query.busy()) void query.reload();
  }, 60_000);
  const routines = () => props.sns.routines.data()?.filter(row => row.persona_id === props.channel.id || !row.persona_id && row.project_id === props.channel.project_id) ?? [];
  const at = () => props.sns.target();
  const part = () => at().kind === 'channel' ? at().part : '';
  const name = () => props.channel.current_revision.display_name;
  const go = (key: string) => props.sns.open(key, 'sub');
  const planned = (row: ItemRow) => when(row.scheduled_at) || moment(row.created_at) + ' 作成';
  return <>
    <MainHead back="SNSの一覧" onBack={() => props.dots.setLevel('list')} path={['SNS', name()]} title={name()}
      status={[platforms(props.channel), props.sns.next(props.channel)].filter(Boolean).join(' · ')} />
    <MainScroll>
      <Week {...props} />
      <Section title="企画">
        <ReadState busy={props.list.items.busy()} error={props.list.items.error()} retry={() => void props.list.items.reload()} present={!!props.list.items.data()} />
        <Show when={props.list.items.data()}><div class={css.tb}>
          <For each={props.list.rows()} keyed={row => row.id} fallback={<p class={css.dimt}>企画はまだありません。</p>}>{row => {
            const state = () => itemState(row(), props.sns.stockOf(row().id), props.dots.actions.data() ?? []);
            return <button type="button" class={[css.li, css.c5]} aria-current={props.shown === row().id ? 'true' : undefined} onClick={() => go('item~' + row().id)}>
              <b>{row().title}</b><span class={toneClass(state().tone)}>{state().text}</span><span>{planned(row())}</span></button>;
          }}</For>
        </div></Show>
        <button type="button" class={css.lnk} aria-current={part() === 'new' ? 'true' : undefined} onClick={() => go(props.channel.id + '~new')}>企画を追加 ›</button>
      </Section>
      <Section title="調査">
        <ReadState busy={props.sns.routines.busy()} error={props.sns.routines.error()} retry={() => void props.sns.routines.reload()} present={!!props.sns.routines.data()} />
        <div class={css.tb}><For each={routines()} keyed={row => row.id}>{row =>
          <button type="button" class={[css.li, css.c5]} aria-current={at().kind === 'research' && at().id === row().id ? 'true' : undefined} onClick={() => go('research~' + row().id)}>
            <b>{row().current_revision.name}</b><span>{row().current_revision.objective}</span></button>}</For></div>
        <button type="button" class={css.lnk} aria-current={part() === 'research' ? 'true' : undefined} onClick={() => go(props.channel.id + '~research')}>調査を追加 ›</button>
      </Section>
      <Section title="チャンネル設定">
        <div class={css.tb}><For each={Object.entries(settings)}>{([key, [title, note]]) =>
          <button type="button" class={css.li} style={{ 'grid-template-columns': '8em minmax(0, 1fr)' }} aria-current={part() === key ? 'true' : undefined}
            onClick={() => go(props.channel.id + '~' + key)}><b>{title}</b><span>{note}</span></button>}</For></div>
        <Limits screen={props.screen} channel={props.channel} />
      </Section>
      <Section title="外部連携">
        <ReadState busy={accounts.busy()} error={accounts.error()} retry={() => void accounts.reload()} present={!!accounts.data()} />
        <Show when={accounts.data()}>{rows => <div class={css.tb}>
          <For each={rows().filter(row => row.persona_id === props.channel.id)} keyed={row => row.id} fallback={<p class={css.dimt}>連携はまだありません。</p>}>{row => <Link {...props} account={row()} />}</For></div>}</Show>
        <button type="button" class={css.lnk} onClick={() => props.dots.open('settings', 'connections')}>設定の外部連携で開く ›</button>
      </Section>
    </MainScroll>
  </>;
}
