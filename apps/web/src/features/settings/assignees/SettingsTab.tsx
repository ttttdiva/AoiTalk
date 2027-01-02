import { createEffect, createMemo, For, Match, Show, Switch, untrack } from 'solid-js';

import { api, ApiError, autonomous, type ScreenProps } from '../../../platform';
import { createLiveRefresh, createQuery } from '../../operations/async';
import type { Automation, Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { Body } from '../../operations/Frame';
import { Row, type Tone } from '../../operations/parts';
import { AdvancedMain } from './settingsAdvanced';
import { AutomationMain, AutomationPane, failed } from './settingsAutomation';
import { ConnectionsMain, ConnectionsPane } from './settingsConnections';
import { createLinks, linkSummary } from './settingsLinks';
import { createModels } from './settingsModels';
import { defaultProvider, disabledModels, ModelsMain, pausedOf, providerCount, ProviderPane, ProvidersMain, UsedModelPane } from './settingsProviders';
import { createResources, firstResource, ResourcePane, resourceSummary, ResourcesMain } from './settingsResources';
import { rulesPath } from './settingsRules';
import { createNsfw, SelectionMain, SelectionPane } from './settingsSelection';
import { items, type Item } from '../../operations/settingsShared';
import { createSkills, SkillPane, SkillsMain, skillSummary } from './settingsSkills';
import { admin, createPlane } from '../../operations/settingsStore';

const withPane: readonly Item[] = ['selection', 'providers', 'models', 'skills', 'automation', 'resources', 'connections'];

export default function SettingsTab(props: { screen: ScreenProps }) {
  const auto = untrack(() => autonomous(props.screen.capabilities));
  const target = () => props.screen.route.sub;
  const manage = () => auto && admin(props.screen);
  const listed: readonly Item[] = auto ? Object.keys(items) as Item[] : ['automation', 'resources', 'connections'];
  const parts = createMemo(() => {
    const [name = '', ...rest] = (target() ?? '').split('~');
    const item = listed.find(key => key === name);
    return { item: item ?? listed[0]!, id: item && rest.length ? rest.join('~') : undefined };
  });
  const item = createMemo(() => parts().item);
  const id = createMemo(() => parts().id);
  const go = (where?: Item, key?: string) => props.screen.navigate('settings', 'assignees', key ? where + '~' + key : where);
  const level = () => {
    if (!target()) return 'list';
    if ((item() === 'providers' || item() === 'models') && !manage()) return 'main';
    return id() && withPane.includes(item()) ? 'sub' : 'main';
  };

  let root!: HTMLElement;
  let origin: HTMLElement | undefined;
  createEffect(target, (now, before) => {
    if (now === before) return;
    const frame = requestAnimationFrame(() => {
      const list = root.querySelector<HTMLElement>('.' + css.list);
      if (!now) list?.querySelector<HTMLElement>('[aria-current]')?.focus();
      else if (level() === 'main' && origin?.offsetWidth && before?.includes('~')) origin.focus();
      else {
        const side = level() === 'sub' ? css.pane : css.main;
        const region = root.querySelector<HTMLElement>('.' + side);
        if (region?.offsetWidth) { region.tabIndex = -1; region.focus(); }
      }
    });
    return () => cancelAnimationFrame(frame);
  });

  const models = createModels(manage);
  const plane = createPlane(() => auto);
  const skills = createSkills(() => auto);
  const nsfw = createNsfw(() => manage() && item() === 'selection');
  const rules = createQuery<Schema['ModelPriorityListResponse']>(() => manage() && item() === 'selection' ? rulesPath : undefined);
  const list = createQuery<Automation[]>(() => '/api/automations', async (url, signal) => {
    const value = await api<{ automations: Automation[] }>(url, { signal });
    if (!Array.isArray(value?.automations)) throw new ApiError(502, '自動化の一覧を読み取れませんでした。');
    return value.automations;
  });
  createLiveRefresh(() => props.screen.online && !list.busy(), () => void list.reload(), 30_000);
  const resources = createResources(() => props.screen, () => item() === 'resources');
  const links = createLinks(() => props.screen, () => item() === 'connections');

  // 索引へ戻っても、隣に並ぶ本文を先頭のスキルへ切り替えない。
  let lastSkill: string | undefined;
  const shown = createMemo(() => {
    const key = id();
    switch (item()) {
      case 'providers': return key ?? defaultProvider(models.data());
      case 'models': return key ?? models.data()?.model_ledger[0]?.model_id;
      case 'skills': {
        if (key) { lastSkill = key; return key; }
        const rows = skills.data()?.skills;
        return (rows?.find(skill => skill.id === lastSkill) ?? rows?.[0])?.id;
      }
      case 'automation': return key === 'new' || key === 'model' ? undefined : key?.replace(/~edit$/, '') ?? list.data()?.[0]?.id;
      case 'resources': return key ?? firstResource(resources.data());
      case 'connections': return key ?? (links.ready() ? links.plain()[0]?.id ?? links.mine()[0]?.id ?? links.spaces()[0]?.id : undefined);
      default: return key;
    }
  });
  const selected = () => shown()?.replace(/~edit$/, '');

  const status = (key: Item): readonly [string, Tone?] => {
    const team = models.data();
    switch (key) {
      case 'selection':
      case 'advanced': return [''];
      case 'providers': { if (!team || !plane.data()) return ['']; const count = providerCount(team, pausedOf(plane)); return ['有効' + count.on + ' · 無効' + count.off]; }
      case 'models': { if (!team) return ['']; const off = disabledModels(team); return [off ? '無効' + off + '件' : 'すべて有効']; }
      case 'skills': return [skillSummary(skills.data())];
      case 'automation': { const rows = list.data(); if (!rows) return ['']; const bad = rows.filter(failed).length; return [rows.length + '件' + (bad ? ' · ' + bad + '件が失敗' : ''), bad ? 'bad' : undefined]; }
      case 'resources': return [resourceSummary(resources.data())];
      case 'connections': { const text = linkSummary(links); return [text, text.includes('使えません') ? 'bad' : undefined]; }
    }
  };
  return <main class={css.app} ref={root} onKeyDown={event => {
    if (event.isComposing || event.defaultPrevented || event.key !== 'Escape' || event.target.closest('dialog, [role=combobox], input, textarea, select')) return;
    event.preventDefault();
    event.stopPropagation();
    if (level() === 'sub') go(item());
    else if (target()) go();
    else props.screen.navigate('settings');
  }} onFocusIn={event => {
    if (event.target.closest('.' + css.main) && event.target instanceof HTMLButtonElement) origin = event.target;
  }}>
    <header class={css.head}>
      <button type="button" class={css.leave} onClick={() => props.screen.navigate('settings')}>‹ 設定に戻る</button>
      <h1>{auto ? 'AoiDots' : '自動化と連携'}</h1>
      <Show when={!props.screen.online}><span class={css.live} role="status">オフライン</span></Show>
    </header>
    <Body level={level()} reader={item() === 'skills'}
    list={<div class={css.scroll} onKeyDown={event => {
      if (event.isComposing || event.defaultPrevented || !['ArrowDown', 'ArrowUp'].includes(event.key)) return;
      const rows = Array.from(event.currentTarget.querySelectorAll('button'));
      const index = rows.findIndex(row => row === event.target);
      if (index < 0) return;
      event.preventDefault();
      rows[(index + (event.key === 'ArrowDown' ? 1 : -1) + rows.length) % rows.length]?.focus();
    }}>
      <For each={listed}>{key => <Row title={items[key]} status={status(key)[0]} tone={status(key)[1]} current={item() === key} open={() => go(key)} />}</For></div>}
    main={<Switch>
      <Match when={item() === 'selection'}><SelectionMain screen={props.screen} go={go} id={id()} models={models} plane={plane} nsfw={nsfw} rules={rules} /></Match>
      <Match when={item() === 'providers'}><ProvidersMain screen={props.screen} go={go} id={id()} models={models} plane={plane} shown={selected()} /></Match>
      <Match when={item() === 'models'}><ModelsMain screen={props.screen} go={go} id={id()} models={models} plane={plane} shown={selected()} /></Match>
      <Match when={item() === 'skills'}><SkillsMain screen={props.screen} go={go} id={id()} skills={skills} shown={selected()} /></Match>
      <Match when={item() === 'automation'}><AutomationMain screen={props.screen} go={go} id={id()} list={list} shown={selected()} /></Match>
      <Match when={item() === 'resources'}><ResourcesMain screen={props.screen} go={go} id={id()} resources={resources} shown={selected()} /></Match>
      <Match when={item() === 'connections'}><ConnectionsMain screen={props.screen} go={go} id={id()} links={links} shown={selected()} /></Match>
      <Match when={item() === 'advanced'}><AdvancedMain screen={props.screen} go={go} id={id()} /></Match>
    </Switch>}
    pane={<Switch>
      <Match when={item() === 'selection'}><SelectionPane screen={props.screen} go={go} id={id()} models={models} plane={plane} nsfw={nsfw} rules={rules} /></Match>
      <Match when={item() === 'providers' && manage()}><Show when={shown()} keyed>{key => <ProviderPane screen={props.screen} go={go} id={id()} models={models} plane={plane} provider={key} />}</Show></Match>
      <Match when={item() === 'models' && manage()}><Show when={shown()} keyed>{key => <UsedModelPane screen={props.screen} go={go} id={id()} models={models} plane={plane} model={key} />}</Show></Match>
      <Match when={item() === 'skills'}><SkillPane screen={props.screen} go={go} id={id()} skills={skills} shown={shown()} /></Match>
      <Match when={item() === 'automation'}><AutomationPane screen={props.screen} go={go} id={id()} list={list} shown={shown()} /></Match>
      <Match when={item() === 'resources'}><ResourcePane screen={props.screen} go={go} id={id()} resources={resources} shown={shown()} /></Match>
      <Match when={item() === 'connections'}><ConnectionsPane screen={props.screen} go={go} id={id()} links={links} shown={shown()} /></Match>
    </Switch>} />
  </main>;
}
