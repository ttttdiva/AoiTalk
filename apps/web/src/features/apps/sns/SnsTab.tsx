import { createEffect, createMemo, For, Match, Show, Switch } from 'solid-js';

import { createQuery } from '../../operations/async';
import { mediaItem } from '../opportunities/business';
import css from '../../operations/dots.module.css';
import type { TabProps } from '../../operations/dots';
import { Body, MainHead, MainScroll, PaneHead, PaneScroll } from '../../operations/Frame';
import { scopeFor, type Person, type Scope } from './media';
import { Group, Row } from '../../operations/parts';
import { ReadState } from '../../operations/shared';
import { createSns, platforms, type Sns, type SnsProps } from './sns';
import { ChannelMain, itemList, settings } from './SnsChannel';
import { ItemPane, NewItem } from './SnsItem';
import { ResearchPane, RoutineForm } from './SnsResearch';
import { Profile, References, Rules, Setup } from './SnsSettings';

function List(props: SnsProps) {
  const at = () => props.sns.target();
  const current = () => at().kind === 'setup' ? '' : props.sns.channel()?.id;
  return <div class={css.scroll}>
    <ReadState busy={props.sns.portfolio.busy()} error={props.sns.portfolio.error()} retry={props.sns.refresh} present={!!props.sns.portfolio.data()} />
    <ReadState busy={props.sns.people.busy()} error={props.sns.people.error()} retry={props.sns.refresh} present={!!props.sns.people.data()} />
    <Show when={props.sns.portfolio.data() && !props.sns.owned()}><p class={css.g}>チャンネルの利用権限なし</p></Show>
    <Show when={props.sns.channels().length}><Group name="チャンネル">
      <For each={props.sns.channels()} keyed={row => row.id}>{row => <Row title={row().current_revision.display_name} current={current() === row().id && !stray(props.sns)}
        status={[platforms(row()), props.sns.next(row())].filter(Boolean).join(' · ')} open={() => props.sns.open(row().id, 'main')} />}</For>
    </Group></Show>
    <Show when={props.sns.people.data() && props.sns.portfolio.data() && props.sns.portfolio.data()!.status !== 'ready'}>
      <Group name="準備"><Row title="チャンネルの構成" current={at().kind === 'setup'} open={() => props.sns.open('setup', 'main')} /></Group></Show>
    <Show when={props.sns.strayItems().length}><Group name="チャンネル外の企画" count={props.sns.strayItems().length}>
      <For each={props.sns.strayItems()} keyed={row => row.id}>{row => <Row title={row().title} status={row().brand_name} current={at().kind === 'item' && at().id === row().id}
        open={() => props.sns.open('item~' + row().id, 'sub')} />}</For></Group></Show>
    <Show when={props.sns.strayRoutines().length}><Group name="チャンネル外の調査" count={props.sns.strayRoutines().length}>
      <For each={props.sns.strayRoutines()} keyed={row => row.id}>{row => <Row title={row().current_revision.name} current={at().kind === 'research' && at().id === row().id}
        open={() => props.sns.open('research~' + row().id, 'sub')} />}</For></Group></Show>
    <ReadState busy={props.sns.stock.busy()} error={props.sns.stock.error()} retry={() => void props.sns.stock.reload()} present />
  </div>;
}
/** どのチャンネルにも入らない対象を開いているかどうか。 */
function stray(sns: Sns) {
  const { kind, id } = sns.target();
  return kind === 'item' && sns.strayItems().some(row => row.id === id) || kind === 'research' && sns.strayRoutines().some(row => row.id === id);
}

