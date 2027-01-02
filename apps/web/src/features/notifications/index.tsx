import { createEffect, createSignal, For, merge, onSettled, Show } from 'solid-js';
import { Icon } from '../../Icon';
import { PersonNotice } from '../chat/person';
import { BrowserPush } from './BrowserPush';
import { changed } from './push';
import { isCapture, validId, type InboxRecord } from './capture';
import { CaptureReview } from './CaptureReview';
import { api, autonomous, message, type ScreenProps } from '../../platform';
import { dateTime, Read } from '../../shell/Read';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import styles from './notifications.module.css';

type Notification = InboxRecord & {
  id: string;
  title: string;
  message: string;
  notification_type?: string;
  project_id?: string | null;
  task_id?: string | null;
  read_at: string | null;
  delivered_at?: string;
  created_at: string;
  status: string;
  payload?: Record<string, unknown> | null;
};

type NotificationsContentProps = ScreenProps & {
  mode?: 'page' | 'popup';
  onClose?: (restoreFocus?: boolean) => void;
};

function target(item: Notification, work:boolean) {
  if (isCapture(item)) return {title:'ナレッジ候補を確認', section:'notifications', id:item.id};
  if (work && validId(item.payload?.chat_id)) return {title:'チャットを開く', section:'work', id:item.payload.chat_id};
  if (item.task_id) return {title:'タスクを開く', section:'tasks', id:item.task_id};
  if (work && validId(item.payload?.card_id)) return {title:'チャットを開く', section:'work', id:item.payload.card_id};
  const sessionId = item.payload?.session_id;
  if (typeof sessionId === 'string') return {title:'会話を開く', section:'chat', id:sessionId};
  if (item.project_id) return {title:'プロジェクトを開く', section:'projects', id:item.project_id};
}

