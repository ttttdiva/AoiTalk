import { useLoad } from '../settings/source';
import { createSignal, For, Show, untrack } from 'solid-js';
import { json, type ScreenProps } from '../../platform';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { Disclosure, Row, SkeletonRows, StatusBadge } from '../settings/Section';
import { createAccount, IntegrationError, personalActor } from './account';
import { authorize, services, type Service } from './oauth';
import { AccountOptions, createCollectionSearch, isDocuments, isDrive, isWebex, validateSettings, type Settings } from './accounts/Options';
import css from '../settings/page.module.css';
import local from './accounts/accounts.module.css';

const choices: Service[] = ['calendar', 'webex', 'drive', 'drive-documents'];

const serviceTitles: Record<Service, string> = {
  calendar: 'Google カレンダー',
  webex: 'Webex',
  drive: 'Google Drive（健康データ）',
  'drive-documents': 'Google Drive（スキャン書類）',
};

function serviceDisplayTitle(service: Service): string {
  return serviceTitles[service];
}

function accountName(value: Settings): string {
  if (!value.connected) return '';
  if (isWebex(value)) {
    if (value.display_name && value.email) return `${value.display_name}（${value.email}）`;
    return value.email || value.display_name || '連携済みのアカウント';
  }
  return value.email || '連携済みのアカウント';
}

function hasDisclosure(service: Service, value: Settings): boolean {
  if (service === 'calendar') return true;
  if (isWebex(value)) return value.connected;
  return value.configured || value.connected;
}

function disclosureSummary(service: Service, value: Settings, allowTrash: boolean): string {
  if (isDocuments(value)) {
    if (!value.connected) {
      return `未接続 ・ ${allowTrash ? '読み取り＋ゴミ箱移動の権限' : '読み取りのみの権限'}`;
    }
    const folder = value.folder_name ? `フォルダ: ${value.folder_name}` : 'フォルダ未選択';
    const intake = value.enabled ? '取込 オン' : '取込 オフ';
    const method = value.recognition === 'ai' ? 'AI認識' : 'ローカルOCR';
    return `${folder} ・ ${intake} ・ ${method}`;
  }
  if (isDrive(value)) {
    if (!value.connected) return '未接続';
    const folders = value.folder_ids.length ? `フォルダ ${value.folder_ids.length}件` : 'フォルダ未選択';
    const sync = value.enabled ? '自動同期 オン' : '自動同期 オフ';
    return `${folders} ・ ${sync} ・ 取込済み ${value.imported_files}件`;
  }
  if (isWebex(value)) {
    if (!value.connected) return '未接続';
    return value.selected_room_ids.length
      ? `検索スペース ${value.selected_room_ids.length}件を選択中`
      : '検索スペース未選択';
  }
  const actionLabel = value.default_action === 'create_event' ? 'カレンダーに直接登録' : 'Googleで確認して登録';
  const reminderLabel = value.default_event_reminder_minutes > 0
    ? `既定通知 ${value.default_event_reminder_minutes}分前`
    : '既定通知なし';
  return value.connected ? `${actionLabel} ・ ${reminderLabel}` : `未接続 ・ ${actionLabel} ・ ${reminderLabel}`;
}

export default function ConnectedAccounts(props: { screen: ScreenProps }) {
  return (
    <div data-setting="連携アカウント">
      <For each={choices}>{service => <AccountService screen={props.screen} service={service} />}</For>
    </div>
  );
}

export function AccountService(props: { screen: ScreenProps; service: Service }) {
  return (
    <Show when={personalActor(props.screen)} keyed>{actor =>
      <Connection screen={props.screen} actor={actor} service={props.service} />
    }</Show>
  );
}

