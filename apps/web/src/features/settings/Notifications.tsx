import { createSignal, onSettled, Show, untrack } from 'solid-js';
import { pushAllowed } from '../notifications/push';
import { BrowserPush } from '../notifications/BrowserPush';
import { api, ApiError, autonomous, json, type ScreenProps } from '../../platform';
import { Row, Source, Switch } from './Section';
import { field } from './settingHistory';
import { createAutosave } from './autosave';
import css from './page.module.css';

type Preferences = { task_notification_minutes_before: number; task_notifications_default_enabled: boolean };
const path = '/api/users/me/notification-preferences';
const userSettings = '/api/users/me/settings';
type ReplySettings = { settings: { chat_ask_notifications?: boolean } };
const replyLabel = '返事がいる時に知らせる';

export default function Notifications(props: { screen: ScreenProps }) {
  return (
    <div class={css.rows}>
      <Show when={autonomous(props.screen.capabilities)}>
        <Source<ReplySettings> path={userSettings} label="返事の通知の設定" rows={1}>{(initial, _refresh, patchSource) => {
          const [notify, setNotify] = createSignal(initial.settings.chat_ask_notifications ?? true);
          const save = createAutosave(async () => {
            const value = notify();
            const result = await api<ReplySettings>(userSettings, json('PATCH', { chat_ask_notifications: value }));
            if (result.settings.chat_ask_notifications !== value) {
              throw new ApiError(502, '保存した通知設定を確認できません。');
            }
            return result;
          }, {
            key: 'reply-notifications',
            fingerprint: () => String(notify()),
            initial: untrack(() => String(notify())),
            onSaved: result => {
              saved = result;
              if (!mounted) patchSource(result);
            },
          }, field('返事がいる時に知らせる', notify, setNotify));
          let mounted = true;
          let saved: ReplySettings | undefined;
          onSettled(() => () => {
            mounted = false;
            if (saved) patchSource(saved);
          });
          return <Row label={replyLabel} save={save}>
            <Switch label={replyLabel} checked={notify()} disabled={!props.screen.online || save.blocked()}
              onChange={checked => {
                setNotify(checked);
                queueMicrotask(() => save.change(true));
              }} />
          </Row>;
        }}</Source>
      </Show>
      <Show when={pushAllowed(props.screen.capabilities)}>
        <Row label="ブラウザ通知">
          <BrowserPush screen={props.screen} bare />
        </Row>
      </Show>
      <Source<Preferences> path={path} label="通知設定" rows={2}>{(initial, _refresh, patchSource) => {
        const [enabled, setEnabled] = createSignal(initial.task_notifications_default_enabled);
        const [minutes, setMinutes] = createSignal(String(initial.task_notification_minutes_before));
        let mounted = true;
        let latestSaved: Preferences | undefined;
        onSettled(() => () => {
          mounted = false;
          if (latestSaved) patchSource(latestSaved);
        });
        const snapshot = () => JSON.stringify({
          task_notification_minutes_before: minutes(),
          task_notifications_default_enabled: enabled(),
        });
        const save = createAutosave(async () => {
          const value = Number(minutes());
          if (!minutes() || !Number.isInteger(value) || value < 0) {
            throw new ApiError(400, '0以上の整数を入力してください。');
          }
          const changes = {
            task_notification_minutes_before: value,
            task_notifications_default_enabled: enabled(),
          };
          const result = await api<Preferences>(path, json('PATCH', changes));
          if (
            result.task_notification_minutes_before !== value ||
            result.task_notifications_default_enabled !== changes.task_notifications_default_enabled
          ) {
            throw new ApiError(502, '保存した通知設定を確認できません。');
          }
          return result;
        }, {
          key: 'notifications',
          fingerprint: snapshot,
          initial: untrack(snapshot),
          onSaved: result => {
            latestSaved = result;
            if (!mounted) patchSource(result);
          },
        }, () => {
          const staticOn = enabled(), staticTime = minutes();
          return { label: '新しいタスクの通知', value: [staticOn, staticTime], display: staticOn ? 'オン（' + staticTime + '分前）' : 'オフ（' + staticTime + '分前）',
            restore: () => { setEnabled(staticOn); setMinutes(staticTime); } };
        });
        return (
          <>
            <Row label="新しいタスクの通知" save={save}>
              <Switch
                label="新しいタスクの通知"
                checked={enabled()}
                disabled={!props.screen.online}
                onChange={checked => {
                  setEnabled(checked);
                  queueMicrotask(() => save.change(true));
                }}
              />
            </Row>
            <Row label="タスク開始前の通知" save={save}>
              <input
                name="minutes"
                aria-label="開始の何分前"
                type="number"
                min="0"
                step="1"
                value={minutes()}
                required
                disabled={!props.screen.online}
                onInput={e => { setMinutes(e.currentTarget.value); save.change(); }}
                onCompositionStart={save.onCompositionStart}
                onCompositionEnd={save.onCompositionEnd}
                onBlur={save.onBlur}
              />
              <span class={css.unit}>分前</span>
            </Row>
            <Show when={save.error()}><span role="alert" class={css.sr}>{save.error()}</span></Show>
          </>
        );
      }}</Source>
    </div>
  );
}