export function NotificationsContent(props: NotificationsContentProps) {
  const isPopup = () => props.mode === 'popup';
  const [unread, setUnread] = createSignal(false);
  const [revision, setRevision] = createSignal(0);
  const [captureId, setCaptureId] = createSignal<string | null>(null);
  onSettled(() => {
    const reload = () => setRevision(v => v + 1);
    window.addEventListener(changed, reload);
    window.addEventListener('online', reload);
    return () => {
      window.removeEventListener(changed, reload);
      window.removeEventListener('online', reload);
    };
  });
  function navigateTo(section: string, id?: string, sub?: string) {
    props.navigate(section, id, sub);
    if (isPopup()) props.onClose?.(false);
  }
  const screen: ScreenProps = merge(props, { navigate: navigateTo });
  // Resolve deep links against the signed-in inbox, never a URL in the push payload.
  createEffect(() => (isPopup() || props.route.section !== 'notifications' ? undefined : props.route.id), id => {
    setCaptureId(null);
    if (!validId(id)) return;
    const controller = new AbortController();
    api<Notification[]>('/api/notifications?notification_id=' + encodeURIComponent(id),
      {signal: controller.signal}).then(items => {
        const item = Array.isArray(items) ? items.find(row => row.id === id) : undefined;
        if (!item || item.status === 'cancelled' || controller.signal.aborted) return;
        if (item.notification_type === 'chat_ask' && autonomous(props.capabilities)) navigateTo('today');
        if (isCapture(item)) setCaptureId(id);
      }).catch(() => { /* the list below still shows the inbox */ });
    return () => controller.abort();
  });
  const [saving, setSaving] = createSignal(false);
  const [error, setError] = createSignal('');
  async function mark(id: string | null, refresh: () => void) {
    if (saving() || !props.online) return;
    if (!id && !window.confirm('既読にできるすべての通知を既読にしますか？')) return;
    setSaving(true);
    setError('');
    try {
      const path = id ? '/api/notifications/' + encodeURIComponent(id) + '/read' : '/api/notifications/read-all';
      const row = await api<{ id?: string; read_at?: string; success?: boolean }>(path, {method:'POST'});
      if (id ? row.id !== id || !row.read_at : !row.success) throw new Error();
      refresh();
    } catch (reason) {
      setError(message(reason));
    } finally {
      setSaving(false);
    }
  }
  function openTarget(item: Notification, to: { title: string; section: string; id: string }) {
    if (isPopup() && isCapture(item)) {
      setCaptureId(item.id);
      return;
    }
    navigateTo(to.section, to.id);
  }
  const content = () => (
    <>
      <RefreshOnReturn blocked={saving() || !!captureId()} run={() => setRevision(v => v + 1)} />
      <BrowserPush screen={screen} />
      <Show keyed when={captureId()}>
        {id => <CaptureReview screen={screen} id={id} close={() => {
          setCaptureId(null);
          setRevision(v => v + 1);
          if (!isPopup()) props.navigate('notifications');
        }} />}
      </Show>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <Read<Notification[]> reload={revision()} path={'/api/notifications?unread_only=' + unread()}>
        {(records, refresh) => {
          const items = records.filter(item => item.notification_type !== 'chat_ask');
          const replies = () => autonomous(props.capabilities) &&
            (props.work?.asks().length ?? records.length - items.length);
          return <div class={styles.results} data-motion={isPopup() ? 'reveal' : undefined}>
            <div class={styles.row}>
              <span class="muted">{items.length ? '通知 '+items.length+'件' : '通知はありません'}</span>

              <button disabled={!props.online || saving() || !items.some(i => !i.read_at && !isCapture(i))}
                onClick={() => { void mark(null, refresh); }}>すべて既読にする</button>
            </div>
            <Show when={replies()}>
              <button class={styles.today} onClick={() => navigateTo('today')}>返事がいる {replies()}件を「今日」で確認</button>
            </Show>
            <For each={items}>
              {item => (
                <article class={styles.item}>
                  <div class={styles.row}>
                    <Show when={typeof item.payload?.sender_id === "string" && typeof item.payload?.session_id === "string" && typeof item.payload?.sender_display_name === "string"}><PersonNotice session={String(item.payload?.session_id)} id={String(item.payload?.sender_id)} name={String(item.payload?.sender_display_name)}/></Show><strong>{item.title}</strong>
                    <span>{dateTime(item.delivered_at ?? item.created_at)}</span>
                    <Show when={!item.read_at}><span class={styles.fresh}>未読</span></Show>
                  </div>
                  <p>{item.message}</p>
                  <div class={styles.row}>
                    <Show when={target(item,autonomous(props.capabilities))}>{to => (
                      <button class="outline" onClick={() => openTarget(item, to())}>{to().title}</button>
                    )}</Show>
                    <Show when={!item.read_at && !isCapture(item)}>
                      <button disabled={!props.online || saving()} onClick={() => { void mark(item.id, refresh); }}>既読にする</button>
                    </Show>
                  </div>
                </article>
              )}
            </For>
          </div>;
        }}
      </Read>
    </>
  );
  return (
    <Show
      when={isPopup()}
      fallback={
        <main class={styles.notices}>
          <header>
            <h1>通知</h1>
            <label><input type="checkbox" checked={unread()} onChange={e => setUnread(e.currentTarget.checked)} />未読のみ</label>
            <button class="outline" onClick={() => navigateTo('settings', 'notifications')}>通知設定</button>
          </header>
          {content()}
        </main>
      }
    >
      <section class={`${styles.notices} ${styles.popup}`}>
        <header>
          <h2>通知</h2>
          <label><input type="checkbox" checked={unread()} onChange={e => setUnread(e.currentTarget.checked)} />未読のみ</label>
          <button type="button" class="outline" onClick={() => navigateTo('settings', 'notifications')}>通知設定</button>
          <Show when={props.onClose}>
            {close => (
              <button type="button" class={styles.close} aria-label="閉じる" title="閉じる (Esc)"
                onClick={() => close()(true)}>
                <Icon name="close" />
              </button>
            )}
          </Show>
        </header>
        <div class={styles.popupBody}>
          {content()}
        </div>
      </section>
    </Show>
  );
}

export default function Notifications(props: ScreenProps) {
  return <NotificationsContent {...props} mode="page" />;
}
