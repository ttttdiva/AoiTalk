import { createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { dateTime } from '../../shell/Read';
import { createAutosave } from './autosave';
import { useSettingChange } from './settingHistory';
import { useLoad } from './source';
import { Disclosure, Empty, Row, SkeletonRows, Switch } from './Section';
import css from './page.module.css';
import styles from './SkillSuggestions.module.css';

type Content = {
  description?: string;
  prompt_template?: string;
  aliases?: string[];
  [key: string]: unknown;
};
type Provenance = { title?: string; conversation_count?: number; examples?: string[] };
export type Proposal = {
  id: string;
  status: string;
  target_name: string;
  proposed_content: Content;
  provenance?: Provenance;
  updated_at?: string | null;
  /** 巻き戻すと状態は applied のまま、この日時が入る。 */
  rolled_back_at?: string | null;
};
type Summary = { messages?: number; repeated_tasks?: number; created?: number; excluded_conversations?: number };
export type Detection = {
  enabled: boolean;
  window_days: number;
  min_conversations: number;
  reject_cooldown_days: number;
  last_scan_at: string | null;
  last_status: string | null;
  last_summary: Summary;
  running: boolean;
};

const scanFailures: Record<string, string> = {
  local_llm_not_configured: 'ローカルLLMが設定されていないため、下書きを作れませんでした。',
  local_llm_route_not_local: '下書きに使う接続先がローカルではないため、何も送らずに終えました。',
  local_llm_unavailable: 'ローカルLLMに接続できませんでした。',
  local_llm_error_response: 'ローカルLLMが応答できませんでした。',
  embedding_unavailable: '似た依頼を調べるモデルを使えませんでした。',
};

export function scanResult(status: Detection): string {
  if (status.running) return '確認しています。';
  if (!status.last_scan_at) return 'まだ確認していません。';
  const when = '前回の確認: ' + dateTime(status.last_scan_at);
  if (status.last_status !== 'ok') {
    return when + '。' + (scanFailures[status.last_status ?? ''] ?? '確認できませんでした。');
  }
  const summary = status.last_summary;
  const excluded = summary.excluded_conversations
    ? `、マスキング対象の会話${summary.excluded_conversations}件は使っていません` : '';
  return `${when}。依頼${summary.messages ?? 0}件を確認し、新しい提案は${summary.created ?? 0}件です${excluded}。`;
}

/** 保存できなかった理由を表示する。 */
function failureText(reason: unknown): string {
  if (!(reason instanceof ApiError)) return message(reason);
  if (reason.status === 400) return '保存できません。指示文が空か、認証情報のような文字列が含まれています。';
  if (reason.status === 409) return '同じ呼び出し名のスキルがあるか、内容が先に変わりました。';
  if (reason.status === 404) return 'この提案は見つかりません。';
  return message(reason);
}

const callNames = (name: string, content: Content) =>
  [...(content.aliases ?? []), name].map(value => '/' + value);
const title = (proposal: Proposal) => proposal.provenance?.title || proposal.target_name;
const inUse = (proposal: Proposal) => proposal.status === 'applied' && !proposal.rolled_back_at;

export default function SkillSuggestions(props: { screen: ScreenProps }) {
  const [status, setStatus] = createSignal<Detection>();
  const [proposals, setProposals] = createSignal<Proposal[]>();
  const [loadError, setLoadError] = createSignal('');
  const [error, setError] = createSignal('');
  const [busy, setBusy] = createSignal(false);
  let current: Proposal[] = [];
  let timer: ReturnType<typeof setTimeout> | undefined;
  let alive = true;

  function show(next: Proposal[]) {
    current = next;
    setProposals(next);
  }
  // 変わっていない提案は同じ要素のまま残し、入力中の内容を作り直さない。
  async function loadProposals() {
    const data = await api<{ proposals: Proposal[] }>('/api/skills/proposals?limit=100');
    if (!alive) return;
    show(data.proposals.map(item => {
      const known = current.find(old => old.id === item.id);
      return known && known.status === item.status && known.rolled_back_at === item.rolled_back_at ? known : item;
    }));
  }
  async function loadStatus() {
    const data = await api<{ status: Detection }>('/api/skills/suggestions');
    if (!alive) return;
    setStatus(data.status);
    clearTimeout(timer);
    if (data.status.running) timer = setTimeout(() => void follow(), 2000);
  }
  async function follow() {
    try {
      await loadStatus();
      await loadProposals();
    } catch (reason) { if (alive) setError(message(reason)); }
  }
  async function load() {
    setLoadError('');
    try {
      await Promise.all([loadStatus(), loadProposals()]);
    } catch (reason) { if (alive) setLoadError(message(reason)); }
  }
  useLoad(load);
  onSettled(() => () => { alive = false; clearTimeout(timer); });

  const record = useSettingChange();
  async function saveDetection(enabled: boolean) {
    if (busy() || !props.screen.online) return false;
    setBusy(true);
    setError('');
    try {
      const data = await api<{ status: Detection }>('/api/skills/suggestions/settings', json('PUT', { enabled }));
      if (data.status.enabled !== enabled) throw new Error('検知の設定を保存できませんでした。');
      setStatus(data.status);
      return true;
    } catch (reason) { setError(message(reason)); return false; }
    finally { setBusy(false); }
  }
  async function toggle(enabled: boolean) {
    const before = status();
    if (!before || before.enabled === enabled || !await saveDetection(enabled)) return;
    record('スキル提案の検知', enabled ? 'オン' : 'オフ', redo => untrack(() => saveDetection(redo ? enabled : before.enabled)));
  }
  async function scan() {
    if (busy()) return;
    setBusy(true);
    setError('');
    try {
      await api('/api/skills/suggestions/scan', { method: 'POST' });
      await follow();
    } catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }
  const replace = (next: Proposal) => show(current.map(item => item.id === next.id ? next : item));

  const waiting = () => (proposals() ?? []).filter(item => item.status === 'pending');
  const applied = () => (proposals() ?? []).filter(inUse);
  const closed = () => (proposals() ?? []).filter(item => item.status !== 'pending' && !inUse(item));

  return <>
    <Show when={loadError()}>
      <p role="alert" class={css.sourceError}>
        <span>スキル提案を取得できませんでした。{loadError()}</span>
        <button type="button" class="outline" onClick={() => void load()}>スキル提案を再試行</button>
      </p>
    </Show>
    <Show when={status()} fallback={<Show when={!loadError()}><SkeletonRows rows={2} /></Show>}>{state => <>
      <div class={css.rows}>
        <Row label="よく頼む作業を見つけて提案する">
          <span>直近{state().window_days}日間・会話{state().min_conversations}件以上</span>
          <Switch
            label="よく頼む作業を見つけて提案する"
            checked={state().enabled}
            disabled={busy() || !props.screen.online}
            onChange={enabled => void toggle(enabled)}
          />
        </Row>
        <Row label="確認">
          <button type="button" class="outline" disabled={busy() || state().running || !props.screen.online} onClick={() => void scan()}>今すぐ確認</button>
          <small role="status">{scanResult(state())}</small>
        </Row>
      </div>
    </>}</Show>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={proposals()}>
      <Disclosure
        title={`承認待ち（${waiting().length}件）`}
        headingLevel={4}
        defaultOpen={waiting().length > 0}
        setting="承認待ち スキル 承認 却下"
      >
        <For each={waiting()} fallback={<Empty title="承認待ちの提案はありません" />}>
          {item => <Pending proposal={item} screen={props.screen} changed={replace} />}
        </For>
      </Disclosure>
      <Disclosure
        title={`使えるスキル（${applied().length}件）`}
        headingLevel={4}
        setting="使えるスキル 巻き戻し"
      >
        <For each={applied()} fallback={<Empty title="追加済みのスキルはありません" />}>
          {item => <Applied proposal={item} screen={props.screen} changed={replace} />}
        </For>
      </Disclosure>
      <Show when={closed().length}>
        <Disclosure title={`過去の提案（${closed().length}件）`} setting="過去の提案">
          <For each={closed()}>{item =>
            <p>
              <strong>{title(item)}</strong>{' '}
              <small>
                {item.status === 'rejected' ? '却下' : item.rolled_back_at ? '巻き戻し' : '内容が先に変わったため無効'}
                {item.updated_at ? '・' + dateTime(item.updated_at) : ''}
              </small>
            </p>}
          </For>
        </Disclosure>
      </Show>
    </Show>
  </>;
}

type CardProps = { proposal: Proposal; screen: ScreenProps; changed: (next: Proposal) => void };

function Pending(props: CardProps) {
  // この要素は1件の提案に対応し続けるので、入力値は作成時の内容から始める。
  const initial = untrack(() => props.proposal);
  const source = initial.provenance;
  const path = '/api/skills/proposals/' + encodeURIComponent(initial.id);
  let draft = {
    alias: initial.proposed_content.aliases?.[0] ?? '',
    description: initial.proposed_content.description ?? '',
    prompt: initial.proposed_content.prompt_template ?? '',
  };
  const [shown, setShown] = createSignal(draft);
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  let content = initial.proposed_content;
  const save = createAutosave(async () => {
    const alias = draft.alias.trim().replace(/^\/+/, '');
    const next: Content = {
      ...content,
      description: draft.description,
      prompt_template: draft.prompt,
      aliases: [...(alias ? [alias] : []), ...(content.aliases ?? []).slice(1)],
    };
    try {
      const data = await api<{ proposal: Proposal }>(path, json('PUT', { proposed_content: next }));
      content = data.proposal.proposed_content;
    } catch (reason) {
      // 呼び出し名の重複(409)はその場で直せるので、入力を止めない。
      if (reason instanceof ApiError && [400, 404, 409].includes(reason.status)) throw new ApiError(400, failureText(reason));
      throw reason;
    }
  }, undefined, () => {
    const staticValue = draft;
    return {
      label: 'スキル提案', value: staticValue, display: '編集した内容',
      restore() { draft = staticValue; setShown(draft); },
    };
  });
  const events = { onCompositionStart: save.onCompositionStart, onCompositionEnd: save.onCompositionEnd, onBlur: save.onBlur };
  function edit(key: keyof typeof draft, value: string) {
    draft = { ...draft, [key]: value };
    setShown(draft);
    save.change();
  }

  async function decide(action: 'apply' | 'reject') {
    if (busy() || !props.screen.online) return;
    setBusy(true);
    setError('');
    try {
      // 直した内容を保存できなかったら、古い内容のまま使い始めない。
      if (!await save.flush() && action === 'apply') return;
      const data = await api<{ proposal: Proposal }>(path + '/' + action, { method: 'POST' });
      props.changed(data.proposal);
    } catch (reason) { setError(failureText(reason)); }
    finally { setBusy(false); }
  }

  return <article class={styles.card} aria-label={title(initial)}>
    <header>
      <h5>{title(initial)}</h5>
      <small>{source?.conversation_count ? source.conversation_count + '件の会話' : ''}</small>
    </header>
    <label>呼び出し名
      <span class={styles.call}>
        <span aria-hidden="true">/</span>
        <input {...events} value={shown().alias} disabled={busy()} maxlength="32" placeholder={initial.target_name}
          onInput={e => edit('alias', e.currentTarget.value)} />
      </span>
    </label>
    <label>説明
      <input {...events} class={css.full} value={shown().description} disabled={busy()} maxlength="2000"
        onInput={e => edit('description', e.currentTarget.value)} />
    </label>
    <label><span>指示文</span>
      <textarea {...events} class={css.full} rows="6" value={shown().prompt} disabled={busy()} onInput={e => edit('prompt', e.currentTarget.value)} />
    </label>
    <Show when={source?.examples?.length}>
      <div>
        <small>もとになった依頼</small>
        <ul><For each={source!.examples}>{text => <li>{text}</li>}</For></ul>
      </div>
    </Show>
    <div class={css.inl}>
      <button class="primary" disabled={busy() || !props.screen.online} onClick={() => void decide('apply')}>承認して使う</button>
      <button disabled={busy() || !props.screen.online} onClick={() => void decide('reject')}>却下</button>
    </div>
    <Show when={error() || save.error()}><p role="alert">{error() || save.error()}</p></Show>
  </article>;
}

function Applied(props: CardProps) {
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  async function rollback() {
    if (busy() || !props.screen.online) return;
    if (!window.confirm('「' + title(props.proposal) + '」を巻き戻しますか？呼び出せなくなります。')) return;
    setBusy(true);
    setError('');
    try {
      const data = await api<{ proposal: Proposal }>(
        '/api/skills/proposals/' + encodeURIComponent(props.proposal.id) + '/rollback', { method: 'POST' });
      props.changed(data.proposal);
    } catch (reason) { setError(failureText(reason)); }
    finally { setBusy(false); }
  }
  return <article class={styles.card} aria-label={title(props.proposal)}>
    <header><h5>{title(props.proposal)}</h5></header>
    <p>
      呼び出し名　<For each={callNames(props.proposal.target_name, props.proposal.proposed_content)}>
        {(name, index) => <><Show when={index()}> または </Show><code>{name}</code></>}
      </For>
    </p>
    <p class="muted">{props.proposal.proposed_content.description}</p>
    <div>
      <small>指示文</small>
      <pre>{props.proposal.proposed_content.prompt_template}</pre>
    </div>
    <div class={css.inl}>
      <button disabled={busy() || !props.screen.online} onClick={() => void rollback()}>巻き戻す</button>
    </div>
    <Show when={error()}><p role="alert">{error()}</p></Show>
  </article>;
}
