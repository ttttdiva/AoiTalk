import { createSignal, For, Show } from 'solid-js';
import { DEFAULT_PREFERENCES, MOTIONS, type PetMotion } from '../../../../../frontend/src/lib/pets/codex-pet';
import { Disclosure, Empty, Row, ServiceState, Switch } from '../settings/Section';
import page from '../settings/page.module.css';
import { PetSettingsScope } from './index';
import { Sprite } from './Overlay';
import css from './pets.module.css';

const detailOptions = [
  ['followPointer', 'マウスの方向を見る'],
  ['reduceMotion', 'アニメーションを抑える'],
  ['emotions', '感情エフェクト'],
  ['ambient', '自発的な仕草・居眠り'],
  ['sound', '効果音'],
] as const;

export default function Settings() {
  const [motion, setMotion] = createSignal<PetMotion>('idle');
  return (
    <PetSettingsScope>{state => {
      const [confirming, confirm] = createSignal<string>();
      let input!: HTMLInputElement;
      let selectedRevision: string | null | undefined;
      const disabled = () => state.busy() || !state.connected();
      const behaviorSummary = () => {
        const activeCount = detailOptions.filter(([key]) => state.prefs()[key]).length;
        return activeCount === 0
          ? 'すべてオフ'
          : `${activeCount} / ${detailOptions.length} 項目オン`;
      };
      const registrationSummary = () => {
        const pet = state.registration();
        if (pet) return `登録済み: ${pet.manifest.displayName}`;
        if (pet === null) return '未登録';
        return state.error() ? '取得エラー' : '確認中…';
      };
      function pickFiles() {
        selectedRevision = state.registration()?.revision ?? null;
        input.click();
      }
      return (
        <div>
          <Show when={state.conflict()}>
            <p role="alert" class={page.sourceError}>
              <span>ペットの登録が変更されたため操作を中止しました。</span>
            </p>
          </Show>
          <Show when={state.error()}>
            <p role="alert" class={page.sourceError}>
              <span>{state.error()}</span>
              <button type="button" class="outline" disabled={state.busy()} onClick={() => void state.reload()}>
                登録の取得を再試行
              </button>
            </p>
          </Show>
          <Show when={state.warning()}><p role="status">{state.warning()}</p></Show>

          <div class={page.rows}>
            <Row
              label="ペットを表示する"
              setting="ペットを表示する"
            >
              <Switch
                label="ペットを表示する"
                checked={state.prefs().enabled}
                onChange={checked => state.change({ enabled: checked })}
              />
            </Row>
            <Row label="表示サイズ" setting="表示サイズ">
              <select
                aria-label="ペットの表示サイズ"
                value={String(state.prefs().size)}
                onChange={e => state.change({ size: Number(e.currentTarget.value) })}
              >
                <For each={[64, 96, 128, 160, 192]}>{size => <option value={String(size)}>{size} px</option>}</For>
              </select>
            </Row>
            <Show when={state.prefs().x !== DEFAULT_PREFERENCES.x || state.prefs().y !== DEFAULT_PREFERENCES.y}>
              <Row
                label="表示位置"
                setting="表示位置"
              >
                <button
                  type="button"
                  class="outline"
                  onClick={() => state.change({ x: DEFAULT_PREFERENCES.x, y: DEFAULT_PREFERENCES.y })}
                >
                  表示位置をリセット
                </button>
              </Row>
            </Show>
          </div>

          <Disclosure
            title="動きと効果音"
            summary={behaviorSummary()}
            setting="動きと効果音"
          >
            <div class={page.rows}>
              <For each={detailOptions}>{([key, title]) => (
                <Row label={title} setting={title}>
                  <Switch
                    label={title}
                    checked={state.prefs()[key]}
                    onChange={checked => state.change({ [key]: checked })}
                  />
                </Row>
              )}</For>
            </div>
          </Disclosure>

          <Disclosure
            title="サーバーのペット登録とプレビュー"
            summary={registrationSummary()}
            setting="サーバーのペット登録とプレビュー"
          >
            <input
              ref={input}
              type="file"
              hidden
              multiple
              accept=".zip,.json,.png,.webp"
              aria-label="Codexペットのファイル"
              onChange={e => {
                const files = Array.from(e.currentTarget.files ?? []);
                e.currentTarget.value = '';
                const expected = selectedRevision === undefined ? state.registration()?.revision ?? null : selectedRevision;
                selectedRevision = undefined;
                if (!files.length || (expected && !window.confirm('このサーバーのペットを置き換えますか？'))) return;
                confirm(undefined);
                void state.save('import', expected, files);
              }}
            />

            <Show when={state.registration() === undefined}>
              <div class={page.rows}>
                <ServiceState
                  name="サーバーのペット登録"
                  status={state.error() ? '取得失敗' : '確認中…'}
                  tone={state.error() ? 'error' : 'neutral'}
                  actionLabel="登録の取得を再試行"
                  onAction={() => void state.reload()}
                  actionDisabled={state.busy()}
                  setting="サーバーのペット登録"
                />
              </div>
            </Show>

            <Show when={state.registration() === null}>
              <Empty
                title="サーバーにペットが登録されていません。"
                action={
                  <>
                    <button type="button" class="primary" disabled={disabled()} onClick={pickFiles}>
                      {state.busy() ? '処理中…' : 'サーバーにペットを登録'}
                    </button>
                    <Show when={state.legacy()}>
                      <button type="button" class="outline" disabled={disabled()} onClick={() => void state.save('migrate', null)}>
                        以前のペットをサーバーへ移行
                      </button>
                    </Show>
                  </>
                }
              />
            </Show>

            <Show when={state.registration()}>{pet => (
              <div class={page.rows}>
                <Row
                  label="登録中のペット"
                  setting="登録中のペット"
                >
                  <strong>{pet().manifest.displayName}</strong>
                </Row>

                <Row label="プレビュー" top setting="プレビュー プレビューモーション">
                  <Show when={state.image()}>{image => (
                    <div class={css.preview}>
                      <Sprite
                        image={image()}
                        label={pet().manifest.displayName + 'のプレビュー'}
                        motion={motion()}
                        reduced={state.prefs().reduceMotion || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches}
                      />
                    </div>
                  )}</Show>
                  <select
                    aria-label="プレビューモーション"
                    value={motion()}
                    onChange={e => setMotion(e.currentTarget.value as PetMotion)}
                  >
                    <For each={Object.entries(MOTIONS)}>{([id, item]) => <option value={id}>{item.label}</option>}</For>
                  </select>
                </Row>

                <Row
                  label="登録ファイルの更新"
                  setting="サーバーのペットを置き換える"
                >
                  <button type="button" class="primary" disabled={disabled()} onClick={pickFiles}>
                    {state.busy() ? '処理中…' : 'サーバーのペットを置き換える'}
                  </button>
                </Row>

                <Row
                  label="全利用者のペット登録を削除"
                  setting="サーバーのペット登録を削除"
                >
                  <Show
                    when={confirming() && confirming() === state.registration()?.revision}
                    fallback={
                      <button
                        type="button"
                        class={page.dng}
                        disabled={disabled()}
                        onClick={() => confirm(state.registration()?.revision)}
                      >
                        サーバーのペット登録を削除
                      </button>
                    }
                  >
                    <div class={page.inl} role="group" aria-label="ペット削除の確認">
                      <button
                        type="button"
                        class={page.dng}
                        disabled={disabled()}
                        onClick={() => {
                          const expected = confirming();
                          confirm(undefined);
                          if (expected) void state.save('delete', expected);
                        }}
                      >
                        サーバーから削除する
                      </button>
                      <button type="button" class="outline" disabled={state.busy()} onClick={() => confirm(undefined)}>
                        キャンセル
                      </button>
                    </div>
                  </Show>
                </Row>
              </div>
            )}</Show>
          </Disclosure>
        </div>
      );
    }}</PetSettingsScope>
  );
}
