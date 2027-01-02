import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { Icon } from '../../Icon';
import { api, ApiError, apiUrl, json, type ScreenProps } from '../../platform';
import { Read } from '../../shell/Read';
import { createVoice } from '../chat/personal/voice';
import { manage, part, type Rig } from './api';
import { createVoicePlayback } from './playback';
import { buildName, failure, playable, rigPath, type Build, type Mode } from './rig-runtime';
import { RigStage } from './RigStage';
import css from './characters.module.css';
import style from './rig.module.css';

export function RevisionEditor(props: { id: string; build: string; back: () => void }) {
  const url = () => `${manage}/${part(props.id)}/rig/builds/${part(props.build)}`;
  return <div class={css.content}>
    <button onClick={() => props.back()}><Icon name="back" />キャラクターに戻る</button>
    <Read<{ core_ref: string; status: string }> path={`${url()}/editor-info`}>{info => <>
      <h2>See-through Rig</h2>
      <p class="muted">制作プロジェクトの状態　{info.status}</p>
      <a href={apiUrl(`${url()}/editor/editor.html?model=models/project&coreRef=${encodeURIComponent(info.core_ref)}`)}
        target="_blank" rel="noopener noreferrer">制作側の編集画面を別タブで開く</a>
    </>}</Read>
  </div>;
}

interface PanelProps {
  actor: string; id: string; slug: string; online: boolean; voice: boolean;
  edit: (id: string) => void; registerGuard: ScreenProps['registerGuard'];
  protect: (guard?: () => boolean) => void;
}

export function RigPanel(props: PanelProps) {
  const binding = createMemo(() => props.online && props.actor && JSON.stringify([props.actor, props.id]));
  return <Show keyed when={binding()} fallback={<p role="status">未接続</p>}>
    {_owner => <ModelPanel {...props}/>}
  </Show>;
}