/** SNS。左でチャンネルを選び、中央に予定と企画、右に選んだものの中身を出す。 */
export default function SnsTab(props: TabProps) {
  const sns = createSns(props);
  const at = () => sns.target();
  const channel = () => sns.channel();
  createEffect(() => channel()?.id, id => { if (id) sns.remember(id); });
  const list = itemList(sns, channel);
  const person = createQuery<Person>(() => channel() ? mediaItem('characters', channel()!.id) : undefined);
  // 一覧と詳細の版がそろった時だけ、書き込みに使う。
  const current = createMemo(() => {
    const row = person.data(), now = channel();
    return row && now && !person.error() && row.id === now.id && row.owner_user_id === props.screen.user?.id && row.owner_user_id === now.owner_user_id && row.project_id === now.project_id &&
      row.current_revision.id === now.current_revision.id && row.current_revision.content_hash === now.current_revision.content_hash ? row : undefined;
  });
  const scope = createMemo(() => { const row = current(); if (!row) return undefined; try { return scopeFor(row); } catch { return undefined; } });
  // 入力中の画面は、読み直している間も閉じない。版が変わったかどうかは、保存する時に確かめる。
  const held = createMemo<{ person: Person; scope: Scope } | undefined>(previous => {
    const row = current(), now = scope();
    return row && now ? { person: row, scope: now } : previous?.scope.person === channel()?.id ? previous : undefined;
  });
  const refresh = () => { sns.refresh(); void person.reload(); };
  const part = () => at().kind === 'channel' ? at().part : '';
  const shown = () => at().kind === 'item' ? at().id : at().kind === 'channel' && !part() ? list.rows()[0]?.id ?? '' : '';
  const name = () => channel()?.current_revision.display_name ?? '';
  const back = () => props.dots.setLevel('main');
  const title = (key: string) => key in settings ? settings[key as keyof typeof settings][0] : key === 'new' ? '企画の追加' : '調査の追加';
  return <Body level={props.dots.level()} list={<List {...props} sns={sns} />} main={
    <Switch>
      <Match when={at().kind === 'setup'}>
        <MainHead back="SNSの一覧" onBack={() => props.dots.setLevel('list')} path={['SNS', '準備']} title="チャンネルの構成" />
        <MainScroll>
          <Show when={sns.owned() && sns.people.data()} fallback={<ReadState busy={sns.portfolio.busy() || sns.people.busy()} error={sns.portfolio.error() || sns.people.error()} retry={refresh} />}>
            <Show when={sns.portfolio.data()!.status !== 'ready'} fallback={<p class={css.gone}>チャンネルは用意済みです。</p>}>
              <Setup screen={props.screen} portfolio={sns.portfolio.data()!} people={sns.people.data()!} refresh={refresh} /></Show></Show>
        </MainScroll>
      </Match>
      <Match when={channel()?.id} keyed>{id => <Show when={channel()?.id === id}><ChannelMain {...props} sns={sns} channel={channel()!} list={list} shown={shown()} /></Show>}</Match>
      <Match when={true}>
        <MainHead back="SNSの一覧" onBack={() => props.dots.setLevel('list')} path={['SNS']} title="SNS" />
        <MainScroll>
          <ReadState busy={sns.portfolio.busy() || sns.people.busy()} error={sns.portfolio.error() || sns.people.error()} retry={refresh} />
          <Show when={sns.people.data()}><p class={css.dimt}>{at().id ? 'このチャンネルは登録されていないか、保管されています。' : 'チャンネルはまだありません。'}</p></Show>
        </MainScroll>
      </Match>
    </Switch>} pane={
    <Switch>
      <Match when={at().kind === 'research' && at().id && at().id !== 'new' && at().id} keyed>{id => <ResearchPane {...props} sns={sns} id={id} />}</Match>
      <Match when={part() || at().kind === 'research' && 'research'} keyed>{key => <>
        <PaneHead back={name() || 'SNS'} onBack={back} path={['SNS', name(), title(key)].filter(Boolean)} title={title(key)} />
        <PaneScroll>
          <ReadState busy={person.busy()} error={person.error()} retry={refresh} present={!!person.data()} />
          <Show when={person.data() && !current() && !person.busy() && !sns.people.busy()}>
            <p role="alert" class={css.wt}>チャンネル設定が別の画面で新しくなりました。</p>
            <div class={css.opts}><button type="button" class={css.btn} onClick={refresh}>最新の設定を開く</button></div></Show>
          <Show when={channel()?.id} keyed>{_id => <Show when={channel()}>{row => <Switch>
            <Match when={key === 'research'}><RoutineForm screen={props.screen} channel={row()} refresh={() => void sns.routines.reload()} done={id => { if (id) sns.open('research~' + id, 'sub'); }} /></Match>
            <Match when={held()}>{now => <Switch>
              <Match when={key === 'profile'}><Profile screen={props.screen} scope={now().scope} person={now().person} refresh={refresh} /></Match>
              <Match when={key === 'rules'}><Rules screen={props.screen} scope={now().scope} person={now().person} refresh={refresh} /></Match>
              <Match when={key === 'resources'}><References screen={props.screen} scope={now().scope} person={now().person} refresh={refresh} /></Match>
              <Match when={key === 'new'}><NewItem screen={props.screen} scope={now().scope} person={now().person} saved={id => { void list.items.reload(); void sns.stock.reload(); sns.open('item~' + id, 'sub'); }} /></Match>
            </Switch>}</Match>
          </Switch>}</Show>}</Show>
        </PaneScroll>
      </>}</Match>
      <Match when={shown()} keyed>{id => <ItemPane {...props} sns={sns} id={id} scope={scope()} person={current()} reading={person.busy() || !person.data()} changed={() => { void list.items.reload(); void sns.stock.reload(); }} />}</Match>
    </Switch>} />;
}
