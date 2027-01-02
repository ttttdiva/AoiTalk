import { For, Show } from 'solid-js';
import { Icon } from '../../Icon';
import { MessageBody } from '../chat/MessageBody';
import { person, stamp, type Person } from './model';
import { Avatar } from './TaskParts';
import css from './TaskDetail.module.css';

export type CommentRow = Person & { id: string; content: string; created_at: string };

export function TaskComments(props: {
  comments: CommentRow[];
  writable: boolean;
  online: boolean;
  value: string;
  busy: boolean;
  error: string;
  onInput: (value: string) => void;
  onSubmit: () => void;
}) {
  return <div class={css.commentSection}>
    <Show when={props.comments.length > 0} fallback={
      <Show when={!props.writable}><p class={css.emptyHint}>なし</p></Show>
    }>
      <div class={css.commentList}>
        <For each={props.comments}>{row => {
          const author = person(row);
          return <div class={css.commentItem}>
            <Avatar name={author}/>
            <div class={css.commentBody}>
              <div class={css.commentHead}>
                <span class={css.commentAuthor}>{author}</span>
                <time class={css.commentTime}>{stamp(row.created_at)}</time>
              </div>
              <MessageBody text={row.content}/>
            </div>
          </div>;
        }}</For>
      </div>
    </Show>
    <Show when={props.writable}>
      <div class={css.commentComposer}>
        <textarea aria-label="コメント" rows={2} placeholder="コメントを入力…" value={props.value}
          disabled={props.busy} onInput={event => props.onInput(event.currentTarget.value)}
          onKeyDown={e => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !e.altKey && !e.isComposing && e.keyCode !== 229) {
              e.preventDefault();
              if (!e.repeat) props.onSubmit();
            }
          }}/>
        <button type="button" class={['primary', css.commentSend]}
          aria-label="コメントを投稿" title="コメントを投稿（Ctrl＋Enter / ⌘＋Enter）"
          aria-keyshortcuts="Control+Enter Meta+Enter"
          disabled={!props.value.trim() || props.busy || !props.online}
          onClick={() => props.onSubmit()}>
          <Icon name="send"/>
        </button>
      </div>
      <Show when={props.error}><p role="alert">{props.error}</p></Show>
    </Show>
  </div>;
}
