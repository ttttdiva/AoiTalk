import { createEffect, createSignal, For, Show, untrack } from 'solid-js';
import { ApiError, json, type ScreenProps } from '../../../platform';
import type { components } from '../../../openapi';
import { dateTime } from '../../../shell/Read';
import { type Account, describeFailure, documentDriveCodes, IntegrationError } from '../account';
import { services } from '../oauth';
import { createAutosave } from '../../settings/autosave';
import { Empty, Row, StatusBadge } from '../../settings/Section';
import css from '../../settings/page.module.css';
import local from './accounts.module.css';

export type DocumentSettings = components['schemas']['DocumentDriveSettings'];
type Folder = components['schemas']['DocumentDriveFolder'];
type Settings = components['schemas']['DocumentDriveConfig'];

const root = services['drive-documents'].root;
export const documentSyncStatus = (status: string) => status === 'ok' ? '正常' : status === 'idle' ? '未実行' :
  status === 'partial' ? '取り込めていないファイルがあります' : describeFailure(new ApiError(502, status));

/** Folder, reading method, intake and trash for the scanned-document folder. */
export function DocumentDrive(props: {
  account: Account; screen: ScreenProps; value: DocumentSettings; disabled: boolean;
  setDirty: (value: boolean) => void; replace: (value: DocumentSettings) => unknown;
  adopt: (value: DocumentSettings) => void;
}) {
  const value = untrack(() => props.value);
  const [base, setBase] = createSignal(value);
  const [folder, setFolder] = createSignal(value.folder_id ?? '');
  const [recognition, setRecognition] = createSignal<Settings['recognition']>(value.recognition);
  const [enabled, setEnabled] = createSignal(value.enabled);
  const [trash, setTrash] = createSignal(value.trash_enabled && value.can_trash);
  const [query, setQuery] = createSignal('');
  const [choices, setChoices] = createSignal<Folder[]>();
  const dirty = () => folder() !== (base().folder_id ?? '') || recognition() !== base().recognition ||
    enabled() !== base().enabled || trash() !== base().trash_enabled;
  const missingArchive = () => base().archive_node_id === null;
  createEffect(dirty, state => { props.setDirty(state); });

  function search(event: SubmitEvent) {
    event.preventDefault();
    if (props.disabled) return;
    const account = props.account;
    const term = query().trim();
    void account.run(async () => {
      const rows = await account.request<Folder[]>(root + '/folders' + (term ? '?query=' + encodeURIComponent(term) : ''));
      if (!Array.isArray(rows) || rows.some(row => typeof row.id !== 'string' || typeof row.name !== 'string')) {
        throw new IntegrationError('フォルダ一覧を確認できません。もう一度検索してください。');
      }
      setChoices(rows);
      return '';
    }, false);
  }

  type Field = 'folder' | 'recognition' | 'enabled' | 'trash';
  const [edited, setEdited] = createSignal<Field>('folder');
  /** 保存できない理由。空なら保存できる。 */
  const issue = () => !folder() ? '取り込むフォルダが未選択です。'
    : enabled() && missingArchive() ? '保存先が無いため、取込はまだ有効にできません。' : '';
  const fingerprint = () => JSON.stringify([folder(), recognition(), enabled(), trash()]);
  const read = (): Settings => ({ folder_id: folder(), enabled: enabled(), recognition: recognition(), trash_enabled: trash() });
  const name = () => choices()?.find(row => row.id === folder())?.name ??
    (folder() === base().folder_id ? base().folder_name : null);
  const confirmTrash = () => window.confirm('保存した原本の確認後、取り込んだファイルをDriveのゴミ箱へ移動しますか？');
  const auto = createAutosave(async () => {
    const { account, adopt } = props;
    if (issue()) throw new ApiError(400, issue());
    let patch = read();
    // oxlint-disable-next-line solid/reactivity -- 送る直前に最後の入力を読む。描画には使わない。
    const updated = await account.save<DocumentSettings>(root + '/settings', () => {
      if (!issue()) patch = read();
      return { ...json('PATCH', patch), timeoutMs: 180_000 };
    });
    if (updated.folder_id !== patch.folder_id || updated.enabled !== patch.enabled ||
        updated.recognition !== patch.recognition || updated.trash_enabled !== patch.trash_enabled) {
      throw new ApiError(502, '保存した設定を確認できません。再読み込みしてください。');
    }
    setBase(updated);
    adopt(updated);
  }, { fingerprint, initial: untrack(fingerprint) }, () => {
    const staticState = read();
    const captions = {
      folder: ['取り込むフォルダ', name() || '選択したフォルダ'],
      recognition: ['読み取り方法', staticState.recognition === 'ai' ? 'AI' : 'このPCのOCR'],
      enabled: ['書類の取込', staticState.enabled ? '有効' : '停止'],
      trash: ['取り込み後の移動', staticState.trash_enabled ? 'ゴミ箱へ移動' : '元の場所に残す'],
    } as const satisfies Record<Field, readonly [string, string]>;
    const [label, display] = captions[edited()];
    return {
      label, display, value: staticState,
      // 保存APIは空のフォルダIDを受け付けない。
      scope: staticState.folder_id ? 'configured' : 'unconfigured',
      restore() {
        if (props.disabled || (staticState.trash_enabled && !trash() && !confirmTrash())) return false;
        setFolder(staticState.folder_id);
        setEnabled(staticState.enabled);
        setRecognition(staticState.recognition);
        setTrash(staticState.trash_enabled);
      },
    };
  });
  function saveSoon(field: Field) {
    setEdited(field);
    queueMicrotask(() => auto.change(true));
  }

  function sync() {
    if (props.disabled || !base().enabled || dirty()) return;
    const account = props.account;
    const replace = props.replace;
    void account.run(async () => {
      const latest = await account.request<DocumentSettings>(root + '/sync', { method: 'POST', timeoutMs: 600_000 });
      replace(latest);
      if (latest.sync_status !== 'ok') throw new IntegrationError(documentSyncStatus(latest.sync_status));
      return '同期しました。';
    });
  }

  const statusTone = (): 'ok' | 'warn' | 'neutral' => {
    if (!base().enabled) return 'neutral';
    if (base().sync_status === 'ok') return 'ok';
    if (base().sync_status === 'idle') return 'neutral';
    return 'warn';
  };

  return (
    <div class={css.rows}>
      <Row
        label="現在の状態"
      >
        <span>{`取り込むフォルダ: ${name() || '未選択'} ・ 保存先: ${base().archive_title ?? '未作成'} ・ 最終同期: ${base().last_sync_at ? dateTime(base().last_sync_at!) : '未同期'}`}</span>
        <StatusBadge tone={statusTone()}>
          {base().enabled ? documentSyncStatus(base().sync_status) : '取込は停止中'}
        </StatusBadge>
        <button type="button" class="outline" disabled={props.disabled || !base().enabled || dirty()} onClick={sync}>
          今すぐ同期
        </button>
        <button type="button" class="outline" onClick={() => props.screen.navigate('personal', 'documents')}>
          書類の取込状況を開く
        </button>
      </Row>

      <form class={css.rows} role="search" onSubmit={search}>
        <Row label="フォルダ名で検索">
          <input
            type="search"
            aria-label="フォルダ名で検索"
            value={query()}
            maxlength="100"
            autocomplete="off"
            onInput={e => setQuery(e.currentTarget.value)}
          />
          <button type="submit" class="outline" disabled={props.disabled}>検索</button>
        </Row>
      </form>

      <div class={css.rows}>
        <Show when={choices()}>
          <Row label="取り込むフォルダ（1つ）" top wide save={edited() === 'folder' ? auto : undefined}>
            <fieldset class={local.list} disabled={props.disabled}>
              <legend>取り込むフォルダ（1つ）</legend>
              <Show
                when={(choices()?.length ?? 0) > 0}
                fallback={<Empty title="該当するフォルダはありません" />}
              >
                <For each={choices()}>{row => (
                  <label class={local.choice}>
                    <input type="radio" name="document-folder" checked={folder() === row.id} onChange={() => { setFolder(row.id); saveSoon('folder'); }} />
                    <span>{row.name}</span>
                  </label>
                )}</For>
              </Show>
            </fieldset>
          </Row>
        </Show>

        <Row label="読み取り方法" top save={edited() === 'recognition' ? auto : undefined}>
          <fieldset class={local.permission} disabled={props.disabled}>
            <legend class={css.sr}>読み取り方法</legend>
            <label class={local.choice}>
              <input
                type="radio"
                name="document-recognition"
                checked={recognition() === 'local'}
                onChange={() => { setRecognition('local'); saveSoon('recognition'); }}
              />
              <span>このPCのOCRだけで読む（外部へ送らない）</span>
            </label>
            <label class={local.choice}>
              <input
                type="radio"
                name="document-recognition"
                checked={recognition() === 'ai'}
                onChange={() => { setRecognition('ai'); saveSoon('recognition'); }}
              />
              <span>縮小した画像・PDFの先頭6ページまでをOpenAIのデータ共有無料枠へ送る</span>
            </label>
          </fieldset>
        </Row>

        <Row
          label="取込を有効にする"
          save={edited() === 'enabled' ? auto : undefined}
        >
          <input
            type="checkbox"
            aria-label="取込を有効にする"
            checked={enabled()}
            disabled={props.disabled}
            onChange={e => { setEnabled(e.currentTarget.checked); saveSoon('enabled'); }}
          />
          <StatusBadge tone={enabled() ? 'ok' : 'neutral'}>{enabled() ? '有効' : '停止中'}</StatusBadge>
        </Row>

        <Row
          label="取り込み後にDriveのゴミ箱へ移動"
          save={edited() === 'trash' ? auto : undefined}
        >
          <Show
            when={value.can_trash}
            fallback={<StatusBadge tone="neutral">権限なし</StatusBadge>}
          >
            <input
              type="checkbox"
              aria-label="取り込んだ後にDriveのゴミ箱へ移動する"
              checked={trash()}
              disabled={props.disabled}
              onChange={e => {
                const next = e.currentTarget.checked;
                if (next && !confirmTrash()) {
                  e.currentTarget.checked = false;
                  return;
                }
                setTrash(next);
                saveSoon('trash');
              }}
            />
            <StatusBadge tone={trash() ? 'ok' : 'neutral'}>{trash() ? 'ゴミ箱へ移動' : '元の場所に残す'}</StatusBadge>
          </Show>
        </Row>

        <Show when={missingArchive()}>
          <p role="alert" class={css.sourceError}>
            <span>{documentDriveCodes.archive_missing}取込はまだ有効にできません。</span>
          </p>
        </Show>
      </div>
    </div>
  );
}
