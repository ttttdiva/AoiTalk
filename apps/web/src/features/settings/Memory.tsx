import { createSignal, onSettled, Show, untrack } from 'solid-js';
import { api, ApiError, json, type ScreenProps } from '../../platform';
import { Row, Source, Switch } from './Section';
import { field } from './settingHistory';
import { createAutosave } from './autosave';
import css from './page.module.css';

const path = '/api/memories/settings';
type MemorySettings = { success: boolean; settings: { user_auto_enabled: boolean } };

export default function Memory(props: { screen: ScreenProps }) {
  return (
    <div class={css.rows}>
      <Source<MemorySettings> path={path} label="記憶の設定" rows={1}>{(data, _refresh, patchSource) => {
        const [enabled, setEnabled] = createSignal(data.settings?.user_auto_enabled);
        let mounted = true;
        let latestSaved: MemorySettings | undefined;
        onSettled(() => () => {
          mounted = false;
          if (latestSaved) patchSource(latestSaved);
        });
        const snapshot = () => JSON.stringify({ user_auto_enabled: enabled() });
        const save = createAutosave(async () => {
          const next = enabled();
          const result = await api<MemorySettings>(path, json('PATCH', { user_auto_enabled: next }));
          if (!result.success || result.settings?.user_auto_enabled !== next) {
            throw new ApiError(502, '保存結果を確認できません。');
          }
          return result;
        }, {
          key: 'memory',
          fingerprint: snapshot,
          initial: untrack(snapshot),
          onSaved: result => {
            latestSaved = result;
            if (!mounted) patchSource(result);
          },
        }, field('自動記憶', enabled, setEnabled));
        return (
          <Show
            when={data.success && typeof enabled() === 'boolean'}
            fallback={<p role="alert">記憶の設定を確認できません。</p>}
          >
            <Row label="自動記憶" save={save}>
              <Switch
                label="自動記憶"
                checked={!!enabled()}
                disabled={!props.screen.online}
                onChange={checked => {
                  setEnabled(checked);
                  queueMicrotask(() => save.change(true));
                }}
              />
            </Row>
          </Show>
        );
      }}</Source>
      <Row label="記憶の管理画面">
        <button type="button" class="outline" onClick={() => props.screen.navigate('memories')}>個人の記憶を開く</button>
        {/* edition:personal begin personal */}
        <Show when={import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' && props.screen.capabilities?.profile === 'personal'}>
          <button type="button" class="outline" onClick={() => props.screen.navigate('personal-agent')}>個人Agent</button>
        </Show>
        {/* edition:personal end personal */}
      </Row>
    </div>
  );
}
