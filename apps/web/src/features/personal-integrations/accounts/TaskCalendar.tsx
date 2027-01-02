import { createSignal, Show, untrack } from 'solid-js';
import { pathId, schedule, type TaskDetail, type Workspace } from '../../tasks/model';
import { type CalendarSettings, createAccount, IntegrationError, personalActor } from '../account';
import { services } from '../oauth';
import { validateSettings } from './Options';
import { eventLink, eventTemplate } from './task-event';
import local from './accounts.module.css';

interface Props {ctx:Workspace;task:TaskDetail}
interface EventReply {event_id?:string|null;html_link?:string|null;calendar_id:string}

export default function TaskCalendar(props:Props) {
  return <Show when={personalActor(props.ctx)} keyed>{actor =>
    <Show when={JSON.stringify([props.task.id,props.task.updated_at])} keyed>{_version =>
      <Action ctx={props.ctx} task={props.task} actor={actor} />
    }</Show>
  }</Show>;
}

function Action(props:Props & {actor:string}) {
  const account = createAccount(() => props.ctx,untrack(() => props.actor));
  const [open,setOpen] = createSignal(false);
  const [settings,setSettings] = createSignal<CalendarSettings>();
  const [direct,setDirect] = createSignal(false);
  const [details,setDetails] = createSignal(false);
  const [result,setResult] = createSignal<EventReply>();
  const [uncertain,setUncertain] = createSignal(false);
  const disabled = () => !props.ctx.online || account.busy() || account.expired();
  const canSubmit = () => !!settings()?.configured && !!settings()?.connected;
  const template = () => eventTemplate(props.task,details());
  const latestTask = async (current:TaskDetail) => {
    const latest = await account.request<TaskDetail>('/api/tasks/' + pathId(current.id));
    if (latest.id !== current.id || latest.updated_at !== current.updated_at || latest.title !== current.title ||
        latest.start_at !== current.start_at || latest.end_at !== current.end_at || latest.all_day !== current.all_day) {
      throw new IntegrationError('タスクが変更されました。詳細を読み直してから登録してください。');
    }
    return latest;
  };
  async function readSettings() {
    const current = await account.request<CalendarSettings>(services.calendar.root+'/settings');
    validateSettings(current,'calendar');
    return current;
  }
  function toggle() {
    if (disabled()) return;
    if (open()) { setOpen(false); return; }
    setOpen(true);
    if (result() || !template()) return;
    setSettings();
    void account.run(async () => {
      const current = await readSettings();
      setSettings(current);
      setDirect(current.configured && current.connected && current.default_action === 'create_event');
      return '';
    },false);
  }
  function create() {
    if (disabled() || !canSubmit() || !template() || uncertain() || result()) return;
    const chosen = settings()!;
    const displayed = props.task;
    if (!window.confirm('「' + props.task.title + '」のタイトル・日時・通知・タスクIDをGoogleに送信し、新しい予定を1件登録しますか？ 自動同期済みの場合は重複します。')) return;
    void account.run(async () => {
      const current = await readSettings();
      if (!current.connected || !current.configured || current.email !== chosen.email || current.calendar_id !== chosen.calendar_id) {
        setSettings(current);
        setDirect(false);
        throw new IntegrationError('接続先が変わりました。設定を確認してから登録してください。');
      }
      const task = await latestTask(displayed);
      setUncertain(true);
      const reply = await account.request<EventReply>('/api/tasks/' + pathId(task.id) + '/google-calendar-event',{method:'POST'});
      if (!reply?.event_id || reply.calendar_id !== chosen.calendar_id) {
        throw new IntegrationError('登録結果を確認できません。Google カレンダーを確認してください。');
      }
      setUncertain(false);
      setResult(reply);
      return '予定を登録しました。';
    });
  }
  function prepare() {
    if (disabled() || !template()) return;
    const displayed = props.task;
    const includeDetails = details();
    void account.run(async () => {
      const popup = window.open('about:blank','_blank');
      if (!popup) throw new IntegrationError('ポップアップを許可してから再度お試しください。');
      try {
        popup.opener = null;
        const url = eventTemplate(await latestTask(displayed), includeDetails);
        if (!url || popup.closed || !account.active()) throw new IntegrationError('予定の内容を確認できませんでした。');
        popup.location.replace(url);
      } catch (reason) {
        popup.close();
        throw reason;
      }
      return 'Googleの予定作成画面を開きました。';
    });
  }
  return <>
    <button class="outline" disabled={disabled()} aria-expanded={open() ? 'true' : 'false'} onClick={toggle}>
      Google カレンダーに追加
    </button>
    <Show when={open() && !account.expired()}>
      <section class={local.task} aria-label="Google カレンダーへの登録">
        <Show when={template()} fallback={<p>開始日・期限が未設定です。</p>}>
          <p>{schedule(props.task)}{props.task.recurrence_rule ? '（この予定のみ）' : ''}</p>
          <Show when={settings() && !result() && !uncertain()}>
            <div>
              <Show when={canSubmit()}>
                <label class={local.choice}><input type="checkbox" disabled={disabled()} checked={direct()}
                  onChange={e => setDirect(e.currentTarget.checked)}/>接続先に直接登録</label>
              </Show>
              <button class="outline" disabled={account.busy()} onClick={() => props.ctx.navigate('settings','connections','calendar')}>連携設定</button>
            </div>
            <Show when={direct() && canSubmit()} fallback={<>
              <label class={local.choice}><input type="checkbox" disabled={disabled()} checked={details()}
                onChange={e => setDetails(e.currentTarget.checked)}/>説明・プロジェクト名・通知も含める</label>
              <button class="primary" disabled={disabled()} onClick={prepare}>Googleで予定を確認</button>
            </>}>
              <p>{settings()?.email || '接続先'}　{settings()?.calendar_id === 'primary' ? 'メイン カレンダー' : settings()?.calendar_id}</p>
              <button class="primary" disabled={disabled()} onClick={create}>予定を1件登録</button>
            </Show>
          </Show>
          <Show when={uncertain() && !account.busy()}>
            <p role="alert">Google カレンダーの登録結果が未確認です。</p>
            <button class="outline" onClick={() => setUncertain(false)}>未登録であることを確認しました</button>
          </Show>
          <Show when={eventLink(result()?.html_link)} keyed>{url =>
            <a href={url} target="_blank" rel="noopener noreferrer">登録済みの予定を開く</a>
          }</Show>
        </Show>
        <Show when={account.busy()}><p role="status">確認しています…</p></Show>
        <Show when={account.error()}><p role="alert">{account.error()}</p></Show>
        <Show when={account.notice()}><p role="status">{account.notice()}</p></Show>
      </section>
    </Show>
  </>;
}
