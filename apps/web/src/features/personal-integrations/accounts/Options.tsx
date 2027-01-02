import { createAutosave } from '../../settings/autosave';
import { createEffect, createSignal, For, Show, untrack } from 'solid-js';
import { ApiError, json } from '../../../platform';
import type { components } from '../../../openapi';
import { dateTime } from '../../../shell/Read';
import { type Account, type CalendarSettings, IntegrationError } from '../account';
import { services, type Service } from '../oauth';
import type { ScreenProps } from '../../../platform';
import { Empty, Row, StatusBadge } from '../../settings/Section';
import css from '../../settings/page.module.css';
import { DocumentDrive, type DocumentSettings } from './DocumentDrive';
import local from './accounts.module.css';

interface WebexSettings {
  configured: boolean;
  connected: boolean;
  callback_origin?: string | null;
  email?: string | null;
  display_name?: string | null;
  selected_room_ids: string[];
  max_selected_spaces: number;
}
type Drive = components['schemas']['DriveHealthSettings'];
type Folder = components['schemas']['DriveHealthFolder'];
type Space = { id: string; title: string };
export type Settings = CalendarSettings | WebexSettings | Drive | DocumentSettings;
export const isDrive = (value: Settings): value is Drive => 'folder_ids' in value;
export const isWebex = (value: Settings): value is WebexSettings => 'selected_room_ids' in value;
export const isDocuments = (value: Settings): value is DocumentSettings => 'archive_node_id' in value;

function invalid(): never {
  throw new IntegrationError('連携設定を確認できません。再読み込みしてください。');
}
function ids(values: string[]) {
  return Array.isArray(values) && values.every(value => typeof value === 'string' && value.trim()) &&
    new Set(values).size === values.length;
}
export function validateSettings(value: Settings, service: Service) {
  if (!value || typeof value !== 'object' || typeof value.configured !== 'boolean' || typeof value.connected !== 'boolean' ||
      (value.email != null && typeof value.email !== 'string') || isWebex(value) !== (service === 'webex') ||
      isDrive(value) !== (service === 'drive') || isDocuments(value) !== (service === 'drive-documents')) invalid();
  if (isWebex(value)) {
    if (!ids(value.selected_room_ids) || !Number.isSafeInteger(value.max_selected_spaces) ||
        value.max_selected_spaces < 1 || (value.display_name != null && typeof value.display_name !== 'string')) invalid();
  } else if (isDrive(value)) {
    if (!ids(value.folder_ids) || typeof value.enabled !== 'boolean' || !Number.isSafeInteger(value.imported_files) ||
        typeof value.sync_status !== 'string' || (value.last_sync_at !== null && typeof value.last_sync_at !== 'string')) invalid();
  } else if (isDocuments(value)) {
    if (typeof value.enabled !== 'boolean' || typeof value.trash_enabled !== 'boolean' || typeof value.can_trash !== 'boolean' ||
        !['ai', 'local'].includes(value.recognition) || typeof value.sync_status !== 'string' ||
        [value.folder_id, value.folder_name, value.archive_node_id, value.archive_title, value.last_sync_at]
          .some(item => item !== null && typeof item !== 'string')) invalid();
  } else if (typeof value.calendar_id !== 'string' || !['create_event', 'open_template'].includes(value.default_action) ||
      !Number.isSafeInteger(value.default_event_reminder_minutes) || value.default_event_reminder_minutes < 0) invalid();
}
export function createCollectionSearch() {
  const [choices, setChoices] = createSignal<Folder[]>();
  const [filter, setFilter] = createSignal('');
  return { choices, setChoices, filter, setFilter };
}
interface Actions {
  search: ReturnType<typeof createCollectionSearch>;
  account: Account;
  screen: ScreenProps;
  disabled: boolean;
  setDirty: (value: boolean) => void;
  replace: (value: Settings) => Settings;
  /** 自動保存の結果を親へ渡す。replace と違い、入力中の画面を作り直さない。 */
  adopt: (value: Settings) => void;
}
const unconfirmed = () => new ApiError(502, '保存した連携設定を確認できません。再読み込みしてください。');
export function AccountOptions(props: Actions & { initial: Settings }) {
  return (
    <Show when={props.initial} keyed>{value =>
      isDocuments(value) ? (value.connected ? <DocumentDrive {...props} value={value} /> : null)
        : !isWebex(value) && !isDrive(value) ? <Calendar {...props} value={value} />
          : value.connected ? <Collection {...props} value={value} /> : null
    }</Show>
  );
}

