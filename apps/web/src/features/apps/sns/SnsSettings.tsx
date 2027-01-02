import { createMemo, createSignal, For, Show } from 'solid-js';

import { ApiError, type ScreenProps } from '../../../platform';
import { action, createGuard, createQuery, createTabGuard } from '../../operations/async';
import { command, media, mediaItem, sourceUrl } from '../opportunities/business';
import { date, segment, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { recipeInScope, recipeKinds, workspaceInScope, type Recipe, type Workspace } from './generation';
import { RecipeForm, SelectList } from './GenerationSettings';
import {
  belongs, digest, mediaLabels, scopeFor, updateCharacter,
  type Person, type PersonVersion, type Platform, type Portfolio, type Scope,
} from './media';
import { Chip, Confirm, Labeled } from '../../operations/parts';
import { ActionState, ReadState } from '../../operations/shared';
import { portfolioPath, type Channel } from './sns';
import form from './sns.module.css';

export type Setting = { screen: ScreenProps; scope: Scope; person: Person; refresh: () => void };
type Patch = Partial<Schema['MediaCharacterPatchRequest']>;

const fields = [
  ['display_name', '表示名', 'line'], ['summary', '概要', 'text'], ['audience', '対象読者', 'text'], ['positioning', '位置付け', 'text'],
  ['voice', '語り口', 'text'], ['creative_direction', '表現方針', 'text'], ['content_pillars', '主要テーマ', 'list'],
  ['allowed_subjects', '取り上げる話題', 'list'], ['prohibited_subjects', '扱わない話題', 'list'],
  ['disclosure_policy', 'AI利用などの開示方針', 'text'], ['ip_policy', '権利の扱い', 'text'], ['sensitive_policy', '慎重に扱う情報', 'text'],
  ['locale', '言語と地域', 'line'], ['timezone', 'タイムゾーン', 'line'], ['kpi_objectives', '指標と目標', 'list'],
] as const;
const lists = ['content_pillars', 'allowed_subjects', 'prohibited_subjects', 'kpi_objectives'] as const;

/** プロフィール。直す時は、読み込んだ版に対する変更だけを送る。 */
export function Profile(props: Setting) {
  const [base, setBase] = createSignal<PersonVersion>();
  const [edit, setEdit] = createSignal<Patch>({});
  const [history, setHistory] = createSignal(false);
  const changes = action();
  const send = command();
  const dirty = createMemo(() => Object.keys(edit()).length > 0);
  createGuard(() => props.screen, dirty, changes.busy);
  const value = createMemo(() => ({ ...(base() ?? props.person.current_revision), ...edit() }));
  function apply(next: Patch) {
    changes.clear();
    if (!base()) setBase(props.person.current_revision);
    setEdit(previous => ({ ...previous, ...next }));
  }
  function toggle(platform: Platform) {
    const current = value().platforms ?? [];
    apply({ platforms: current.includes(platform) ? current.filter(name => name !== platform) : [...current, platform] });
  }
  function save() {
    const version = base();
    if (!props.screen.online || !version || !dirty() || changes.busy()) return;
    if (version.id !== props.scope.revision) { changes.setError('別の画面でプロフィールが新しくなりました。'); return; }
    const patch = { ...edit() };
    for (const key of lists) if (patch[key]) patch[key] = patch[key].map(row => row.trim()).filter(Boolean);
    const body = updateCharacter(version, patch);
    function saved(result: Person) {
      const next = scopeFor(result);
      if (next.owner !== props.scope.owner || next.person !== props.scope.person || next.project !== props.scope.project)
        throw new ApiError(409, '保存したプロフィールのチャンネルが一致しません。');
      setBase(undefined); setEdit({});
      changes.setNotice('保存しました。');
      props.refresh();
    }
    function request() { return send<Person>(mediaItem('characters', props.scope.person), 'PATCH', body); }
    void changes.run(request, saved);
  }
  const text = (key: (typeof fields)[number][0]) => { const row = value()[key]; return Array.isArray(row) ? row.join('\n') : row ?? ''; };
  return <form class={css.form} style={{ gap: '14px' }} onSubmit={e => { e.preventDefault(); save(); }}>
    <fieldset class={css.fieldset} disabled={changes.busy() || !props.screen.online}>
      <For each={fields}>{([key, title, kind]) => <Labeled name={title}>
        <Show when={kind === 'line'} fallback={<textarea class={css.tin} name={key} rows={kind === 'list' ? 3 : 2} value={text(key)}
          onInput={e => apply({ [key]: kind === 'list' ? e.currentTarget.value.split('\n') : e.currentTarget.value })} />}>
          <input class={css.tin} name={key} maxlength={key === 'display_name' ? 120 : 64} required={key === 'display_name'} value={text(key)}
            onInput={e => apply({ [key]: e.currentTarget.value })} />
        </Show>
      </Labeled>}</For>
      <div class={css.fl}><b>投稿先</b><div class={css.chips} role="group" aria-label="投稿先">
        <For each={Object.keys(mediaLabels) as Platform[]}>{key => <Chip on={value().platforms?.includes(key) ?? false} click={() => toggle(key)}>{mediaLabels[key]}</Chip>}</For>
      </div></div>
      <ActionState state={changes} />
      <div class={css.opts}>
        <button type="submit" class={css.go} disabled={!dirty() || !value().display_name?.trim()}>保存</button>
        <Show when={dirty()}><button type="button" class={css.btn} onClick={() => { setBase(undefined); setEdit({}); changes.clear(); }}>元に戻す</button></Show>
        <button type="button" class={css.btn} aria-expanded={history() ? 'true' : 'false'} onClick={() => setHistory(open => !open)}>変更履歴</button>
      </div>
    </fieldset>
    <Show when={history()}><div>
      <For each={props.person.revisions}>{row => <div class={css.item}><b>第{row.version}版 · {row.display_name}</b><p>{date(row.created_at)}</p>
        <Show when={row.summary}><p>{row.summary}</p></Show></div>}</For>
      <Show when={props.person.revision_history_truncated}><p class={css.dimt}>一部の履歴のみ</p></Show>
    </div></Show>
  </form>;
}

/** 制作条件。画像と動画を作る時のひな形で、直すと新しい版になる。 */
export function Rules(props: Setting) {
  const guard = createTabGuard(() => props.screen);
  const [open, setOpen] = createSignal<string>();
  const [workspaceId, setWorkspace] = createSignal('');
  const [notice, setNotice] = createSignal('');
  const project = () => segment(props.scope.project);
  const records = createQuery<Recipe[]>(() => media + '/creative-recipes?persona_id=' + segment(props.scope.person) + '&project_id=' + project() + '&limit=100');
  const list = createQuery<Workspace[]>(() => media + '/generation-workspaces?project_id=' + project() + '&limit=100');
  const recipes = createMemo(() => records.data()?.filter(row => recipeInScope(row, props.scope)) ?? []);
  const workspaces = createMemo(() => list.data()?.filter(row => workspaceInScope(row, props.scope) && row.status !== 'unavailable') ?? []);
  const workspace = createMemo(() => workspaces().find(row => row.id === workspaceId()) ?? workspaces()[0]);
  const recipe = () => recipes().find(row => row.id === open());
  function choose(id?: string) { if (guard.allowed()) { setNotice(''); setOpen(id); } }
  return <div class={form.tool}>
    <ReadState busy={records.busy()} error={records.error()} retry={() => void records.reload()} present={!!records.data()} />
    <Show when={notice()}><p class={form.notice} role="status">{notice()}</p></Show>
    <Show when={open() !== undefined} fallback={<>
      <Show when={records.data()}><div class={css.tb}>
        <For each={recipes()} keyed={row => row.id} fallback={<p class={css.dimt}>制作条件はまだありません。</p>}>{row =>
          <button type="button" class={[css.li, css.c5]} onClick={() => choose(row().id)}>
            <b>{row().name || '名前なし'}</b><span>{recipeKinds[row().current_revision.recipe_type]}</span><span>第{row().current_revision.version}版</span></button>}</For>
      </div></Show>
      <div class={css.opts}><button type="button" class={css.go} disabled={!props.screen.online} onClick={() => choose('')}>制作条件を追加</button></div>
    </>}>
      <Show when={workspaces().length > 1}><SelectList entries={workspaces()} value={workspace()?.id ?? ''} select={setWorkspace} name="workspace_id"
        label="候補を調べる制作先" title={row => row.external_workspace_id} busy={list.busy()} refresh={() => void list.reload()} /></Show>
      <Show when={'form-' + open()} keyed>{_open =>
        <RecipeForm screen={guard.screen()} scope={props.scope} workspace={workspace()} prior={recipe()} close={() => choose(undefined)}
          receipt={() => { setOpen(undefined); setNotice('制作条件を保存しました。'); void records.reload(); }} />}</Show>
    </Show>
  </div>;
}

type Kind = Schema['PersonaResourceCreateRequest']['resource_kind'];
const kinds: Record<Schema['PersonaResourceResponse']['resource_kind'], string> = {
  reference: '参考資料', posting_rule: '発信ルール', ip_rights_rule: '権利のルール', reference_image: '参考画像', topic_source: '調査元', supporting_document: '補足文書',
  profile: 'プロフィール', asset: '素材', persona_bible: '人物の設定', character_bible: '登場人物の設定', world_bible: '世界の設定', visual_style_reference: '画風の見本',
  platform_rule: '媒体のルール', sensitive_rule: '慎重に扱う情報', forbidden_content_rule: '禁止事項', monetization_rule: '収益のルール', kpi_definition: '指標の定義',
  experiment_policy: '実験の方針', idea_bank: '企画の候補', high_performing_content: '反応の良い投稿',
};
const offered: Kind[] = ['reference', 'posting_rule', 'ip_rights_rule', 'reference_image', 'topic_source', 'supporting_document'];

export function References(props: Setting) {
  const url = createMemo(() => mediaItem('personas', props.scope.person) + '/resources');
  const data = createQuery<Schema['PersonaResourceResponse'][]>(url);
  const [kind, setKind] = createSignal<Kind>('reference');
  const [name, setName] = createSignal('');
  const [link, setLink] = createSignal('');
  const send = command();
  const changes = action();
  createGuard(() => props.screen, () => !!(name().trim() || link().trim()), changes.busy);
  const rows = () => data.data()?.filter(row => belongs(row, props.scope) && row.persona_id === props.scope.person) ?? [];
  function register() {
    const href = sourceUrl(link());
    if (!props.screen.online || changes.busy()) return;
    if (!href) { changes.setError('出典のURLを確認してください。'); return; }
    const input: Schema['PersonaResourceCreateRequest'] = { resource_kind: kind(), label: name().trim() || null, provenance: { type: 'url', url: href } };
    function request() { return send<Schema['PersonaResourceResponse']>(url(), 'POST', input); }
    function done(row: Awaited<ReturnType<typeof request>>) {
      if (!belongs(row, props.scope) || row.persona_id !== props.scope.person) throw new ApiError(409, '資料のチャンネルが一致しません。');
      setName(''); setLink('');
      changes.setNotice('資料を追加しました。');
      void data.reload();
    }
    void changes.run(request, done);
  }
  return <>
    <ReadState busy={data.busy()} error={data.error()} retry={() => void data.reload()} present={!!data.data()} />
    <Show when={data.data()}><div>
      <For each={rows()} keyed={row => row.id} fallback={<p class={css.dimt}>登録した資料はありません。</p>}>{row => <div class={css.item}>
        <b>{row().label || kinds[row().resource_kind]}</b><p>{kinds[row().resource_kind] ?? row().resource_kind} · {date(row().created_at)}</p>
        <Show when={row().provenance.type === 'url' && sourceUrl((row().provenance as { url?: string }).url)}>{href =>
          <a class={css.lnk} href={href()} target="_blank" rel="noopener noreferrer">{href()}</a>}</Show>
      </div>}</For>
    </div></Show>
    <form onSubmit={e => { e.preventDefault(); register(); }}>
      <fieldset class={css.fieldset} disabled={!props.screen.online || changes.busy()}>
        <Labeled name="種類"><select name="resource_kind" value={kind()} onChange={e => setKind(e.currentTarget.value as Kind)}>
          <For each={offered}>{key => <option value={key}>{kinds[key]}</option>}</For></select></Labeled>
        <Labeled name="資料名"><input class={css.tin} name="reference_name" value={name()} onInput={e => setName(e.currentTarget.value)} /></Labeled>
        <Labeled name="出典のURL"><input class={css.tin} name="reference_url" type="url" required value={link()} onInput={e => setLink(e.currentTarget.value)} /></Labeled>
        <ActionState state={changes} />
        <div class={css.opts}><button type="submit" class={css.go} disabled={!link().trim()}>資料を追加</button></div>
      </fieldset>
    </form>
  </>;
}

/** 保存してある構成から、最初のチャンネルを用意する。 */
export function Setup(props: { screen: ScreenProps; portfolio: Portfolio; people: Channel[]; refresh: () => void }) {
  const [asking, setAsking] = createSignal(false);
  const definition = createQuery<Schema['BrandPortfolioDefinitionResponse']>(() => portfolioPath + '/definition');
  const locked = createMemo(() => !props.screen.online || props.screen.user?.id !== props.portfolio.owner_user_id ||
    props.portfolio.status === 'ready' || !digest(props.portfolio.source.sha256) ||
    props.portfolio.source.sha256 !== definition.data()?.source.sha256 ||
    props.people.some(row => row.owner_user_id !== props.portfolio.owner_user_id && row.state !== 'archived' &&
      row.parent_brand_ref?.startsWith('sns-v6:') && row.current_revision.research_policy?.source_sha256 === props.portfolio.source.sha256));
  const updates = action();
  const send = command();
  function setup() {
    if (locked() || updates.busy()) return;
    const owner = props.portfolio.owner_user_id, sha = props.portfolio.source.sha256;
    const body: Schema['BrandPortfolioSetupRequest'] = { expected_owner_user_id: owner, expected_source_sha256: sha, project_bindings: {} };
    function request() { return send<Portfolio>(portfolioPath + '/setup', 'POST', body); }
    function done(value: Awaited<ReturnType<typeof request>>) {
      if (value.owner_user_id !== owner || value.source.sha256 !== sha || value.status !== 'ready') throw new ApiError(409, '保存した構成を確認できません。');
      props.refresh();
    }
    void updates.run(request, done);
  }
  return <>
    <ReadState busy={definition.busy()} error={definition.error()} retry={() => void definition.reload()} present={!!definition.data()} />
    <Show when={definition.data()}>{config => <>
      <p class={css.dimt}>元の資料 {config().source.filename}</p>
      <div class={css.tb}><For each={config().brands}>{brand => <div class={css.li}>
        <b>{brand.display_name}</b><span>{brand.channels.map(row => row.platform).join(' · ')}</span><Show when={brand.target}><p>{brand.target}</p></Show></div>}</For></div>
      <Show when={locked()}><p class={css.wt}>所有者、元の資料、保存済みの構成が一致しないため、まだ用意できません。</p></Show>
      <ActionState state={updates} />
      <Show when={asking()} fallback={<div class={css.opts}><button type="button" class={css.go} disabled={locked() || updates.busy()} onClick={() => setAsking(true)}>チャンネルを用意</button></div>}>
        <Confirm safe text="この構成で、チャンネルとプロジェクトを作りますか？" yes="作成" busy={updates.busy()} run={setup} cancel={() => setAsking(false)} />
      </Show>
    </>}</Show>
  </>;
}
