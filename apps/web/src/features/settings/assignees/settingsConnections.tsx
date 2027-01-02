import { createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';

import { api, ApiError, message } from '../../../platform';
import { ComboBox } from '../../../shell/ComboBox';
import { action, createLiveRefresh } from '../../operations/async';
import { command, confirmed, media, sourceUrl, uncertain } from '../../apps/opportunities/business';
import type { Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { MainHead, MainScroll } from '../../operations/Frame';
import { workspaceUrl, type Catalog, type Workspace } from '../../apps/sns/generation';
import { mediaLabels, scopeFor, type Account, type Platform } from '../../apps/sns/media';
import { Confirm, Facts, Labeled, Section, Select, toneClass } from '../../operations/parts';
import { AccountForm, AccountPane, channelId, ProjectLink, type LinkProps } from './settingsAccount';
import { ApplicationRules } from './settingsApplication';
import { accountName, accountState, connectionPath, connectionsPath, connectionState, isPlatform, placeholder, serviceName, workspaceState, type Connection, type LinkState } from './settingsLinks';
import { Note, SettingsPane, when } from '../../operations/settingsShared';
import { ActionState, ReadState } from '../../operations/shared';
import { createKept } from './kept';

const returned: Record<string, string> = {
  connected: 'ログインの結果を保存しました。', denied: 'ログイン画面で許可されませんでした。', login: 'AoiTalkにログインし直してから、もう一度お試しください。',
  invalid: 'ログイン画面からの戻り先を確認できませんでした。もう一度お試しください。', stale: 'ログインの結果が使用済みか、アカウントの設定が変わっていました。もう一度お試しください。',
  unconfirmed: 'ログインの結果を確認できませんでした。アカウントを開いて状態を確認してください。',
};
const generation = '画像・動画の生成';
const spaceName = (props: LinkProps, row: Workspace) => row.project_id && props.links.projects.data() ? props.links.projectName(row.project_id) : row.external_workspace_id;

export function ConnectionsMain(props: LinkProps & { shown: string | undefined }) {
  const [note, setNote] = createSignal('');
  const [old, setOld] = createSignal(false);
  onSettled(() => {
    try {
      const code = sessionStorage.getItem('aoitalk-media-result-v2');
      sessionStorage.removeItem('aoitalk-media-result-v2');
      if (code && Object.hasOwn(returned, code)) setNote(returned[code]!);
    } catch { /* 保存領域が使えない時は、アカウントの状態だけで確かめる。 */ }
  });
  const links = () => props.links;
  createLiveRefresh(() => props.screen.online, () => { if (!links().busy()) links().reload(); }, 60_000);
  const Line = (row: { id: string; name: string; service: string; state: LinkState }) => <div class={[css.li, css.c5]} aria-current={props.shown === row.id ? 'true' : undefined}>
    <button type="button" class={css.nm} onClick={() => props.go('connections', row.id)}>{row.name} ›</button><span>{row.service}</span><span class={toneClass(row.state[1])}>{row.state[0]}</span></div>;
  const used = createMemo(() => links().spaces().filter(row => row.status !== 'unavailable'));
  const unused = createMemo(() => links().spaces().filter(row => row.status === 'unavailable'));
  return <>
    <MainHead back="項目の一覧" onBack={() => props.go()} title="外部連携"
      action={<button type="button" class={css.btn} disabled={!props.screen.online} onClick={() => props.go('connections', 'new')}>追加</button>} />
    <MainScroll>
      <Show when={note()}><p class={css.none} role="status">{note()}</p></Show>
      <ReadState busy={links().busy()} error={links().error()} retry={links().reload} present={links().ready()} />
      <Show when={links().ready()}>
        <Show when={!links().plain().length && !links().mine().length && !links().spaces().length}><Note>外部連携はまだありません。</Note></Show>
        <Show when={links().plain().length}><Section title="サービス"><div class={css.tb}>
          <For each={links().plain()} keyed={row => row.id}>{row => <Line id={row().id} name={row().display_name} service={serviceName(row().provider_key)} state={connectionState(row())} />}</For></div></Section></Show>
        <Show when={links().mine().length}><Section title="SNS"><div class={css.tb}>
          <For each={[...links().mine()].sort((a, b) => +placeholder(a) - +placeholder(b))} keyed={row => row.id}>{row =>
            <Line id={row().id} name={accountName(row())} service={serviceName(row().platform)} state={accountState(row(), links().credential(row()))} />}</For></div>
          <ReadState busy={links().credentials.busy()} error={links().credentials.error()} retry={() => void links().credentials.reload()} present /></Section></Show>
        <Show when={links().spaces().length}><Section title={generation}><div class={css.tb}>
          <For each={used()} keyed={row => row.id}>{row => <Line id={row().id} name={spaceName(props, row())} service="ComfyUI Workbench" state={workspaceState(row())} />}</For>
          <Show when={old()}><For each={unused()} keyed={row => row.id}>{row => <Line id={row().id} name={spaceName(props, row())} service="ComfyUI Workbench" state={workspaceState(row())} />}</For></Show></div>
          <Show when={unused().length}><button type="button" class={css.lnk} aria-expanded={old() ? 'true' : 'false'} onClick={() => setOld(value => !value)}>{old() ? '使用終了を隠す' : '使用終了 ' + unused().length + '件'}</button></Show>
        </Section></Show>
      </Show>
    </MainScroll>
  </>;
}

/** 開いている1件。id の後ろに ~edit があれば編集。 */
export function ConnectionsPane(props: LinkProps & { shown: string | undefined }) {
  const key = () => props.shown?.replace(/~edit$/, '');
  const edit = () => !!props.shown?.endsWith('~edit');
  const plain = createMemo(() => props.links.connections.data()?.find(row => row.id === key()));
  const account = createMemo(() => props.links.mine().find(row => row.id === key()));
  const space = createMemo(() => props.links.spaces().find(row => row.id === key()));
  return <Show when={props.shown} keyed>{shown => shown === 'new' ? <NewForm {...props} /> :
    <Show when={props.links.ready()}><Show when={account()} fallback={<Show when={plain()} fallback={<Show when={space()} fallback={<SettingsPane item="connections" title="外部連携" go={props.go}><p class={css.none}>この外部連携は見つかりません。</p></SettingsPane>}>
      {row => <SpacePane {...props} row={row()} />}</Show>}>
      {row => <Show when={edit()} fallback={<ServicePane {...props} row={row()} />}><ServiceForm {...props} row={untrack(row)} /></Show>}</Show>}>
      {row => <Show when={edit()} fallback={<AccountPane {...props} account={row()} />}><AccountForm {...props} account={untrack(row)} /></Show>}</Show></Show>}</Show>;
}

const loginProblems: Record<string, string> = {
  browser_owner_mismatch: 'AoiDotsが使うブラウザは、別のユーザーのものです。', browser_unavailable: 'AoiDotsが使うブラウザを開けませんでした。',
  browser_search_in_progress: '巡回の途中です。終わってからもう一度お試しください。', login_browser_open_failed: 'AoiDotsが使うブラウザを開けませんでした。',
};
function ServicePane(props: LinkProps & { row: Connection }) {
  const state = () => connectionState(props.row);
  const work = action();
  const [asking, setAsking] = createSignal(false);
  function remove() {
    const id = props.row.id;
    function removed() { props.links.reload(); props.go('connections'); }
    void work.run(() => api(connectionPath(id), { method: 'DELETE' }), removed, reason => { setAsking(false); return message(reason); });
  }
  function login() {
    work.clear();
    void work.run(() => api('/api/marketplace/crowdworks/open-login-browser', { method: 'POST' }), () => work.setNotice('AoiTalkが動いているPCに、ログイン画面を開きました。'),
      reason => reason instanceof ApiError && Object.hasOwn(loginProblems, reason.message) ? loginProblems[reason.message]! : message(reason));
  }
  const crowdworks = () => props.row.provider_key.toLowerCase() === 'crowdworks';
  return <SettingsPane item="connections" path={serviceName(props.row.provider_key)} title={props.row.display_name} go={props.go}>
    <Facts rows={[
      ['状態', <span class={toneClass(state()[1])}>{state()[0]}</span>],
      ['サービス', serviceName(props.row.provider_key)],
      ['アカウント', props.row.remote_account_ref === 'browser-session' ? 'ブラウザのログイン' : props.row.remote_account_ref ?? ''],
      ['プロジェクト', <ProjectLink {...props} project={props.row.project_id} />],
      ['最終更新', when(props.row.updated_at)],
    ]} />
    <div class={css.opts}><button type="button" class={css.btn} disabled={!props.screen.online || !props.row.version} onClick={() => props.go('connections', props.row.id + '~edit')}>編集</button>
      <Show when={crowdworks()}><button type="button" class={css.btn} disabled={!props.screen.online || work.busy()} onClick={login}>CrowdWorksの画面でログイン</button></Show>
      <button type="button" class={[css.btn, css.dn]} disabled={!props.screen.online || work.busy()} onClick={() => { work.clear(); setAsking(true); }}>削除</button></div>
    <Show when={asking()}><Confirm text="この外部連携を削除しますか？" yes="削除" busy={work.busy()} cancel={() => setAsking(false)} run={remove} /></Show>
    <ActionState state={work} />
    <Show when={crowdworks()}>
      <ApplicationRules {...props} connection={props.row} />
    </Show>
  </SettingsPane>;
}

function Buttons(props: { work: ReturnType<typeof action>; ok: boolean; label: string; cancel: () => void }) {
  return <><ActionState state={props.work} /><div class={css.opts}>
    <button type="button" class={css.btn} disabled={props.work.busy()} onClick={() => props.cancel()}>キャンセル</button>
    <button type="submit" class={css.go} disabled={!props.ok || props.work.busy()}>{props.work.busy() ? '保存中…' : props.label}</button></div></>;
}
const unknown = (reason: unknown) => uncertain(reason) ? '保存できたか確認できません。一覧を更新して確認してください。' : reason instanceof ApiError ? reason.message : '保存できませんでした。';

function ServiceForm(props: LinkProps & { row: Connection }) {
  const base = untrack(() => props.row);
  const kept = createKept(() => props.screen, () => 'connection:' + base.id, () => ({ name: base.display_name, ref: base.remote_account_ref ?? '' }), () => [base.display_name, base.remote_account_ref, base.version]);
  const [name, setName] = kept.field('name'), [ref, setRef] = kept.field('ref');
  const work = action(), send = command();
  const dirty = () => name() !== base.display_name || ref() !== (base.remote_account_ref ?? '');
  const back = () => { kept.clear(); props.go('connections', base.id); };
  function save() {
    if (!base.version || !name().trim()) return;
    if (!dirty()) { back(); return; }
    const body = { display_name: name().trim(), remote_account_ref: ref().trim() || null, expected_version: base.version };
    function saved() { props.links.reload(); back(); }
    void work.run(kept.send(async () => confirmed(await send<Connection>(connectionPath(base.id), 'PATCH', body), base.id)), saved, unknown);
  }
  return <SettingsPane item="connections" path="編集" title="外部連携の編集" go={props.go}><form class={css.fieldset} onSubmit={e => { e.preventDefault(); save(); }}>
    <kept.Notice />
    <Labeled name="表示名"><input class={css.tin} required maxlength={255} autocomplete="off" value={name()} onInput={e => setName(e.currentTarget.value)} /></Labeled>
    <Labeled name="アカウントの識別名"><input class={css.tin} maxlength={255} spellcheck="false" autocomplete="off" value={ref()} onInput={e => setRef(e.currentTarget.value)} /></Labeled>
    <Buttons work={work} ok={props.screen.online && !!name().trim()} label="保存" cancel={back} />
  </form></SettingsPane>;
}

function SpacePane(props: LinkProps & { row: Workspace }) {
  const work = action(), send = command();
  const [asking, setAsking] = createSignal(false);
  const state = () => workspaceState(props.row);
  const off = () => props.row.status === 'unavailable';
  function check() {
    const url = workspaceUrl(props.row.id) + '/catalog?kind=image';
    void work.run(() => api<Catalog[]>(url), rows => work.setNotice('接続できました。使えるモデルは' + (Array.isArray(rows) ? rows.length : 0) + '件です。'));
  }
  function retire() {
    const id = props.row.id, expected_config_hash = props.row.config_hash;
    function retired() { setAsking(false); props.links.reload(); }
    void work.run(async () => {
      const value = await send<Workspace>(workspaceUrl(id) + '/retire', 'POST', { expected_config_hash } satisfies Schema['GenerationWorkspaceRetireRequest']);
      if (value?.id !== id || value.status !== 'unavailable') throw new ApiError(502, '保存結果を確認できませんでした。');
    }, retired);
  }
  return <SettingsPane item="connections" path={generation} title={'ComfyUI Workbench · ' + spaceName(props, props.row)} go={props.go}>
    <Facts rows={[
      ['状態', <span class={toneClass(state()[1])}>{state()[0]}</span>], ['サービス', generation], ['接続先', props.row.base_url], ['ワークスペース', props.row.external_workspace_id],
      ['制作先のプロジェクト', props.row.external_project_id ?? ''], ['プロジェクト', <ProjectLink {...props} project={props.row.project_id} />], ['登録', when(props.row.created_at)],
    ]} />
    <Show when={!off()}><div class={css.opts}>
      <button type="button" class={css.btn} disabled={work.busy() || !props.screen.online} onClick={check}>接続を検証</button>
      <button type="button" class={[css.btn, css.dn]} disabled={work.busy() || !props.screen.online} onClick={() => { work.clear(); setAsking(true); }}>使用をやめる</button></div></Show>
    <Show when={asking()}><Confirm text="新しい生成では使わなくなります。過去の結果は残ります。" yes="使用をやめる" busy={work.busy()} cancel={() => setAsking(false)} run={retire} /></Show>
    <ActionState state={work} />
  </SettingsPane>;
}

const services = [['crowdworks', 'CrowdWorks'], ...Object.entries(mediaLabels), ['generation', generation]] as [string, string][];
const origin = (raw: string) => { const url = sourceUrl(raw); return url && /^https?:\/\/[^/?#\s\\]+\/?$/iu.test(raw) ? new URL(url).origin : undefined; };

function NewForm(props: LinkProps) {
  const kept = createKept(() => props.screen, () => 'connection:new', () => ({ service: 'crowdworks', values: {} as Record<string, string> }));
  const [service, setService] = kept.field('service');
  const values = () => kept.value().values;
  const choose = (key: string, value: string) => kept.set(old => ({ ...old, values: { ...old.values, [key]: value } }));
  const work = action(), send = command();
  const get = (key: string) => values()[key] ?? '';
  const sns = () => isPlatform(service());
  const gen = () => service() === 'generation';
  const people = createMemo(() => (props.links.people.data() ?? []).filter(row => row.owner_user_id === props.screen.user?.id && row.state !== 'archived' && row.project_id));
  const text = (key: string, name: string, extra: { required?: boolean; maxlength?: number; type?: string; placeholder?: string } = {}) => <Labeled name={name}>
    <input class={css.tin} autocomplete="off" spellcheck="false" {...extra} value={get(key)} onInput={e => choose(key, e.currentTarget.value)} /></Labeled>;
  function save() {
    const name = get('name').trim(), ref = get('ref').trim();
    async function submit(): Promise<string> {
      if (gen()) {
        const base_url = origin(ref), external_workspace_id = get('workspace').trim(), external_project_id = get('external').trim() || null;
        if (!base_url) throw new ApiError(422, '接続先は、http:// か https:// から始まるホスト名とポートだけを入力してください。');
        if (!/^wsp_[A-Za-z0-9_-]{8,160}$/u.test(external_workspace_id)) throw new ApiError(422, 'ワークスペース IDは、wsp_ から始まる値を入力してください。');
        if (external_project_id && !/^prj_[A-Za-z0-9_-]{8,160}$/u.test(external_project_id)) throw new ApiError(422, 'プロジェクト IDは、prj_ から始まる値を入力してください。');
        if (!get('project')) throw new ApiError(422, 'プロジェクトを選んでください。');
        return confirmed(await send<Workspace>(media + '/generation-workspaces', 'POST', { provider: 'comfyui_workbench', status: 'configured', project_id: get('project'), base_url, external_workspace_id, external_project_id } satisfies Schema['GenerationWorkspaceCreateRequest'])).id;
      }
      if (sns()) {
        const person = people().find(row => row.id === get('person'));
        if (!person) throw new ApiError(422, 'チャンネルを選んでください。');
        const scope = scopeFor(person), url = get('url').trim(), account_ref = service() === 'x' ? '@' + ref.replace(/^@/u, '') : ref;
        if (service() === 'x' && !/^@[A-Za-z0-9_]{1,15}$/u.test(account_ref)) throw new ApiError(422, 'Xのユーザー名を入力してください。');
        if (service() === 'youtube' && !channelId(ref)) throw new ApiError(422, 'UCから始まる24文字のチャンネル IDを入力してください。');
        if (url && !sourceUrl(url)) throw new ApiError(422, '公開プロフィールのURLを確認してください。');
        const row = confirmed(await send<Account>(media + '/platform-accounts', 'POST', { platform: service() as Platform, account_ref, display_name: name, account_type: 'profile', status: 'active',
          persona_id: scope.person, project_id: scope.project, remote_url: sourceUrl(url) ?? null, connection_id: null } satisfies Schema['PlatformAccountCreateRequest']));
        if (row.account_ref !== account_ref || row.persona_id !== scope.person) throw new ApiError(502, '保存結果を確認できませんでした。');
        return row.id;
      }
      return confirmed(await send<Connection>(connectionsPath, 'POST', { provider_key: service(), display_name: name, remote_account_ref: ref || null, project_id: get('project') || null })).id;
    }
    function added(id: string) { kept.clear(); props.links.reload(); props.go('connections', id); }
    void work.run(kept.send(submit), added, unknown);
  }
  return <SettingsPane item="connections" path="追加" title="外部連携の追加" go={props.go}><form class={css.fieldset} onSubmit={e => { e.preventDefault(); if (!work.busy() && props.screen.online) save(); }}>
    <kept.Notice />
    <Labeled name="サービス"><Select label="サービス" value={service()} options={services} disabled={work.busy()} change={value => { work.clear(); setService(value); }} /></Labeled>
    <Show when={!gen()}>{text('name', '表示名', { required: true, maxlength: 255 })}</Show>
    <Show when={gen()} fallback={text('ref', service() === 'youtube' ? 'チャンネル ID' : 'アカウントの識別名', { required: untrack(sns), maxlength: 255 })}>
      {text('ref', '接続先URL', { required: true, maxlength: 2000 })}
      <div class={css.two}>{text('workspace', 'ワークスペース ID', { required: true, placeholder: 'wsp_…' })}{text('external', '制作先のプロジェクト ID（任意）', { placeholder: 'prj_…' })}</div>
    </Show>
    <Show when={sns()} fallback={<>
      <ReadState busy={props.links.projects.busy()} error={props.links.projects.error()} retry={() => void props.links.projects.reload()} present={!!props.links.projects.data()} />
      <Labeled name="プロジェクト"><ComboBox label="プロジェクト" value={get('project')} change={value => choose('project', value)} placeholder="選択"
        options={[...gen() ? [] : [{ value: '', label: '個人' }], ...(props.links.projects.data()?.projects ?? []).map(row => ({ value: row.id, label: row.name }))]} /></Labeled></>}>
      {text('url', '公開プロフィールのURL（任意）', { type: 'url' })}
      <ReadState busy={props.links.people.busy()} error={props.links.people.error()} retry={() => void props.links.people.reload()} present={!!props.links.people.data()} />
      <Labeled name="チャンネル"><Select label="チャンネル" value={get('person')} change={value => choose('person', value)}
        options={[['', '選択'], ...people().map(row => [row.id, row.current_revision.display_name] as const)]} /></Labeled>
    </Show>
    <Buttons work={work} ok={props.screen.online} label="追加" cancel={() => { kept.clear(); props.go('connections'); }} />
  </form></SettingsPane>;
}
