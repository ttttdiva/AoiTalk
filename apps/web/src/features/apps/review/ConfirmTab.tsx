import { createEffect, createMemo, createSignal, For, Match, Show, Switch } from 'solid-js';

import { api, json } from '../../../platform';
import { ActionMain, createActionQuery, ActionSide } from './ActionReview';
import { action, createQuery } from '../../operations/async';
import { automationPath, clock, failureNote, isToday, label, moment, type Automation, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { actionKind, type Ask, type TabProps } from '../../operations/dots';
import { Body, MainHead, MainScroll, PaneHead, PaneScroll } from '../../operations/Frame';
import { Group, Pick, Row, Section, type Tone } from '../../operations/parts';
import { SessionQuestion } from '../../operations/Question';
import { ActionState, ReadState } from '../../operations/shared';

const groups: [Ask['group'], string, Tone][] = [['wait', '回答待ち', 'wait'], ['bad', '失敗', 'bad'], ['late', '締切切れ', undefined]];
const askedAt = (at?: string | null) => at ? (isToday(at) ? clock(at) : moment(at)) : '';

function FailedAutomation(props: TabProps & { row: Automation }) {
  const work = action();
  function done(answer: string) {
    props.dots.markAnswered({ key: 'auto~' + props.row.id, title: props.row.name, source: '自動化', answer });
    void props.dots.automations.reload();
  }
  function choose(value: string) {
    if (value === 'open') { props.dots.open('settings', 'automation~' + props.row.id); return; }
    const url = automationPath(props.row.id) + '/state';
    const finish = () => done('停止');
    void work.run(() => api<Automation>(url, json('PATCH', { enabled: false })), finish);
  }
  return <>
    <Section title="失敗の理由"><p class={css.say}>{failureNote(props.row.last_run?.error) || '理由は記録されていません。'}</p></Section>
    <Pick disabled={!props.screen.online} busy={work.busy()} answerLabel="その他の対処方法"
      options={[{ value: 'open', label: '自動化の設定を変更' },
        ...(props.row.system_key ? [] : [{ value: 'stop', label: '自動化を停止' }])]}
      choose={choose}
      write={text => { if (props.dots.tell('失敗している自動化「' + props.row.name + '」（番号 ' + props.row.id + '）について：' + text)) done(text);
        else work.setError('AoiDotsに送れません。前の送信が終わってから、もう一度送ってください。'); }} />
    <ActionState state={work} />
  </>;
}

function RunHistory(props: { dots: TabProps['dots']; id: string }) {
  const history = createQuery<Schema['AutomationHistoryResponse']>(() => automationPath(props.id) + '/history');
  return <>
    <ReadState busy={history.busy()} error={history.error()} retry={() => void history.reload()} present={!!history.data()} />
    <div class={css.tb}><For each={history.data()?.runs.slice(0, 20)}>{run =>
      <div class={css.li} style={{ 'grid-template-columns': '7em minmax(0, 1fr)' }}>
        <b>{askedAt(run.created_at)}{isToday(run.created_at) ? '' : ' ' + clock(run.created_at)}</b>
        <span class={run.state === 'failed' ? css.bd : run.state === 'succeeded' ? css.ok : undefined}>{label(run.state)}</span>
        <Show when={run.card_id}>{id => <button type="button" class={css.lnk} onClick={() => props.dots.openCard(id())}>チャットを開く ›</button>}</Show>
      </div>}</For></div>
    <button type="button" class={css.lnk} onClick={() => props.dots.open('settings', 'automation~' + props.id)}>設定の自動化で開く ›</button>
  </>;
}

/** 返事が必要なものと失敗を、1か所に集める。 */
export default function ConfirmTab(props: TabProps) {
  const [last, setLast] = createSignal<Ask>();
  // URLで開いている1件。無ければ先頭を開いておく。
  const key = createMemo(() => props.dots.target() || props.dots.asks()[0]?.key || props.dots.answered()[0]?.key || '');
  const kind = () => key().split('~')[0]!, id = () => key().slice(kind().length + 1);
  const ask = createMemo(() => props.dots.asks().find(row => row.key === key()));
  createEffect(ask, row => { if (row) setLast(row); });
  const answered = () => props.dots.answered().find(row => row.key === key());
  const isAction = () => ['act', 'read'].includes(kind());
  const query = createActionQuery(() => isAction() ? id() : undefined);
  const automation = () => props.dots.automations.data()?.find(row => row.id === id());
  const request = () => props.dots.desk?.approvals.queue().find(row => row.id === id());
  const empty = () => !props.dots.asks().length && !props.dots.answered().length && !props.dots.target();
  const known = () => ask() ?? (last()?.key === key() ? last() : undefined);
  const title = () => empty() ? '確認が必要なものはありません' : known()?.title || answered()?.title ||
    (isAction() && query.data() ? query.data()!.title || actionKind(query.data()!.action_type) + '（対象不明）' : '') || automation()?.name || '確認';
  const source = () => known()?.source ?? answered()?.source ?? (isAction() ? query.data()?.action_type?.startsWith('media.') ? 'SNS' : '案件' : '');
  const reload = () => { void props.dots.actions.reload(); };
  const summary = () => {
    const row = ask(), at = askedAt(row?.at);
    if (!row) return '';
    // 失敗の理由は本文に出すので、見出しでは繰り返さない。
    if (row.group === 'bad' && at) return at + 'に失敗';
    const waiting = at && at + 'から回答待ち';
    return isAction() && query.data()?.status === 'proposed' ? waiting : [waiting, row.note].filter(Boolean).join(' · ');
  };
  const doneText = () => {
    const row = answered();
    return !row || ask() ? '' : '「' + row.answer + '」と回答しました。';
  };
  const toMain = () => props.dots.setLevel('main');
  const sideTitle = () => isAction() ? query.data()?.opportunity_id ? '募集文' : '詳細' : '実行履歴';

  return <Body level={props.dots.level()} list={<div class={css.scroll}>
    <ReadState busy={props.dots.actions.busy()} error={props.dots.actions.error()} retry={reload} present={!!props.dots.actions.data() || !!props.dots.asks().length} />
    <For each={groups}>{([group, name, tone]) => <Show when={props.dots.asks().some(row => row.group === group)}>
      <Group name={name} tone={tone} count={props.dots.asks().filter(row => row.group === group).length}>
        <For each={props.dots.asks().filter(row => row.group === group)} keyed={row => row.key}>{row =>
          <Row title={row().title} time={askedAt(row().at)} status={row().source + ' · ' + row().note} tone={group === 'bad' ? 'bad' : undefined}
            current={key() === row().key} open={() => props.dots.open('confirm', row().key, 'main')} />}
        </For>
      </Group>
    </Show>}</For>
    <Show when={props.dots.answered().length}>
      <Group name="今日回答済み" count={props.dots.answered().length}>
        <For each={props.dots.answered()} keyed={row => row.key}>{row =>
          <Row title={row().title} time={clock(row().at)} status={row().answer} current={key() === row().key && !ask()} open={() => props.dots.open('confirm', row().key, 'main')} />}
        </For>
      </Group>
    </Show>
    <Show when={empty() && props.dots.actions.data()}><p class={css.g}>確認が必要なものはありません</p></Show>
  </div>} main={<>
    <MainHead back="確認の一覧" onBack={() => props.dots.setLevel('list')} path={['確認', source()].filter(Boolean)} title={title()}
      status={summary()} />
    <MainScroll>
      <Show when={!empty()}>
        <Show when={doneText()}>{text => <p class={css.gone} role="status">{text()}</p>}</Show>
        <Show when={key()} keyed>{current => <Switch>
          <Match when={isAction()}><ActionMain screen={props.screen} dots={props.dots} query={query} readOnly={current.startsWith('read~')} changed={reload} /></Match>
          <Match when={current.startsWith('auto~') && ask() && automation()}>{row => <FailedAutomation {...props} row={row()} />}</Match>
          <Match when={current.startsWith('req~') && request()}>{row =>
            <SessionQuestion bare request={row()} state={props.dots.desk!.approvals} answered={answer =>
              props.dots.markAnswered({ key: current, title: known()?.title ?? 'AoiDotsの確認', source: 'AoiDots', answer })} />}
          </Match>
          <Match when={!ask() && !answered()}><p class={css.gone}>この確認は、もうありません。</p></Match>
        </Switch>}</Show>
        <Show when={isAction() || kind()==='auto'}>
          <button type="button" class={[css.lnk, css.src]} onClick={() => props.dots.setLevel('sub')}>{sideTitle()} ›</button>
        </Show>
      </Show>
    </MainScroll>
  </>} pane={<Show when={!empty()}>
    <Switch>
      <Match when={isAction() || kind() === 'auto'}>
        <PaneHead back="確認" onBack={toMain} path={['確認', source()].filter(Boolean)} title={sideTitle()} />
        <PaneScroll>
          <Show when={isAction()} fallback={<RunHistory dots={props.dots} id={id()} />}><ActionSide query={query} dots={props.dots} /></Show>
        </PaneScroll>
      </Match>
    </Switch>
  </Show>} />;
}