function Calendar(props: Actions & { value: CalendarSettings }) {
  const [base, setBase] = createSignal(untrack(() => props.value));
  const [action, setAction] = createSignal<string>(untrack(base).default_action);
  const [minutes, setMinutes] = createSignal(String(untrack(base).default_event_reminder_minutes));
  const confirmSync = () => confirm('通知を有効にした予定のあるタスクを、更新時にGoogle カレンダーに同期しますか？');
  const valid = () => /^\d+$/.test(minutes()) && Number.isSafeInteger(Number(minutes()));
  const dirty = () => action() !== base().default_action || minutes() !== String(base().default_event_reminder_minutes);
  createEffect(dirty, value => { props.setDirty(value); });
  const fingerprint = () => JSON.stringify([action(), minutes()]);
  const auto = createAutosave(async () => {
    const { account, adopt } = props;
    let patch = { default_action: action(), default_event_reminder_minutes: Number(minutes()) };
    if (!valid()) throw new ApiError(400, '0以上の整数で指定してください。');
    // oxlint-disable-next-line solid/reactivity -- 送る直前に最後の入力を読む。描画には使わない。
    const updated = await account.save<CalendarSettings>(services.calendar.root + '/settings', () => {
      if (valid()) patch = { default_action: action(), default_event_reminder_minutes: Number(minutes()) };
      return json('PATCH', patch);
    });
    if (updated.default_action !== patch.default_action ||
        updated.default_event_reminder_minutes !== patch.default_event_reminder_minutes) throw unconfirmed();
    setBase(updated);
    adopt(updated);
  }, { fingerprint, initial: untrack(fingerprint) }, () => {
    const staticValue = { action: action(), minutes: minutes() };
    const direct = staticValue.action === 'create_event';
    return {
      label: 'カレンダーの予定登録', value: staticValue,
      display: `${direct ? '直接登録' : '確認して登録'}・通知${staticValue.minutes === '0' ? 'なし' : staticValue.minutes + '分前'}`,
      restore() {
        if (props.disabled || (direct && action() !== staticValue.action && !confirmSync())) return false;
        setAction(staticValue.action);
        setMinutes(staticValue.minutes);
      },
    };
  });

  return (
    <form class={css.rows} onSubmit={e => { e.preventDefault(); void auto.flush(); }}>
      <Row
        label="予定の登録方法"
        save={auto}
      >
        <select
          aria-label="予定の登録方法"
          value={action()}
          disabled={props.disabled}
          onChange={e => {
            const next = e.currentTarget.value;
            if (next === 'create_event' && !confirmSync()) {
              e.currentTarget.value = action();
              return;
            }
            setAction(next);
            queueMicrotask(() => auto.change(true));
          }}
        >
          <option value="open_template">Googleで内容を確認して登録</option>
          <option value="create_event">連携したカレンダーに直接登録</option>
        </select>
      </Row>
      <Row
        label="既定の通知（分前）"
        save={auto}
      >
        <input
          type="number"
          min="0"
          step="1"
          required
          aria-label="既定の通知（分前）"
          value={minutes()}
          disabled={props.disabled}
          onInput={e => { setMinutes(e.currentTarget.value); auto.change(); }}
          onBlur={auto.onBlur}
          onCompositionStart={auto.onCompositionStart}
          onCompositionEnd={auto.onCompositionEnd}
        />
        <span class={css.unit}>分前</span>
      </Row>
    </form>
  );
}

