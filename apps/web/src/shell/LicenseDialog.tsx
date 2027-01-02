import { For, onSettled } from 'solid-js';
import { CORE_THIRD_PARTY_NOTICES, type ThirdPartyNotice } from './licenses';
// edition:personal begin voice
import { LOCAL_TTS_THIRD_PARTY_NOTICES } from '../features/local-tts/licenses';
// edition:personal end voice
import styles from './shell.module.css';

const NOTICES: readonly ThirdPartyNotice[] = [
  // edition:personal begin voice
  ...LOCAL_TTS_THIRD_PARTY_NOTICES,
  // edition:personal end voice
  ...CORE_THIRD_PARTY_NOTICES,
];

export function LicenseDialog(props: { close: () => void }) {
  let dialog!: HTMLDialogElement;

  onSettled(() => {
    if (!dialog.open) dialog.showModal();
  });

  return (
    <dialog
      ref={dialog}
      class={styles.modal}
      aria-label="オープンソースライセンス"
      onCancel={e => {
        e.preventDefault();
        props.close();
      }}
      onClick={e => {
        if (e.target === dialog) props.close();
      }}
    >
      <header style={{ display: 'flex', 'justify-content': 'space-between', 'align-items': 'center', gap: '12px' }}>
        <h2 style={{ margin: 0 }}>オープンソースライセンス・帰属表記</h2>
        <button type="button" class="outline" onClick={() => props.close()}>
          閉じる
        </button>
      </header>
      <ul style={{ display: 'grid', gap: '10px', 'padding-left': '18px', 'max-height': '60vh', overflow: 'auto' }}>
        <For each={NOTICES}>
          {item => (
            <li>
              <strong>{item.name}</strong>（{item.license} / {item.copyright}）
              <a href={item.url} target="_blank" rel="noopener noreferrer">
                {item.url}
              </a>
            </li>
          )}
        </For>
      </ul>
    </dialog>
  );
}
