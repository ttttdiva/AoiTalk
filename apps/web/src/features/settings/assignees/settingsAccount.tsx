import { createMemo, createSignal, For, Show, untrack } from 'solid-js';

import { api, ApiError, json, message } from '../../../platform';
import { action, createQuery, operationKey } from '../../operations/async';
import { command, confirmed, mediaItem, sourceUrl, uncertain } from '../../apps/opportunities/business';
import { segment, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { accountInScope, authorizationLink, mediaLabels, type Account, type Scope } from '../../apps/sns/media';
import { Confirm, Facts, Labeled, Section, Select, toneClass } from '../../operations/parts';
import { availableDevices, connected, devices } from '../../apps/sns/preparation';
import { record } from '../../operations/protocol';
import { label, previewMatches, receiptMatches, validRef, type Preview, type Request, type Save } from './settingsBinding';
import { accountState, placeholder, serviceName, type Credential, type Links } from './settingsLinks';
import { ConnectionFile } from './settingsPackage';
import { SettingsPane, when, type ItemProps } from '../../operations/settingsShared';
import { ActionState, ReadState } from '../../operations/shared';
import { RefreshOnReturn } from '../../../shell/RefreshOnReturn';
import { createKept } from './kept';

export interface LinkProps extends ItemProps { links: Links }
type AccountProps = LinkProps & { account: Account };
type Metadata = Schema['MediaOAuthMetadataResponse'];
export const channelId = (value: string) => /^UC[A-Za-z0-9_-]{22}$/u.test(value);
const pathOf = (row: Account) => mediaItem('platform-accounts', row.id);
const events: Record<Schema['MediaCredentialAuditResponse']['event_type'], string> = { add: '登録', rotate: '更新', verify: '接続を検証', disable: '認証を無効化', rekey: '暗号鍵の更新' };
const results: Record<string, readonly [string, string | undefined]> = {
  verified: ['成功', css.ok], verification_pending: ['確認中', css.wt], invalid: ['失敗', css.bd], key_unavailable: ['失敗', css.bd], disabled: ['無効', undefined], unsupported: ['未対応', undefined],
};
const blockers: Record<string, string> = {
  oauth_client_id_missing: 'ログイン用アプリのIDが登録されていません。', oauth_client_secret_missing: 'ログイン用アプリの鍵が登録されていません。',
  oauth_redirect_uri_missing: 'ログイン後の戻り先が登録されていません。', oauth_redirect_uri_invalid: 'ログイン後の戻り先の設定が正しくありません。',
  platform_account_inactive: 'このアカウントは有効になっていません。', oauth_manual_bridge_identity_only: '開いているタブで接続しているため、画面でのログインは使えません。',
};
const known = (map: Record<string, string>, key: string) => Object.hasOwn(map, key) ? map[key]! : key;

export function ProjectLink(props: LinkProps & { project: string | null | undefined }) {
  return <Show when={props.project} fallback="個人">{id => <button type="button" class={css.lnk} onClick={() => props.screen.navigate('projects', id())}>{props.links.projectName(id())} ›</button>}</Show>;
}

export function AccountPane(props: AccountProps) {
  const row = () => props.account;
  const path = () => pathOf(row());
  const official = () => row().status === 'active' && (row().platform === 'x' && !placeholder(row()) || row().platform === 'youtube' && channelId(row().account_ref));
  const saved = createQuery<Credential | null>(() => path() + '/credential');
  const oauth = createQuery<Metadata>(() => official() ? path() + '/oauth' : undefined);
  const audit = createQuery<Schema['MediaCredentialAuditResponse'][]>(() => path() + '/credential/audit');
  const work = action(), send = command();
  const scope = createMemo(() => props.links.scopeOf(row()));
  const credential = createMemo(() => { const value = saved.data(); return value && value.platform_account_id === row().id && value.owner_user_id === row().owner_user_id && value.project_id === row().project_id ? value : null; });
  const [opened, setOpened] = createSignal<'' | 'tab' | 'file'>('');
  const [asking, setAsking] = createSignal(false);
  const usable = () => { const own = scope(); return !!own && accountInScope(row(), own) && props.screen.online && !work.busy(); };
  const show = (next: '' | 'tab' | 'file') => { setOpened(opened() === next ? '' : next); };
  const state = () => saved.error() ? ['状態を取得できません', 'bad'] as const : accountState(row(), saved.data() === undefined ? undefined : credential());
  function refresh() { void saved.reload(); void oauth.reload(); void audit.reload(); props.links.reload(); }
  const ready = () => {
    const value = oauth.data();
    return !!value && value.platform_account_id === row().id && value.project_id === row().project_id && value.account_ref === row().account_ref &&
      value.account_revision === row().current_revision.version && value.platform === row().platform && value.configured && !value.blockers.length &&
      value.credential_revision === (credential()?.revision ?? 0) && saved.data() !== undefined && !saved.error();
  };
  function login() {
    const metadata = oauth.data(), account = row();
    if (!metadata || !ready() || !usable()) return;
    const body: Schema['MediaOAuthStartRequest'] = { expected_account_revision: metadata.account_revision, expected_credential_revision: metadata.credential_revision };
    const url = path() + '/oauth/start';
    void work.run(() => send<Schema['MediaOAuthStartResponse']>(url, 'POST', body), value => {
      let href: string;
      try { href = authorizationLink(account, metadata, value); sessionStorage.setItem('aoitalk-media-account-v2', account.id); } catch {
        work.setError('ログイン先を確認できませんでした。'); return;
      }
      location.assign(href);
    });
  }
  function credentialAction(kind: 'verify' | 'disable') {
    const revision = credential()?.revision, id = row().id, url = path() + '/credential/' + kind;
    if (!revision || !usable()) return;
    function checked(value: Credential) {
      setAsking(false);
      if (kind === 'verify') {
        if (value.status === 'verified') work.setNotice('接続できました。');
        else if (value.status !== 'verification_pending') work.setError('接続できませんでした。ログインし直してください。');
      }
      refresh();
    }
    void work.run(async () => {
      const value = await send<Credential>(url, 'POST', { expected_revision: revision });
      if (value?.platform_account_id !== id) throw new ApiError(409, '対象のアカウントを確認できませんでした。');
      return value;
    }, checked);
  }
  function activate() {
    const account = row(), url = path() + '/youtube-channel';
    const body: Schema['YouTubeChannelSlotUpdateRequest'] = { channel_id: account.account_ref, expected_version: account.current_revision.version, activate: true };
    void work.run(() => send<Account>(url, 'POST', body), refresh);
  }
  const abilities = () => {
    const value = credential()?.capabilities;
    return value ? ([['publish', '投稿'], ['media', '素材のアップロード'], ['analytics', '分析の取得']] as const).filter(([key]) => value[key] === 'available').map(([, name]) => name).join('、') || '確認できていません' : '';
  };
  const editable = () => ['x', 'youtube'].includes(row().platform);
  const linked = () => state()[0] === '連携中';
  const bridge = () => editable() && saved.data() === null;
  return <SettingsPane item="connections" path={serviceName(row().platform)} title={serviceName(row().platform) + ' · ' + row().current_revision.display_name} go={props.go}>
    <ReadState busy={saved.busy()} error={saved.error()} retry={() => void saved.reload()} present={saved.data() !== undefined} />
    <Facts rows={[
      ['状態', <span class={toneClass(state()[1])}>{state()[0]}</span>],
      ['サービス', serviceName(row().platform)],
      ['アカウント', placeholder(row()) ? '未登録' : row().account_ref],
      ['プロジェクト', <ProjectLink {...props} project={row().project_id} />],
      ['最終確認', when(credential()?.last_verified_at)],
      ['利用権限', abilities()],
      ['プロフィール', sourceUrl(row().remote_url) ? <a href={sourceUrl(row().remote_url)} target="_blank" rel="noopener noreferrer">公開プロフィールを開く</a> : ''],
    ]} />
    <Show when={props.links.people.data() && !scope()}><p class={css.none}>チャンネルの設定を確認できないため、変更できません。</p></Show>
    <ReadState busy={props.links.people.busy()} error={props.links.people.error()} retry={() => void props.links.people.reload()} present={!!props.links.people.data()} />
    <div class={css.opts}>
      <Show when={credential() && credential()!.status !== 'disabled'}><button type="button" class={css.btn} disabled={!usable()} onClick={() => credentialAction('verify')}>接続を検証</button></Show>
      <button type="button" class={placeholder(row()) && editable() ? css.go : css.btn} disabled={!props.screen.online} onClick={() => props.go('connections', row().id + '~edit')}>{placeholder(row()) && editable() ? 'アカウントの登録' : '編集'}</button>
      <Show when={row().platform === 'youtube' && channelId(row().account_ref) && row().status !== 'active'}><button type="button" class={css.go} disabled={!usable()} onClick={activate}>有効化</button></Show>
      <Show when={credential() && credential()!.status !== 'disabled'}><button type="button" class={[css.btn, css.dn]} disabled={!usable()} onClick={() => { work.clear(); setAsking(true); }}>認証を無効化</button></Show>
    </div>
    <Show when={asking()}><Confirm text="このアカウントの認証を無効にしますか？ 接続し直すまで使えません。" yes="無効にする" busy={!usable()} cancel={() => setAsking(false)} run={() => credentialAction('disable')} /></Show>
    <ActionState state={work} />
    <Show when={!placeholder(row()) && saved.data() !== undefined}>
      <Section title={linked() ? '再接続' : credential() ? '再ログイン' : '接続'}>
        <div class={css.opts}>
          <Show when={official()}><button type="button" class={linked() ? css.btn : css.go} disabled={!usable() || !ready()} onClick={login}>{mediaLabels[row().platform]}の画面でログイン</button></Show>
          <Show when={bridge()}><button type="button" class={css.btn} aria-expanded={opened() === 'tab' ? 'true' : 'false'} onClick={() => show('tab')}>タブで接続</button></Show>
          <button type="button" class={official() || linked() ? css.btn : css.go} aria-expanded={opened() === 'file' ? 'true' : 'false'} onClick={() => show('file')}>接続ファイル</button>
        </div>
        <Show when={official()}>
          <ReadState busy={oauth.busy()} error={oauth.error()} retry={() => void oauth.reload()} present={!!oauth.data()} />
          <For each={oauth.data()?.blockers}>{key => <p class={css.none}>{known(blockers, key)}</p>}</For>
          <Show when={!linked() && oauth.data()?.required_scopes.length}><p class={css.dimt}>ログイン画面で求める権限：{oauth.data()!.required_scopes.join('、')}</p></Show>
        </Show>
        <Show when={opened() ? scope() : undefined} keyed>{own => <div style={{ 'margin-top': '10px' }}>
          <Show when={opened() === 'tab'} fallback={<ConnectionFile screen={props.screen} scope={own} account={row()} credential={credential()} disabled={!usable()} close={() => setOpened('')} done={() => { setOpened(''); work.setNotice('接続ファイルを登録しました。'); refresh(); }} />}>
            <TabForm {...props} scope={own} close={() => setOpened('')} done={() => { setOpened(''); work.setNotice('タブと接続しました。'); refresh(); }} /></Show>
        </div>}</Show>
      </Section>
    </Show>
    <Section title="確認履歴">
      <ReadState busy={audit.busy()} error={audit.error()} retry={() => void audit.reload()} present={!!audit.data()} />
      <Show when={audit.data()}>{rows => <div class={css.tb}><For each={[...rows()].sort((a, b) => b.sequence - a.sequence)} fallback={<p class={css.dimt}>記録はありません。</p>}>{item => {
        const result = results[item.status ?? ''];
        return <div class={[css.li, css.hs]}><span>{when(item.created_at)}</span><b>{events[item.event_type]}</b><span class={result?.[1]}>{result?.[0] ?? ''}</span></div>;
      }}</For></div>}</Show>
    </Section>
  </SettingsPane>;
}

/** 開いているタブが本人のアカウントかを照合してから結び付ける。投稿はしない。 */
function TabForm(props: AccountProps & { scope: Scope; done: () => void; close: () => void }) {
  const row = () => props.account;
  const youtube = () => row().platform === 'youtube';
  const list = createQuery(() => devices, availableDevices);
  const [device, setDevice] = createSignal('');
  const [tab, setTab] = createSignal('');
  const [google, setGoogle] = createSignal('');
  const [sure, setSure] = createSignal(false);
  const [unsure, setUnsure] = createSignal(false);
  const work = action(), key = operationKey();
  const chosen = createMemo(() => list.data()?.find(item => item.id === device()));
  const pages = createQuery<{ id: string; title: string }[]>(() => connected(chosen()) ? '/api/pc-bridge/devices/' + segment(device()) + '/command' : undefined, async (url, signal) => {
    const reply = await api<Schema['BridgeReply']>(url, { ...json('POST', { channel: 'browser', action: 'tabs', params: {} }), signal });
    const rows = reply?.result?.tabs;
    const hosts = youtube() ? ['studio.youtube.com'] : ['x.com', 'twitter.com'];
    return (Array.isArray(rows) ? rows : []).filter(item => record(item) && Number.isSafeInteger(item.tab_id) && typeof item.url === 'string' && URL.canParse(item.url) && hosts.includes(new URL(item.url).hostname.replace(/^www\./, '')))
      .map(item => ({ id: String(item.tab_id), title: String(item.title || item.url) }));
  });
  const input = createMemo<Request | undefined>(() => {
    const number = Number(tab()), name = (chosen()?.name ?? '').slice(0, 80), ref = row().account_ref;
    if (!pages.error() && !pages.data()?.some(item => item.id === tab())) return;
    if (!validRef(row().platform, ref) || !connected(chosen()) || !Number.isSafeInteger(number) || number < 1 || !label(name) || youtube() && !label(google())) return;
    return { owner_user_id: props.scope.owner, project_id: props.scope.project, persona_id: props.scope.person, device_id: device(), tab_id: number,
      expected_account_revision_id: row().current_revision.id, expected_account_revision_hash: row().current_revision.content_hash,
      browser_context_label: name, google_account_label: youtube() ? google().trim() : null, account_ref: youtube() ? ref : ref.toLowerCase() };
  });
  function save() {
    const request = input(), account = row(), scope = props.scope, url = pathOf(account) + '/bridge-connection';
    if (!request || !sure() || unsure() || !props.screen.online) return;
    function saved() { key.clear(); props.done(); }
    void work.run(async () => {
      const preview = await api<Preview>(url + '/preview', json('POST', request));
      if (!previewMatches(preview, account, scope, request)) throw new ApiError(409, '選んだタブのアカウントが一致しません。');
      const body: Schema['MediaBridgeConnectionSaveRequest'] = { preview_token: preview.preview_token, confirmed: true, idempotency_key: key.claim(preview.preview_token) };
      try {
        const value = await api<Save>(url, json('POST', body));
        if (!receiptMatches(value, account, scope, preview)) throw new ApiError(409, '保存先を確認できませんでした。');
      } catch (reason) {
        if (uncertain(reason) || reason instanceof ApiError && reason.status === 409) setUnsure(true);
        throw reason;
      }
    }, saved, explain);
  }
  function explain(reason: unknown) { return unsure() ? '保存できたか確認できません。一覧を更新して、状態を確認してください。' : message(reason); }
  const change = (run: () => void) => { run(); setSure(false); work.clear(); };
  return <form class={[css.item, css.pb]} aria-label="タブで接続" onSubmit={e => { e.preventDefault(); save(); }}>
    <ReadState busy={list.busy()} error={list.error()} retry={() => void list.reload()} present={!!list.data()} />
    <Labeled name="端末"><Select label="端末" value={device()} disabled={work.busy()} change={value => change(() => { setDevice(value); setTab(''); })}
      options={[['', '選択'], ...(list.data() ?? []).map(item => [item.id, item.name + (connected(item) ? '' : '（未接続）')] as const)]} /></Labeled>
    <Show when={device() && list.data() && !connected(chosen())}><p class={css.none}>この端末のブラウザとつながっていません。</p></Show>
    <Show when={connected(chosen())}>
      <Show when={pages.error()} fallback={<>
        <ReadState busy={pages.busy()} error="" retry={() => void pages.reload()} present={!!pages.data()} title="タブを確認しています…" />
        <Show when={pages.data()}>{rows => <Show when={rows().length} fallback={<p class={css.none}>{youtube() ? 'YouTube Studio' : 'X'}のタブが見つかりません。</p>}>
          <Labeled name="タブ"><Select label="タブ" value={tab()} disabled={work.busy()} options={[['', '選択'], ...rows().map(item => [item.id, item.title] as const)]} change={value => change(() => setTab(value))} /></Labeled></Show>}</Show>
        <RefreshOnReturn blocked={pages.busy() || work.busy() || sure() || !props.screen.online} run={() => void pages.reload()}/></>}>
        <p class={css.none} role="alert">この端末では、タブの一覧を取得できません。</p>
        <Labeled name="タブ番号"><input class={css.tin} type="number" min={1} step={1} value={tab()} onInput={e => { const value = e.currentTarget.value; change(() => setTab(value)); }} /></Labeled></Show>
    </Show>
    <Show when={youtube()}><Labeled name="Googleアカウントの名前"><input class={css.tin} maxlength={80} value={google()} onInput={e => { const value = e.currentTarget.value; change(() => setGoogle(value)); }} /></Labeled></Show>
    <label class={css.ck}><input type="checkbox" checked={sure()} disabled={!input() || work.busy()} onChange={e => setSure(e.currentTarget.checked)} /><span>アカウント、端末、タブが正しいことを確認しました</span></label>
    <Show when={!validRef(row().platform, row().account_ref)}><p class={css.none}>アカウントの識別名が未登録です。</p></Show>
    <ActionState state={work} />
    <div class={css.opts}>
      <button type="button" class={css.btn} disabled={work.busy()} onClick={() => { props.close(); }}>キャンセル</button>
      <button type="submit" class={css.go} disabled={!input() || !sure() || unsure() || work.busy() || !props.screen.online}>{work.busy() ? '確認中…' : '保存'}</button>
    </div>
  </form>;
}

/** 識別名を変えられるのは、XとYouTubeだけ。 */
export function AccountForm(props: AccountProps) {
  const youtube = () => props.account.platform === 'youtube';
  const before = () => validRef(props.account.platform, props.account.account_ref) ? props.account.account_ref : '';
  const identified = () => youtube() || props.account.platform === 'x';
  const kept = createKept(() => props.screen, () => 'account:' + props.account.id,
    () => ({ ref: before(), name: props.account.current_revision.display_name, profile: props.account.remote_url ?? '' }), () => [props.account.current_revision.version, before()]);
  const [ref, setRef] = kept.field('ref'), [name, setName] = kept.field('name'), [profile, setProfile] = kept.field('profile');
  const version = untrack(() => props.account.current_revision.version);
  const work = action(), send = command();
  const credential = createQuery<Credential | null>(() => youtube() ? pathOf(props.account) + '/credential' : undefined);
  const fixed = () => !identified() || youtube() && (!!before() || !!props.account.connection_id || !!credential.data());
  const value = () => youtube() ? ref().trim() : '@' + ref().trim().replace(/^@/u, '');
  const renamed = () => name().trim() !== props.account.current_revision.display_name || profile().trim() !== (props.account.remote_url ?? '');
  const scope = () => props.links.scopeOf(props.account);
  const back = () => props.go('connections', props.account.id);
  function save() {
    const account = props.account, own = scope(), next = value();
    if (!own || !props.screen.online) return;
    const moved = !fixed() && ref().trim() !== before() && next !== account.account_ref;
    if (moved && !validRef(account.platform, next)) { work.setError(youtube() ? 'UCから始まる24文字のチャンネル IDを入力してください。' : 'Xのユーザー名を入力してください。'); return; }
    if (profile().trim() && !sourceUrl(profile().trim())) { work.setError('公開プロフィールのURLを確認してください。'); return; }
    function saved() { kept.clear(); props.links.reload(); back(); }
    const profileBody = renamed() ? { display_name: name().trim(), remote_url: profile().trim(), expected_version: version } : undefined;
    const video = youtube(), at: Scope = own;
    async function submit() {
      let current = version;
      if (profileBody) {
        const row = await send<Account['current_revision']>(pathOf(account) + '/revisions', 'POST', profileBody);
        if (row?.platform_account_id !== account.id) throw new ApiError(409, '保存結果を確認できませんでした。');
        current = row.version;
      }
      if (!moved) return;
      const body = video ? { channel_id: next, expected_version: current, activate: false } satisfies Schema['YouTubeChannelSlotUpdateRequest'] :
        { account_ref: next, expected_version: current } satisfies Schema['PlatformAccountRefUpdateRequest'];
      const result = await send<Account>(pathOf(account) + (video ? '/youtube-channel' : '/account-ref'), 'POST', body);
      confirmed(result, account.id);
      if (!accountInScope(result, at) || result.account_ref !== next) throw new ApiError(409, '保存結果を確認できませんでした。');
    }
    void work.run(kept.send(submit), saved);
  }
  return <SettingsPane item="connections" path="編集" title="外部連携の編集" go={props.go}>
    <form class={css.fieldset} onSubmit={e => { e.preventDefault(); save(); }}>
      <kept.Notice />
      <Labeled name="表示名"><input class={css.tin} required maxlength={255} autocomplete="off" disabled={work.busy()} value={name()} onInput={e => setName(e.currentTarget.value)} /></Labeled>
      <Labeled name="公開プロフィールのURL（任意）"><input class={css.tin} type="url" autocomplete="off" spellcheck="false" disabled={work.busy()} value={profile()} onInput={e => setProfile(e.currentTarget.value)} /></Labeled>
      <Show when={identified()}><Labeled name={youtube() ? 'チャンネル ID' : 'アカウントの識別名'}>
        <input class={css.tin} autocomplete="off" spellcheck="false" maxlength={youtube() ? 24 : 16} disabled={fixed() || work.busy()} value={ref()} onInput={e => setRef(e.currentTarget.value)} /></Labeled></Show>
      <ActionState state={work} />
      <div class={css.opts}>
        <button type="button" class={css.btn} disabled={work.busy()} onClick={() => { kept.clear(); back(); }}>キャンセル</button>
        <button type="submit" class={css.go} disabled={work.busy() || !props.screen.online || !scope() || !name().trim() || youtube() && credential.data() === undefined}>{work.busy() ? '保存中…' : '保存'}</button>
      </div>
    </form>
  </SettingsPane>;
}