function Collection(props: Actions & { value: Drive | WebexSettings }) {
  const value = untrack(() => props.value);
  const [base, setBase] = createSignal<Drive | WebexSettings>(value);
  const drive = () => { const now = base(); return isDrive(now) ? now : undefined; };
  const original = () => { const now = base(); return isDrive(now) ? now.folder_ids : now.selected_room_ids; };
  const title = isDrive(value) ? 'フォルダ' : 'スペース';
  const limit = isWebex(value) ? value.max_selected_spaces : 200;
  const { choices, setChoices, filter, setFilter } = untrack(() => props.search);
  const [selected, setSelected] = createSignal<string[]>(untrack(original));
  const [enabled, setEnabled] = createSignal(isDrive(value) && value.enabled);
  const dirty = () => enabled() !== (drive()?.enabled ?? false) || !sameIds(selected(), original());
  const rows = () => choices()?.filter(row => row.name.toLowerCase().includes(filter().trim().toLowerCase()));
  const unavailable = () => choices() && selected().filter(id => !choices()!.some(row => row.id === id));
  /** 保存できない理由。空なら保存できる。 */
  const issue = () => selected().length > limit ? `選べるのは${limit}件までです。`
    : enabled() && !selected().length ? `同期する${title}を選択してください。`
      : unavailable()?.length ? `参照できない${title}を選択から外してください。` : '';
  createEffect(dirty, state => { props.setDirty(state); });

  let scheduled = false;
  function scheduleSave() {
    if (scheduled) return;
    scheduled = true;
    queueMicrotask(() => {
      scheduled = false;
      auto.change(true);
    });
  }

  function load() {
    if (props.disabled) return;
    const account = props.account;
    void account.run(async () => {
      const entries = isDrive(value)
        ? await account.request<Folder[]>(services.drive.root + '/folders')
        : (await account.request<{ spaces: Space[] }>(services.webex.root + '/spaces')).spaces.map(room => ({ id: room.id, name: room.title }));
      if (!Array.isArray(entries) || !ids(entries.map(item => item.id)) || entries.some(item => typeof item.name !== 'string')) invalid();
      setChoices(entries);
      return '';
    }, false);
  }

  function select(id: string, checked: boolean) {
    if (props.disabled) return;
    const next = new Set(selected());
    if (checked && next.size < limit) next.add(id);
    if (!checked) next.delete(id);
    setSelected([...next]);
    scheduleSave();
  }

  const fingerprint = () => JSON.stringify([enabled(), [...selected()].sort()]);
  const auto = createAutosave(async () => {
    const { account, adopt } = props;
    if (issue()) throw new ApiError(400, issue());
    let chosen = selected();
    let syncEnabled = enabled();
    const latest = () => { if (!issue()) { chosen = selected(); syncEnabled = enabled(); } };
    const now = untrack(base);
    if (isDrive(now)) {
      // oxlint-disable-next-line solid/reactivity -- 送る直前に最後の入力を読む。描画には使わない。
      const updated = await account.save<Drive>(services.drive.root + '/settings', () => {
        latest();
        return json('PATCH', { folder_ids: chosen, enabled: syncEnabled });
      });
      if (!sameIds(updated.folder_ids, chosen) || updated.enabled !== syncEnabled) throw unconfirmed();
      setBase(updated);
      adopt(updated);
      return;
    }
    // oxlint-disable-next-line solid/reactivity -- 送る直前に最後の入力を読む。描画には使わない。
    const updated = await account.save<{ spaces: Space[] }>(services.webex.root + '/spaces', () => {
      latest();
      return json('PUT', { room_ids: chosen });
    });
    if (!sameIds(updated.spaces.map(item => item.id), chosen)) throw unconfirmed();
    const next = { ...now, selected_room_ids: chosen };
    setBase(next);
    adopt(next);
  }, { fingerprint, initial: untrack(fingerprint) }, () => {
    const staticState = { enabled: enabled(), selected: selected() };
    const syncState = isDrive(value) ? '・自動同期' + (staticState.enabled ? 'オン' : 'オフ') : '';
    return {
      label: title + 'の選択', value: staticState, display: staticState.selected.length + '件' + syncState,
      restore() {
        if (props.disabled) return false;
        setSelected(staticState.selected);
        setEnabled(staticState.enabled);
      },
    };
  });

  function sync() {
    if (!drive()?.enabled || props.disabled || dirty()) return;
    const replace = props.replace;
    const account = props.account;
    void account.run(async () => {
      const latest = await account.request<Drive>(services.drive.root + '/sync', { method: 'POST', timeoutMs: 180_000 });
      replace(latest);
      if (latest.sync_status !== 'ok') throw new IntegrationError(syncStatus(latest.sync_status));
      return '健康データの同期が完了しました。';
    });
  }

  const driveStatusTone = (status: string): 'ok' | 'warn' | 'neutral' =>
    status === 'ok' ? 'ok' : status === 'idle' ? 'neutral' : 'warn';
  const driveStatusText = (status: string) =>
    status === 'ok' ? '正常' : status === 'idle' ? '未実行' : '要確認';

  return (
    <div class={css.rows}>
      <Show when={drive()}>{data => (
        <>
          <Row
            label="同期の状態"
          >
            <span>{`最終同期: ${data().last_sync_at ? dateTime(data().last_sync_at) : '未同期'} ・ 取込済み ${data().imported_files}ファイル`}</span>
            <StatusBadge tone={driveStatusTone(data().sync_status)}>{driveStatusText(data().sync_status)}</StatusBadge>
            <button type="button" class="outline" disabled={props.disabled || !drive()?.enabled || dirty()} onClick={sync}>
              今すぐ同期
            </button>
          </Row>
          <Show when={!['ok', 'idle'].includes(data().sync_status)}>
            <p role="alert" class={css.sourceError}><span>{syncStatus(data().sync_status)}</span></p>
          </Show>
        </>
      )}</Show>

      <Row
        label={isDrive(value) ? '読み取るフォルダ' : '検索するスペース'}
        save={auto}
      >
        <span>{`現在 ${selected().length} / ${limit}件を選択中`}</span>
        <button type="button" class="outline" disabled={props.disabled} onClick={load}>
          {title}一覧を取得
        </button>
      </Row>

      <Show when={choices()}>
        <Row label={`${title}を絞り込む`}>
          <input
            type="search"
            aria-label={`${title}を絞り込む`}
            value={filter()}
            onInput={e => setFilter(e.currentTarget.value)}
            autocomplete="off"
          />
        </Row>
        <Show when={unavailable()?.length}>
          <p role="alert" class={css.sourceError}>
            <span>参照できない{title}が{unavailable()?.length}件あります。</span>
            <button
              type="button"
              class="outline"
              disabled={props.disabled}
              onClick={() => {
                setSelected(selected().filter(id => !unavailable()?.includes(id)));
                scheduleSave();
              }}
            >
              参照できない項目を選択から外す
            </button>
          </p>
        </Show>
        <Row label={`${title}の選択`} top wide>
          <fieldset class={local.list} disabled={props.disabled}>
            <legend>{isDrive(value) ? '読み取るフォルダ' : '検索するスペース'}</legend>
            <Show
              when={(rows()?.length ?? 0) > 0}
              fallback={<Empty title={`該当する${title}はありません`} />}
            >
              <For each={rows()}>{row => (
                <label class={local.choice}>
                  <input
                    type="checkbox"
                    checked={selected().includes(row.id)}
                    disabled={selected().length >= limit && !selected().includes(row.id)}
                    onChange={e => select(row.id, e.currentTarget.checked)}
                  />
                  <span>{row.name}</span>
                </label>
              )}</For>
            </Show>
          </fieldset>
        </Row>
      </Show>

      <Show when={isDrive(value)}>
        <Row
          label="自動同期を有効にする"
          save={auto}
        >
          <input
            type="checkbox"
            aria-label="自動同期を有効にする"
            checked={enabled()}
            disabled={props.disabled}
            onChange={e => {
              setEnabled(e.currentTarget.checked);
              scheduleSave();
            }}
          />
          <StatusBadge tone={enabled() ? 'ok' : 'neutral'}>{enabled() ? '有効' : '無効'}</StatusBadge>
        </Row>
      </Show>
    </div>
  );
}

function sameIds(a: string[], b: string[]) {
  return a.length === b.length && a.every(id => b.includes(id));
}
function syncStatus(status: string) {
  if (status === 'partial') return '一部のファイルを取り込めませんでした。フォルダとCSVの内容を確認してください。';
  if (status === 'reauthorization_required') return 'Driveの接続が失効しました。もう一度接続してください。';
  return '同期を確認できませんでした。フォルダとDriveの権限を確認してください。';
}