function ModelPanel(props: PanelProps) {
  const [chosen, setChosen] = createSignal<string>();
  const [previous, setPrevious] = createSignal<string | null>();
  const [mode, setMode] = createSignal<Mode>('conversation-v1');
  const [limit, setLimit] = createSignal(8);
  const [ready, setReady] = createSignal(false);
  const [dirty, setDirty] = createSignal(false);
  const [busy, setBusy] = createSignal(false);
  const [notice, setNotice] = createSignal('');
  const [error, setError] = createSignal('');
  const [epoch, setEpoch] = createSignal(0);
  const player = createVoicePlayback();
  const voice = createVoice(() => ({}), () => {}, player);
  const controller = new AbortController();
  const { signal } = controller;
  const path = () => rigPath(props.id);
  let writing = false;
  let reading = false;
  const [snapshot, setSnapshot] = createSignal<Rig>();
  const [productionOpen, setProductionOpen] = createSignal(false);

  async function refresh() {
    if (reading || signal.aborted) return;
    reading = true;
    setError('');
    try {
      const data = await api<Rig>(path(), { signal });
      if (signal.aborted) return;
      if (data.character_id !== props.id || !Array.isArray(data.builds)) throw new Error();
      setSnapshot(data);
    } catch (reason) {
      if (!signal.aborted) {
        setSnapshot(undefined);
        select();
        setError(failure(reason));
      }
    } finally {
      reading = false;
    }
  }


  function canLeave() {
    return !writing && (!dirty() || window.confirm('未保存の再生設定を破棄しますか？'));
  }
  onSettled(() => {
    const off = props.registerGuard(canLeave);
    void refresh();
    props.protect(canLeave);
    const warn = (event: BeforeUnloadEvent) => { if (dirty() || writing) event.preventDefault(); };
    window.addEventListener('beforeunload', warn, { signal });
    return () => {
      off();
      props.protect();
      controller.abort();
      voice.cancel();
      player.clear();
    };
  });

  function select(id?: string, next: Mode = 'conversation-v1') {
    voice.cancel();
    setDirty(false);
    setReady(false);
    setChosen(id);
    setMode(next);
    setEpoch(version => version + 1);
  }

  async function createMutation(action: () => Promise<string>) {
    if (writing || !props.online || !canLeave()) return;
    writing = true;
    setBusy(true);
    setNotice('');
    setError('');
    try {
      const result = await action();
      if (!signal.aborted) {
        setNotice(result);
        await refresh();
      }
    } catch (reason) {
      if (signal.aborted) return;
      if (reason instanceof ApiError && [401, 403].includes(reason.status)) {
        setSnapshot(undefined);
        select();
      }
      setError(failure(reason));
    } finally {
      writing = false;
      if (!signal.aborted) setBusy(false);
    }
  }

  function use(rig: Rig, id: string | null) {
    if (id && !playable(rig.builds.find(build => build.id === id))) return;
    void createMutation(async () => {
      const result = await api<{ success: boolean }>(path() + '/active', { ...json('PUT', { revision: id }), signal });
      if (!result.success) throw new Error();
      setPrevious(rig.active_revision);
      voice.cancel();
      setChosen(id ?? undefined);
      return id ? '使用するモデルを切り替えました。' : '使用版の選択を解除しました。';
    });
  }

  function upload(file: File, kind: 'import' | 'source') {
    const zip = kind === 'import';
    if (!file.size || file.size > (zip ? 64 : 16) * 1024 ** 2 ||
        (zip && !file.name.toLowerCase().endsWith('.zip'))) {
      setError(zip ? '64 MiB 以下のモデル ZIP を選んでください。' : '16 MiB 以下の画像を選んでください。');
      return;
    }
    void createMutation(async () => {
      const body = new FormData();
      body.set('file', file);
      if (zip) {
        const result = await api<Build>(path() + '/import', { method: 'POST', body, signal, timeoutMs: 0 });
        if (!playable(result)) throw new Error();
        select(result.id);
        return '候補を登録しました。';
      }
      const result = await api<{ success: boolean }>(path() + '/source', { method: 'POST', body, signal, timeoutMs: 0 });
      if (!result.success) throw new Error();
      select();
      return '原画を登録しました。';
    });
  }

  function production(action: string) {
    void createMutation(async () => {
      await api(path() + '/builds' + action, { method: 'POST', signal });
      select();
      return '制作の状態を更新しました。';
    });
  }

  const rig = snapshot;
  const active = createMemo(() => rig()?.builds.find(build => build.id === rig()?.active_revision));
  const selected = createMemo(() => rig()?.builds.find(build => build.id === (chosen() ?? rig()?.active_revision)));
  const playerKey = createMemo(() => {
    const build = selected();
    return build && playable(build) ? { build, mode: mode(), epoch: epoch() } : undefined;
  }, { equals: (a, b) => a?.build.id === b?.build.id && a?.mode === b?.mode && a?.epoch === b?.epoch });
  const visible = createMemo(() => rig()?.builds.filter((build, index) =>
    index < limit() || build.id === active()?.id || build.id === selected()?.id));
  const prior = createMemo(() => rig()?.builds.find(build => build.id === previous()));
  const pending = createMemo(() => rig()?.builds.some(build => !['failed','ready','cancelled','canceled'].includes(build.status)));
  return <>
    <Show when={!rig()}>
      <Show when={error()} fallback={<p role="status">登録履歴を読み込み中…</p>}>
        <p role="alert">{error()}</p><button class="outline" onClick={() => void refresh()}>再試行</button>
      </Show>
    </Show>
    <div class={css.fields} style={{ display: rig() ? undefined : 'none' }}>
      <div class={style.bar}>
        <h3>アバターの再生</h3>

      </div>
      <Show when={rig() && error()}><p role="alert">{error()}</p></Show>
      <Show when={notice()}><p role="status">{notice()}</p></Show>
      <Show when={playerKey()} fallback={
        <Show when={selected()} fallback={<p class="muted">モデル未選択</p>}>
          {item => <p role="status">{item().package_available === false ? '保存されたモデルが見つかりません。'
            : item().status === 'ready' ? 'この旧形式のモデルは再生できません。' : 'モデル未完成'}</p>}
        </Show>
      }>{selection => <>
        <div class={style.bar}>
          <strong>{selection().build.id === rig()?.active_revision ? '使用版' : '候補'}　{buildName(selection().build)}</strong>
          <label class={style.mode}>再生モード
            <select value={mode()} disabled={busy()} onChange={event => {
              if (canLeave()) select(selection().build.id, event.currentTarget.value as Mode);
              else event.currentTarget.value = mode();
            }}>
              <option value="conversation-v1">会話</option>
              <option value="comparison-v1">比較（風なし）</option>
            </select>
          </label>
        </div>
        <Show keyed when={selection()}>{key =>
          <RigStage preview character={rig()!.character_id} slug={props.slug} build={key.build.id}
            mode={key.mode} playback={player} state="idle" ready={setReady} dirty={setDirty}
            retry={() => { if (canLeave()) select(key.build.id, key.mode); }}/>}
        </Show>
        <div class={style.bar}>
          <Show when={props.voice}>
            <button type="button" class="outline" disabled={!ready() || busy()}
              onClick={() => void voice.speak('preview', 'こんにちは。今日はどんなお話をしましょうか。', props.slug)}>
              {voice.playingId() ? '試聴を停止' : '声と口パクを確認'}
            </button>
          </Show>
          <Show when={selection().build.id !== rig()?.active_revision}>
            <button type="button" class="primary" disabled={!ready() || busy() || dirty()}
              onClick={() => use(rig()!, selection().build.id)}>確認して使用</button>
          </Show>
        </div>
        <Show when={voice.error()}><p role="alert">{voice.error()}</p></Show>
      </>}</Show>
      <div class={style.bar}>
        <Show when={prior() && playable(prior()) && previous() !== rig()?.active_revision}>
          <button class="outline" disabled={busy() || dirty()} onClick={() => use(rig()!, previous() ?? null)}>前のモデルに戻す</button>
        </Show>
        <Show when={rig()?.active_revision}>
          <button class="outline" disabled={busy() || dirty()} onClick={() => use(rig()!, null)}>
            {rig()?.has_source ? '静止画に戻す' : '使用版の選択を解除'}
          </button>
        </Show>
      </div>
      <label>モデルパッケージを取り込む
        <input type="file" accept=".zip,application/zip" disabled={busy()} onChange={event => {
          const file = event.currentTarget.files?.[0];
          event.currentTarget.value = '';
          if (file) upload(file, 'import');
        }}/>
      </label>
      <Show when={busy()}><p role="status">処理中…</p></Show>
      <div>
        <h3>登録履歴　{rig()?.builds.length}件</h3>
        <For each={visible()} keyed={row => row.id} fallback={<p class="muted">登録済みのモデルはありません。</p>}>{build =>
          <div class={style.version} data-current={build().id === selected()?.id ? 'true' : undefined}>
            <div><strong>{buildName(build())}</strong>
              <small>{build().id === rig()?.active_revision ? '使用中' : build().package_available === false ? 'ファイルなし'
                : playable(build()) ? '準備完了' : build().status === 'ready' ? '旧形式・再生不可'
                : build().status === 'failed' ? '制作失敗' : build().status}</small></div>
            <Show when={playable(build())}>
              <button class="outline" disabled={busy()} aria-label={buildName(build()) + ' をプレビュー'}
                onClick={() => { if (canLeave()) select(build().id); }}>プレビュー</button>
            </Show>
            <Show when={build().has_production_project && rig()?.production_enabled}>
              <button class="outline" disabled={busy()} onClick={() => props.edit(build().id)}>編集画面へ</button>
              <Show when={['failed','cancelled'].includes(build().status)}>
                <button disabled={busy() || !rig()?.provider_ready}
                  onClick={() => production('/' + part(build().id) + '/resume')}>再開</button>
              </Show>
            </Show>
          </div>}
        </For>
        <Show when={limit() < (rig()?.builds.length ?? 0)}>
          <button onClick={() => setLimit(n => n + 16)}>以前の版を表示</button>
        </Show>
      </div>
      <details onToggle={event => setProductionOpen(event.currentTarget.open)}>
        <summary>See-through Rig 制作連携　{rig()?.production_enabled ? rig()?.production_status : '無効'}</summary>
        <Show when={productionOpen()}>
        <label>原画を登録
          <input type="file" accept="image/png,image/jpeg,image/webp" disabled={busy()} onChange={event => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = '';
            if (file) upload(file, 'source');
          }}/>
        </label>
        <Show when={rig()?.production_enabled}>
          <button class="outline" disabled={busy() || pending() || !rig()?.has_source || !rig()?.provider_ready}
            onClick={() => production('')}>原画から制作を依頼</button>
        </Show>
        </Show>
      </details>
    </div>
  </>;
}
