import { createSignal, For, onSettled, Show } from 'solid-js';

import { Icon } from '../../Icon';
import { displayTime, label, type Entry } from '../../workspace';
import { Read, dateTime } from '../../shell/Read';
import type { ScreenProps } from '../../platform';

type Editor = { content: string; busy: boolean; error: string };

export function Detail(props: {
  screen: ScreenProps;
  entry: Entry;
  draft: Editor | null;
  locked: boolean;
  onRemove: () => void;
  onEdit: (value: string) => void;
  onCancel: () => void;
  onSave: () => void;
  onBack: () => void;
}) {
  let detail!: HTMLElement;
  const [origin, setOrigin] = createSignal(false);
  onSettled(() => {
    if (window.matchMedia?.('(max-width: 720px)').matches) detail.focus();
  });

  return (
    <article ref={detail} aria-label="詳細" tabindex="-1">
      <header class="detail-bar">
        <button class="back" onClick={() => props.onBack()} disabled={props.draft?.busy}>
          <Icon name="back" />一覧
        </button>
        <Show when={props.entry.status}>
          <span class="state">{label(props.entry.status)}</span>
        </Show>
        <Show when={props.entry.version !== null && !props.draft}>
          <button disabled={props.locked} class="outline edit" onClick={() => {
            props.onEdit(props.entry.body);
            onSettled(() => { detail.querySelector('textarea')?.focus(); });
          }}>
            <Icon name="edit" />記憶を訂正
          </button>
        </Show>
        <Show when={!props.draft}>
          <button class="delete-memory outline" disabled={props.locked || !props.screen.user?.id}
            onClick={() => props.onRemove()}><Icon name="trash" />削除</button>
        </Show>
      </header>
      <div class="reader">
        <h2>{props.entry.title || '無題'}</h2>
        <dl>
          <Show when={props.entry.updated_at}>
            <div><dt>更新日時</dt><dd>{displayTime(props.entry.updated_at)}</dd></div>
          </Show>
          <Show when={props.entry.source}>
            <div><dt>出典</dt><dd>{label(props.entry.source)}</dd></div>
          </Show>
          <Show when={props.entry.version !== null}>
            <div><dt>版</dt><dd>{props.entry.version}</dd></div>
          </Show>
        </dl>
        <Show when={props.draft} fallback={
          <>
          <div class="body">
            {props.entry.body || '表示する内容がありません。'}
          </div>
          <button class="source" aria-expanded={origin() ? 'true' : 'false'}
            onClick={() => setOrigin(open => !open)}>{origin() ? '出典を閉じる' : '出典を確認'}</button>
          <Show when={origin()}>
            <Evidence entry={props.entry} screen={props.screen} />
          </Show>
          </>
        }>
          {draft => (
            <form class="editor" onSubmit={event => { event.preventDefault(); props.onSave(); }}>
              <label for="memory-edit">記憶の内容</label>
              <textarea id="memory-edit" name="content" required
                value={draft().content}
                onInput={e => props.onEdit(e.currentTarget.value)}
                readonly={draft().busy}
                onKeyDown={e => {
                  if (e.isComposing || draft().busy) return;
                  if (e.key === 'Escape') props.onCancel();
                  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                    e.preventDefault();
                    e.currentTarget.form?.requestSubmit();
                  }
                }}
              />
              <Show when={draft().error}><p role="alert">{draft().error}</p></Show>
              <div class="actions">
                <button type="button" disabled={draft().busy} onClick={() => props.onCancel()}>
                  キャンセル
                </button>
                <button class="primary" disabled={props.locked || !draft().content.trim() || draft().content === props.entry.body}>
                  {draft().busy ? '保存中…' : '訂正を保存'}
                </button>
              </div>
            </form>
          )}
        </Show>
      </div>
    </article>
  );
}

export type { Editor };

interface EvidenceRow {
  id:string;
  scope_type:string;
  scope_id:string;
  user_id:string;
  status:string;
  version:number;
  source_ref?:string;
  created_at?:string;
  expires_at?:string;
  trust_level?:string;
  is_pinned?:boolean;
  evidence_refs?:{label?:string; type?:string; session_id?:string; knowledge_node_id?:string; task_id?:string}[];
}

function Evidence(props:{entry:Entry;screen:ScreenProps}) {
  function eligible(row:EvidenceRow) {
    const owner = props.screen.user?.id;
    return !!owner && row.id === props.entry.id && row.user_id === owner && row.scope_id === owner &&
      row.scope_type === 'user' && row.status === 'active' &&
      (props.entry.version === null || props.entry.version === row.version);
  }
  return (
    <Read<{success:boolean;memory:EvidenceRow}> path={'/api/memories/' + encodeURIComponent(props.entry.id)}>
      {data => (
        <Show when={data.success && eligible(data.memory)} fallback={<p role="alert">記憶の状態が変わりました。一覧を更新してください。</p>}>
          <dl>
            <div><dt>登録日時</dt><dd>{dateTime(data.memory.created_at)}</dd></div>
            <div><dt>期限</dt><dd>{data.memory.expires_at ? dateTime(data.memory.expires_at) : '指定なし'}</dd></div>
            <div><dt>固定</dt><dd>{data.memory.is_pinned ? 'あり' : 'なし'}</dd></div>
            <Show when={data.memory.trust_level}>
              <div><dt>確認状態</dt><dd>{label(data.memory.trust_level ?? '')}</dd></div>
            </Show>
            <Show when={data.memory.source_ref}>
              <div><dt>参照元</dt><dd>{data.memory.source_ref}</dd></div>
            </Show>
          </dl>
          <For each={data.memory.evidence_refs?.filter(ref => ref && typeof ref === 'object')}>
            {ref => (
              <div class="evidence">
                <span>{typeof ref.label === 'string' ? ref.label : typeof ref.type === 'string' ? label(ref.type) : ''}</span>
                <Show when={typeof ref.session_id === 'string' && ref.session_id}>
                  {id => <button class="outline" onClick={() => props.screen.navigate('chat', id())}>会話を開く</button>}
                </Show>
                <Show when={typeof ref.knowledge_node_id === 'string' && ref.knowledge_node_id}>
                  {id => <button class="outline" onClick={() => props.screen.navigate('docs', id())}>Docsを開く</button>}
                </Show>
                <Show when={typeof ref.task_id === 'string' && ref.task_id}>
                  {id => <button class="outline" onClick={() => props.screen.navigate('tasks', id())}>タスクを開く</button>}
                </Show>
              </div>
            )}
          </For>
        </Show>
      )}
    </Read>
  );
}
