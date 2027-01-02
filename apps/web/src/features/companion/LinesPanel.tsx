import { createMemo, createSignal, For, onCleanup, Show } from 'solid-js';
import { apiUrl, message } from '../../platform';
import {
  addCompanionLine,
  configureCompanionLines,
  deleteCompanionLine,
  makeCompanionLines,
  type CompanionLineItem,
  type CompanionLinesPayload,
} from './lines';
import css from './room.module.css';

const ORIGIN_LABEL: Record<CompanionLineItem['origin'], string> = {
  seed: '基本',
  generated: '生成',
  user: '追加',
};

export function LinesPanel(props: {
  character: string;
  data: CompanionLinesPayload | null;
  reload: () => Promise<void>;
  preview: (line: CompanionLineItem) => void;
}) {
  const [sceneKey, setSceneKey] = createSignal('touch.head.first');
  const [draft, setDraft] = createSignal('');
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [playingId, setPlayingId] = createSignal('');
  let player: HTMLAudioElement | undefined;

  const stop = () => {
    if (player) {
      player.pause();
      player.currentTime = 0;
      player = undefined;
    }
    setPlayingId('');
  };
  onCleanup(stop);

  const scenes = createMemo(() => (props.data?.scenes ?? []).filter(scene => !scene.key.startsWith('r18.')));
  const currentScene = createMemo(() => scenes().find(s => s.key === sceneKey()) ?? scenes()[0]);
  const visible = createMemo(() => {
    const key = currentScene()?.key;
    return (props.data?.lines ?? []).filter(item => item.scene === key);
  });

  async function toggleGenerate(next: boolean) {
    setBusy(true);
    setError('');
    try {
      await configureCompanionLines(props.character, next);
      await props.reload();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function makeNow() {
    const scene = currentScene();
    if (!scene || scene.fixed) return;
    setBusy(true);
    setError('');
    try {
      await makeCompanionLines(props.character, scene.key);
      await props.reload();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function addLine(e: SubmitEvent) {
    e.preventDefault();
    const text = draft().trim();
    const scene = currentScene();
    if (!text || !scene) return;
    setBusy(true);
    setError('');
    try {
      await addCompanionLine(props.character, scene.key, text);
      setDraft('');
      await props.reload();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function removeLine(id: string) {
    if (playingId() === id) stop();
    setBusy(true);
    setError('');
    try {
      await deleteCompanionLine(id);
      await props.reload();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  function playLine(item: CompanionLineItem) {
    if (playingId() === item.id) {
      stop();
      return;
    }
    stop();
    props.preview(item);
    const audio = new Audio(apiUrl(`/api/companion/lines/${encodeURIComponent(item.id)}/voice`));
    player = audio;
    setPlayingId(item.id);
    audio.addEventListener('ended', () => {
      if (player === audio) stop();
    });
    audio.addEventListener('error', () => {
      if (player === audio) {
        stop();
        setError('音声を再生できません。');
      }
    });
    void audio.play().catch(() => {
      if (player === audio) stop();
    });
  }

  return (
    <div class={css.linesPanel}>
      <section class={css.group}>
        <h3>生成</h3>
        <div class={css.choice} data-count="2" role="group" aria-label="生成">
          <button
            type="button"
            aria-pressed={props.data?.generate ? 'true' : 'false'}
            disabled={busy() || !props.data}
            onClick={() => void toggleGenerate(true)}
          >
            <span>入</span>
          </button>
          <button
            type="button"
            aria-pressed={props.data && !props.data.generate ? 'true' : 'false'}
            disabled={busy() || !props.data}
            onClick={() => void toggleGenerate(false)}
          >
            <span>切</span>
          </button>
        </div>
        <div class={css.linesMeta}>
          <span>{props.data?.model ?? '未生成'}</span>
          <Show when={props.data?.making}>
            <span>作成中</span>
          </Show>
        </div>
        <button
          type="button"
          class={css.wide}
          disabled={busy() || !props.data?.generate || !currentScene() || currentScene()?.fixed}
          onClick={() => void makeNow()}
        >
          <span>いま作る</span>
        </button>
        <Show when={props.data?.note}>
          {note => <small>{note()}</small>}
        </Show>
      </section>

      <section class={css.group}>
        <h3>場面</h3>
        <select
          class={css.sceneSelect}
          aria-label="場面"
          value={currentScene()?.key ?? ''}
          onChange={e => setSceneKey(e.currentTarget.value)}
        >
          <For each={scenes()}>
            {scene => (
              <option value={scene.key}>
                {scene.group} / {scene.label} ({scene.active})
              </option>
            )}
          </For>
        </select>
      </section>

      <form class={css.linesAdd} onSubmit={addLine}>
        <input
          type="text"
          maxlength={80}
          value={draft()}
          placeholder="セリフを追加"
          aria-label="セリフを追加"
          onInput={e => setDraft(e.currentTarget.value)}
        />
        <button type="submit" disabled={busy() || !draft().trim() || !currentScene()}>
          <span>追加</span>
        </button>
      </form>

      <Show when={error()}>
        <small role="alert">{error()}</small>
      </Show>

      <section class={css.group}>
        <h3>一覧 ({visible().length})</h3>
        <ul class={css.linesList}>
          <For each={visible()}>
            {item => (
              <li class={css.lineRow}>
                <div class={css.lineText}>
                  <span>{item.text}</span>
                  <small>{ORIGIN_LABEL[item.origin]}{item.used_count ? `・${item.used_count}回` : ''}</small>
                </div>
                <div class={css.lineActions}>
                  <button
                    type="button"
                    aria-pressed={playingId() === item.id ? 'true' : 'false'}
                    onClick={() => playLine(item)}
                  >
                    <span>{playingId() === item.id ? '停止' : '再生'}</span>
                  </button>
                  <button
                    type="button"
                    disabled={busy()}
                    onClick={() => void removeLine(item.id)}
                  >
                    <span>削除</span>
                  </button>
                </div>
              </li>
            )}
          </For>
        </ul>
      </section>
    </div>
  );
}