function Connection(props: { screen: ScreenProps; actor: string; service: Service }) {
  const service = untrack(() => props.service);
  const provider = services[service];
  const displayTitle = serviceDisplayTitle(service);
  const account = createAccount(() => props.screen, untrack(() => props.actor));
  let search = createCollectionSearch();
  const [settings, setSettings] = createSignal<Settings>();
  /** 読み直し・接続・解除のたびに増え、設定の中身を作り直す。 */
  const [revision, setRevision] = createSignal(0);
  const [loaded, setLoaded] = createSignal(false);
  const [auth, setAuth] = createSignal<AbortController>();
  const [dirty, setDirty] = createSignal(false);
  const [detailsOpen, setDetailsOpen] = createSignal(untrack(() => props.screen.route.sub === service));
  const [allowTrash, setAllowTrash] = createSignal(() => {
    const value = settings();
    return !!value && isDocuments(value) && value.can_trash;
  });
  const locked = () => !props.screen.online || account.busy() || account.expired();

  function replace(value: Settings) {
    validateSettings(value, service);
    setDirty(false);
    setSettings(value);
    setRevision(n => n + 1);
    return value;
  }
  /** 自動保存の結果。要約と状態だけを更新し、入力中の欄は作り直さない。 */
  function adopt(value: Settings) {
    validateSettings(value, service);
    setSettings(value);
  }
  async function refresh() {
    const latest = await account.request<Settings>(provider.root + '/settings');
    search = createCollectionSearch();
    return replace(latest);
  }
  function reload() {
    void account.run(async () => { await refresh(); return ''; }, false);
  }
  useLoad(async () => {
    try {
      await account.run(async () => { await refresh(); return ''; }, false);
    } finally {
      setLoaded(true);
    }
  });

  function connect(value: Settings) {
    if (locked() || !value.configured) return;
    const options = isDocuments(value) ? { allow_trash: allowTrash() } : undefined;
    void account.run(async () => {
      const controller = new AbortController();
      setAuth(controller);
      let outcome: boolean | null;
      try {
        outcome = await authorize(account, service, isWebex(value) ? value.callback_origin : null,
          AbortSignal.any([account.signal, controller.signal]), options);
      } finally {
        if (account.active()) setAuth();
      }
      const checked = await refresh();
      if (outcome === false) throw new IntegrationError('認証が完了しませんでした。接続状態を確認してください。');
      if (!checked.connected) throw new IntegrationError('接続を確認できません。認証を完了してから再読み込みしてください。');
      return outcome ? '接続を確認しました。' : '現在の接続状態を読み直しました。';
    });
  }

  function disconnect(value: Settings, removeHistory = false) {
    if (locked() || !value.connected || (removeHistory && service !== 'drive')) return;
    const prompt = removeHistory
      ? 'AoiTalkに取り込んだ健康データをすべて削除し、Google Driveとの接続を解除しますか？ 元のファイルは残ります。この操作は取り消せません。'
      : provider.title + 'との接続を解除しますか？' + (isDrive(value) ? ' 取り込んだ健康データは残ります。' :
        isDocuments(value) ? ' 取り込んだ書類と取込の記録は残ります。' : '');
    if (!window.confirm(prompt)) return;
    void account.run(async () => {
      const init = isDrive(value) ? json('POST', { delete_history: removeHistory }) : { method: 'POST' };
      const next = replace(await account.request<Settings>(provider.root + '/disconnect', init));
      if (next.connected) throw new IntegrationError('接続解除を確認できません。再読み込みしてください。');
      return removeHistory ? '健康データを削除し、接続を解除しました。' : '接続を解除しました。';
    });
  }

  const badgeTone = (): 'ok' | 'warn' | 'neutral' => {
    const value = settings();
    if (!value) return 'warn';
    if (value.connected) return 'ok';
    return value.configured ? 'neutral' : 'warn';
  };
  const badgeLabel = () => {
    const value = settings();
    if (!value) return '状態未確認';
    if (value.connected) return '接続済み';
    return value.configured ? '未接続' : 'サーバー未設定';
  };

  return (
    <section data-sub={service} aria-label={provider.title} class={local.service}>
      <Show when={loaded() || settings()} fallback={<SkeletonRows rows={1} />}>
        <div class={css.rows}>
          <Row
            label={displayTitle}
            error={account.expired() ? undefined : account.error() || (settings()?.configured === false ? 'サーバーのOAuth設定が必要です。' : undefined)}
            setting={`${displayTitle} ${provider.title}`}
          >
            <Show when={!account.expired()}>
              <Show when={settings()}>{value => <span>{accountName(value())}</span>}</Show>
              <StatusBadge tone={account.error() ? 'error' : badgeTone()}>{account.error() ? '取得エラー' : badgeLabel()}</StatusBadge>
              <Show when={settings()}>{value => (
                <>
                  <button
                    type="button"
                    class={value().connected ? 'outline' : 'primary'}
                    onClick={() => connect(value())}
                    disabled={locked() || !value().configured || dirty()}
                  >
                    {value().connected ? '再接続' : provider.title + 'に接続'}
                  </button>
                  <Show when={value().connected}>
                    <button type="button" class="outline" disabled={locked() || dirty()} onClick={() => disconnect(value())}>
                      接続を解除
                    </button>
                  </Show>
                </>
              )}</Show>
              <Show when={auth()} keyed>{flow =>
                <button type="button" class="outline" onClick={() => flow.abort()}>接続を中止</button>
              }</Show>
              <RefreshOnReturn blocked={locked() || !!auth() || dirty()} run={reload} />
              <Show when={account.error()}>
                <button
                  type="button"
                  class="outline"
                  disabled={locked()}
                  aria-label={`${displayTitle}の状態を再試行`}
                  onClick={reload}
                >
                  再試行
                </button>
              </Show>
            </Show>
          </Row>
        </div>
      </Show>

      <Show when={!props.screen.online}>
        <p role="alert" class={css.sourceError}>
          <span>オフラインです。</span>
        </p>
      </Show>
      <Show when={account.expired()}>
        <p role="alert" class={css.sourceError}>
          <span>利用者が変わりました。再度ログインしてください。</span>
        </p>
      </Show>
      <Show when={account.busy()}>
        <p role="status">{auth() ? '認証待ち…' : '確認しています…'}</p>
      </Show>
      <Show when={account.notice()}>
        <p role="status">{account.notice()}</p>
      </Show>

      <Show when={!account.expired() && settings() && hasDisclosure(service, settings()!) ? revision() : undefined} keyed>{_revision => {
        const value = untrack(settings)!;
        return <Disclosure
          title={`${displayTitle}の設定`}
          summary={disclosureSummary(service, settings() ?? value, allowTrash())}
          open={detailsOpen()}
          onToggle={setDetailsOpen}
          sub={service}
          setting={`${displayTitle} ${provider.title} 詳細 フォルダ スペース 権限`}
        >
          <Show when={isDocuments(value)}>
            <div class={css.rows}>
              <Row
                label={value.connected ? '再接続で許可する操作' : '接続で許可する操作'}
                top
              >
                <fieldset class={local.permission} disabled={locked() || dirty() || !value.configured}>
                  <legend class={css.sr}>{value.connected ? '再接続で許可する操作' : '接続で許可する操作'}</legend>
                  <label class={local.choice}>
                    <input type="radio" name="document-scope" checked={!allowTrash()} onChange={() => setAllowTrash(false)} />
                    <span>取り込みだけ（Drive全体の読み取り権限）</span>
                  </label>
                  <label class={local.choice}>
                    <input type="radio" name="document-scope" checked={allowTrash()} onChange={() => setAllowTrash(true)} />
                    <span>取り込み後にDriveのゴミ箱へ移動もする（Drive全体の変更権限が必要）</span>
                  </label>
                </fieldset>
              </Row>
            </div>
          </Show>
          <AccountOptions
            search={search}
            account={account}
            screen={props.screen}
            initial={value}
            disabled={locked()}
            setDirty={setDirty}
            replace={replace}
            adopt={adopt}
          />
          <Show when={value.connected && isDrive(value)}>
            <div class={css.rows}>
              <Row
                label="健康データの削除と解除"
              >
                <button type="button" class={css.dng} disabled={locked() || dirty()} onClick={() => disconnect(value, true)}>
                  取り込んだ健康データを削除して解除
                </button>
              </Row>
            </div>
          </Show>
        </Disclosure>;
      }}</Show>
    </section>
  );
}
