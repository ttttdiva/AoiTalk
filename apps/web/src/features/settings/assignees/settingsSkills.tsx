import { createMemo, createSignal, For, Show, untrack } from 'solid-js';

import { api, json } from '../../../platform';
import { moveNavigationFocus } from '../../../shell/navigationFocus';
import { action } from '../../operations/async';
import { segment, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { MainHead, MainScroll, PaneHead, PaneScroll } from '../../operations/Frame';
import { Confirm, Facts, Labeled, Prose, Section, Select, Toggle } from '../../operations/parts';
import { adminOnly, items, Note, SettingsPane, StoreState, when, type ItemProps } from '../../operations/settingsShared';
import { createSaved } from '../../operations/settingsStore';
import { ActionState } from '../../operations/shared';
import { createKept } from './kept';

export type Skill = Schema['CardSkillOut'];
type Skills = Schema['CardSkillsOut'];
export type SkillStore = ReturnType<typeof createSkills>;
export interface SkillProps extends ItemProps { skills: SkillStore }

const path = '/api/aoidots/skills';
const one = (id: string) => path + '/' + segment(id);
export const createSkills = (on: () => boolean) => createSaved<Skills>(() => on() ? path : undefined);

export function skillSummary(data: Skills | undefined) {
  if (!data) return '';
  if (!data.learning) return '学習を停止中';
  const off = data.skills.filter(skill => !skill.enabled).length;
  return data.skills.length ? '使用中' + (data.skills.length - off) + (off ? ' · 停止中' + off : '') : 'まだありません';
}

function setEnabled(store: SkillStore, skill: Skill, enabled: boolean) {
  store.change(now => ({ ...now, skills: now.skills.map(row => row.id === skill.id ? { ...row, enabled, off_reason: null } : row) }),
    async (_, next) => { await api<Skill>(one(skill.id), json('PATCH', { enabled: next.skills.find(row => row.id === skill.id)!.enabled })); },
    undefined, { label: skill.name, display: enabled ? '有効' : '無効' });
}

const rate = (skill: Skill) => Math.round(skill.helped / skill.given * 100) + '%';

/** 更新順は、サーバーが返す順（使用中を先に、新しい更新から）のまま。 */
const orders = [['updated', '更新順'], ['given', '利用順'], ['name', '名前順']] as const;
type Order = typeof orders[number][0];
const plain = (text: string) => text.normalize('NFKC').toLowerCase();
function arrange(skills: readonly Skill[], query: string, order: Order) {
  const words = plain(query).split(/\s+/u).filter(Boolean);
  const rows = skills.filter(skill => {
    const text = plain([skill.name, skill.occasion, skill.steps].join('\n'));
    return words.every(word => text.includes(word));
  });
  if (order === 'given') rows.sort((a, b) => b.given - a.given);
  if (order === 'name') rows.sort((a, b) => a.name.localeCompare(b.name, 'ja'));
  return rows;
}

export function SkillsMain(props: SkillProps & { shown: string | undefined }) {
  const [query, setQuery] = createSignal('');
  const [order, setOrder] = createSignal<Order>('updated');
  const rows = createMemo(() => arrange(props.skills.data()?.skills ?? [], query(), order()));
  const locked = () => !props.screen.online || !props.skills.data()?.can_update;
  return <>
    <MainHead back="項目の一覧" onBack={() => props.go()} title={items.skills} action={<Show when={props.skills.data()}>{data =>
      <div class={css.opts}><span class={css.dimt}>学習</span><Toggle on={data().learning} label="学習" disabled={locked()}
        change={learning => props.skills.change(now => ({ ...now, learning }), (_, next) => api<Skills>(path, json('PATCH', { learning: next.learning })), undefined, { label: '学習', display: learning ? 'オン' : 'オフ' })} /></div>}</Show>} />
    <Show when={(props.skills.data()?.skills.length ?? 0) > 1}><div class={css.look}><div class={[css.col, css.opts]}>
      <input type="search" class={css.tin} name="skill_search" placeholder="検索" aria-label="スキルを検索" autocomplete="off" value={query()} onInput={e => setQuery(e.currentTarget.value)} />
      <Select<Order> label="並び順" value={order()} options={orders} change={value => { setOrder(value); }} />
    </div></div></Show>
    <MainScroll>
      <StoreState store={props.skills} />
      <Show when={props.skills.data()}>{data => <>
        <Show when={!data().can_update}><Note>{adminOnly}</Note></Show>
        <div class={css.tb} onKeyDown={event => {
          if (event.target.closest('.' + css.nm)) moveNavigationFocus(event, [...event.currentTarget.querySelectorAll<HTMLElement>('.' + css.nm)]);
        }}>
          <For each={rows()} keyed={skill => skill.id} fallback={<p class={css.dimt}>{data().skills.length ? '該当するスキルはありません。' : 'まだありません。'}</p>}>{skill =>
            <div class={[css.li, css.sk]}>
              <button type="button" class={css.nm} aria-current={props.shown === skill().id ? 'true' : undefined} onClick={() => props.go('skills', skill().id)}>{skill().name}</button>
              <Toggle on={skill().enabled} label={skill().name + 'を使う'} disabled={!props.screen.online} change={on => setEnabled(props.skills, skill(), on)} />
              <p>{skill().occasion}</p>
              <small>{skill().given ? '利用' + skill().given + '回 · 成功' + rate(skill()) : '未使用'}</small>
              <Show when={skill().off_reason}>{reason => <p class={css.wt}>停止中：{reason()}</p>}</Show>
            </div>}</For>
        </div>
        <Show when={data().removed?.length}><Section title="削除済み"><p class={css.dimt}>{data().removed!.join('、')}</p></Section></Show>
      </>}</Show>
    </MainScroll>
  </>;
}

export function SkillPane(props: SkillProps & { shown: string | undefined }) {
  const row = createMemo(() => props.skills.data()?.skills.find(skill => skill.id === props.shown));
  return <Show when={props.shown}>
    <Show when={row()?.id} keyed fallback={<SettingsPane item="skills" title={items.skills} go={props.go}>
      <Show when={props.id && props.skills.data()}><Note>このスキルは見つかりません。</Note></Show>
    </SettingsPane>}>{_id => <SkillDetail {...props} skill={row()!} />}</Show>
  </Show>;
}

type DetailProps = SkillProps & { skill: Skill };
function keepWords(props: DetailProps) {
  const id = untrack(() => props.skill.id);
  return createKept(() => props.screen, () => 'skill:' + id,
    () => ({ name: props.skill.name, occasion: props.skill.occasion, steps: props.skill.steps }));
}

function SkillDetail(props: DetailProps) {
  const kept = keepWords(props);
  // 保存していない入力があるスキルは、選び直した時に編集の続きから開く。
  const [editing, setEditing] = createSignal(untrack(kept.dirty));
  const [asking, setAsking] = createSignal(false);
  const work = action();
  let box!: HTMLDivElement;
  /** 押したボタンが消える切り替えの後、次に使う所へフォーカスを移す。ほかを操作している時は動かさない。 */
  function focus(selector: string) {
    requestAnimationFrame(() => {
      const now = document.activeElement;
      if (now && now !== document.body && !box.contains(now)) return;
      const next = box.querySelector<HTMLElement>(selector);
      next?.focus({ preventScroll: true });
      if (next instanceof HTMLTextAreaElement) next.setSelectionRange(0, 0);
    });
  }
  function edit(on: boolean) { setAsking(false); setEditing(on); focus(on ? 'textarea[name=steps]' : 'button[name=edit]'); }
  function ask(on: boolean) { setAsking(on); focus(on ? '[role=group] button' : 'button[name=delete]'); }
  function remove() {
    const { go, skills, skill } = props;
    void work.run(() => api<Skills>(one(skill.id), { method: 'DELETE' }), () => {
      go('skills');
      void skills.reload();
    });
  }
  return <div class={css.reader} ref={box}>
    <Show when={!editing()} fallback={<SkillForm {...props} kept={kept} close={() => edit(false)} />}>
      <PaneHead back={items.skills} onBack={() => props.go('skills')} title={props.skill.name} action={<Show when={!asking()}><div class={css.opts}>
        <span class={css.dimt}>使用</span>
        <Toggle on={props.skill.enabled} label="使用" disabled={!props.screen.online} change={on => setEnabled(props.skills, props.skill, on)} />
        <button type="button" name="edit" class={css.btn} disabled={!props.screen.online} onClick={() => edit(true)}>編集</button>
        <button type="button" name="delete" class={[css.btn, css.dn]} disabled={!props.screen.online} onClick={() => ask(true)}>削除</button>
      </div></Show>}>
        <ActionState state={work} />
        <Show when={asking()}><div onKeyDown={event => {
          if (event.key !== 'Escape' || event.isComposing || work.busy()) return;
          event.preventDefault();
          ask(false);
        }}>
          <Confirm text="このスキルを削除しますか？ 同じ内容は、もう作りません。" yes="削除する" busy={work.busy() || !props.screen.online} cancel={() => ask(false)} run={remove} />
        </div></Show>
      </PaneHead>
      <PaneScroll><div class={css.read}>
        <div>
          <Show when={props.skill.off_reason}>{reason => <p class={css.none}>停止中：{reason()}</p>}</Show>
          <Section title="使う場面"><p>{props.skill.occasion}</p></Section>
          <Section title="手順"><Prose text={props.skill.steps} /></Section>
        </div>
        <Facts rows={[
          ['利用回数', props.skill.given ? props.skill.given + '回' : '未使用'],
          ['成功率', props.skill.given ? rate(props.skill) + '（' + props.skill.helped + '回）' : ''],
          ['最終利用', when(props.skill.last_given_at)],
          ['書いた担当', (props.skill.model ?? '') + (props.skill.edited ? '（本人が編集）' : '')],
          ['更新日時', when(props.skill.updated_at)],
          ['元の仕事', props.skill.card_id && <button type="button" class={css.lnk} onClick={() => props.screen.navigate('work', props.skill.card_id!)}>チャットを開く ›</button>],
        ]} />
      </div></PaneScroll>
    </Show>
  </div>;
}

const stepsLimit = 2000;
function SkillForm(props: DetailProps & { kept: ReturnType<typeof keepWords>; close: () => void }) {
  const kept = untrack(() => props.kept);
  const [name, setName] = kept.field('name'), [occasion, setOccasion] = kept.field('occasion'), [steps, setSteps] = kept.field('steps');
  const work = action();
  function save() {
    if (!kept.dirty() || !props.screen.online) return;
    const { skill, skills, close } = props, words = { name: name(), occasion: occasion(), steps: steps() };
    // 読み直しまで待ち、閉じた時に直す前の文が一瞬戻らないようにする。
    void work.run(kept.send(async () => { await api<Skill>(one(skill.id), json('PATCH', words)); await skills.reload(); }), () => { kept.clear(); close(); });
  }
  return <form class={css.edit} onSubmit={e => { e.preventDefault(); save(); }} onKeyDown={e => {
    if (!(e.ctrlKey || e.metaKey) || e.altKey || e.isComposing || e.keyCode === 229 || (e.key !== 'Enter' && e.key.toLowerCase() !== 's')) return;
    e.preventDefault();
    if (!e.repeat) e.currentTarget.requestSubmit();
  }}>
    <PaneHead back={items.skills} onBack={() => props.go('skills')} title="スキルの編集" action={<div class={css.opts}>
      <button type="button" class={css.btn} disabled={work.busy()} onClick={() => { kept.clear(); props.close(); }}>キャンセル</button>
      <button type="submit" class={css.go} aria-keyshortcuts="Control+S Control+Enter" disabled={work.busy() || !props.screen.online || !kept.dirty()}>{work.busy() ? '保存中…' : '保存'}</button>
    </div>}>
      <ActionState state={work} />
    </PaneHead>
    <PaneScroll>
      <kept.Notice />
      <div class={css.two}>
        <Labeled name="名前"><input class={css.tin} name="name" required maxlength={40} autocomplete="off" value={name()} readonly={work.busy()} onInput={e => setName(e.currentTarget.value)} /></Labeled>
        <Labeled name="使う場面"><textarea class={css.tin} name="occasion" required rows={2} maxlength={200} value={occasion()} readonly={work.busy()} onInput={e => setOccasion(e.currentTarget.value)} /></Labeled>
      </div>
      <div class={css.grow}>
        <Labeled name="手順"><textarea class={css.tin} name="steps" required rows={16} maxlength={stepsLimit} value={steps()} readonly={work.busy()} onInput={e => setSteps(e.currentTarget.value)} /></Labeled>
        <small>{steps().length} / {stepsLimit}</small>
      </div>
    </PaneScroll>
  </form>;
}
