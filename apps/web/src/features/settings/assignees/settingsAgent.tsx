import { createMemo, createSignal, For, Show } from 'solid-js';

import { api, ApiError, json, type ScreenProps } from '../../../platform';
import { action, createQuery, operationKey } from '../../operations/async';
import { agentPath, myAgents, segment, type Agent, type Revision, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { Field, Labeled, Section, Toggle } from '../../operations/parts';
import { ActionState, ReadState } from '../../operations/shared';
import { createKept } from './kept';

type Tool = Schema['AgentToolCatalogItem'];
type Edit = Partial<Schema['CreateRevisionRequest']>;
/** 秘書と司書の権限と道具は、名簿の担当として保存されている。 */
const slugs: Record<string, string> = { secretary: 'ops-task-recorder', librarian: 'ops-librarian' };
export const hasAgent = (role: string) => Object.hasOwn(slugs, role);
export function agentFor(list: readonly Agent[], role: string, user: string | undefined) {
  const slug = slugs[role];
  if (!slug) return undefined;
  const rows = myAgents([...list], user).filter(row => row.state !== 'retired' && (row.slug === slug || row.slug?.startsWith(slug + '-')));
  return rows.find(row => row.slug === slug) ?? rows[0];
}

/** 変えた項目だけを新しい版にする。残りは前の版から引き継がれる。 */
export function makeRevision(base: Revision, edits: Edit, tools: readonly Tool[], key: (value: unknown) => string): Schema['CreateRevisionRequest'] {
  if (edits.capability_ceiling || edits.tool_ids) {
    const allowed = new Set(edits.capability_ceiling ?? base.capability_ceiling);
    const selected = new Set(edits.tool_ids ?? base.tool_ids ?? []);
    const missing = tools.filter(tool => selected.has(tool.id) && tool.requires_capabilities.some(id => !allowed.has(id)));
    if (missing.length) throw new ApiError(422, '次のツールに必要な権限が足りません：' + missing.map(tool => tool.label).join('、'));
  }
  const result = { version: base.version + 1, ...edits };
  return { ...result, idempotency_key: key(result) };
}

export function createAgent(screen: () => ScreenProps, role: () => string | undefined) {
  const list = createQuery<Schema['AgentIdentityListResponse']>(() => role() ? '/api/agents?limit=200' : undefined);
  const agent = createMemo(() => { const name = role(); return name ? agentFor(list.data()?.agents ?? [], name, screen().user?.id) : undefined; });
  const id = createMemo(() => agent()?.id);
  const revisions = createQuery<Schema['AgentRevisionListEnvelope']>(() => { const key = id(); return key && agentPath(key) + '/revisions?limit=1'; });
  const latest = createMemo(() => revisions.data()?.revisions[0]);
  const editable = createQuery<Schema['EditableAgentRevision']>(() => {
    const row = latest(), key = id();
    return row && key ? agentPath(key) + '/revisions/' + segment(row.id) + '/editable' : undefined;
  });
  const text = createMemo(() => {
    const row = latest(), detail = editable.data();
    return row && detail?.revision_id === row.id && detail.version === row.version && detail.content_hash === row.content_hash ? detail.operational_instructions : undefined;
  });
  const key = operationKey();
  async function publish(edits: Edit, tools: readonly Tool[] = []) {
    const base = latest(), row = agent();
    if (!base || !row) throw new ApiError(409, '担当の設定を読み取れていません。再取得してください。');
    const body = makeRevision(base, edits, tools, key.claim);
    const result = await api<Schema['AgentRevisionEnvelope']>(agentPath(row.id) + '/revisions', json('POST', body));
    if (result.revision?.agent_id !== row.id || result.revision.version !== body.version) throw new ApiError(502, '保存結果を確認できませんでした。');
    key.clear();
    return result.revision;
  }
  return { list, agent, latest, revisions, editable, text, publish, busy: () => list.busy() || revisions.busy() || editable.busy(),
    error: () => list.error() || revisions.error() || editable.error(), ready: () => !!list.data(),
    reload: () => { void list.reload(); void revisions.reload(); void editable.reload(); } };
}
export type RoleAgent = ReturnType<typeof createAgent>;

export function AgentLimits(props: { screen: ScreenProps; agent: RoleAgent }) {
  const [tools, setTools] = createSignal(false);
  const work = action();
  function toggle(on: boolean) {
    const row = props.agent.agent();
    if (!row || !props.screen.online) return;
    function saved(reply: { agent?: Agent }) {
      if (reply.agent?.id !== row!.id || reply.agent.permission_controls_enabled !== on) work.setError('保存結果を確認できませんでした。');
      void props.agent.list.reload();
    }
    void work.run(() => api<{ agent?: Agent }>(agentPath(row.id) + '/permission-controls', json('PATCH', { permission_controls_enabled: on })), saved);
  }
  return <>
    <ReadState busy={props.agent.busy()} error={props.agent.error()} retry={props.agent.reload} present={props.agent.ready()} />
    <Show when={props.agent.agent()} fallback={<Show when={props.agent.ready()}><p class={css.dimt}>この役割の権限とツールは、まだ登録されていません。</p></Show>}>{row => <>
      <div class={css.form}>
        <Field name="権限の上限">
          <Toggle on={row().permission_controls_enabled} label="権限の上限" disabled={work.busy() || !props.screen.online} change={toggle} />
        </Field>
        <Field name="利用ツール">
          <span>{props.agent.latest() ? props.agent.latest()!.tool_ids ? props.agent.latest()!.tool_ids!.length + '個' : '制限なし' : ''}</span>
          <button type="button" class={css.btn} disabled={!props.agent.latest()} aria-expanded={tools() ? 'true' : 'false'} onClick={() => setTools(true)}>編集</button>
        </Field>
      </div>
      <ActionState state={work} />
      <Show when={tools() && props.agent.latest()?.id} keyed>{_id => <ToolForm {...props} base={props.agent.latest()!} close={() => setTools(false)} />}</Show>
    </>}</Show>
  </>;
}

function ToolForm(props: { screen: ScreenProps; agent: RoleAgent; base: Revision; close: () => void }) {
  const catalog = createQuery<Schema['AgentToolCatalogResponse']>(() => '/api/agent-tools/catalog');
  const kept = createKept<{ tool_ids?: string[]; capability_ceiling?: string[] }>(() => props.screen, () => 'tools:' + props.base.id, () => ({}));
  const edits = kept.value, setEdits = kept.set;
  const [word, setWord] = createSignal('');
  const work = action();
  const selected = () => edits().tool_ids ?? props.base.tool_ids ?? [];
  const ceiling = () => edits().capability_ceiling ?? props.base.capability_ceiling;
  const list = createMemo(() => catalog.data()?.tools ?? []);
  const shown = createMemo(() => list().filter(tool => [tool.label, tool.id, tool.description].join(' ').toLocaleLowerCase().includes(word().trim().toLocaleLowerCase())));
  const capabilities = createMemo(() => [...new Set(list().flatMap(tool => tool.requires_capabilities))]);
  const flip = (values: readonly string[], id: string) => values.includes(id) ? values.filter(value => value !== id) : [...values, id];
  function save() {
    const next = edits(), tools = list(), { publish } = props.agent;
    function saved() { kept.clear(); props.agent.reload(); props.close(); }
    void work.run(kept.send(() => publish(next, tools)), saved);
  }
  return <form class={[css.item, css.pb]} onSubmit={e => { e.preventDefault(); save(); }}>
    <kept.Notice />
    <ReadState busy={catalog.busy()} error={catalog.error()} retry={() => void catalog.reload()} />
    <Show when={catalog.data()}>
      <Labeled name="利用ツール"><input class={css.tin} type="search" placeholder="名前や説明で探す" value={word()} onInput={e => setWord(e.currentTarget.value)} /></Labeled>
      <div class={css.tb}><For each={shown()} fallback={<p class={css.dimt}>一致するツールはありません。</p>}>{tool =>
        <label class={css.ck}><input type="checkbox" checked={selected().includes(tool.id)} onChange={() => setEdits(old => ({ ...old, tool_ids: flip(selected(), tool.id) }))} />
          <span>{tool.label}</span></label>}</For></div>
      <Section title="使える権限">
        <div class={css.chips}><For each={capabilities()}>{id =>
          <label class={css.ck}><input type="checkbox" checked={ceiling().includes(id)} onChange={() => setEdits(old => ({ ...old, capability_ceiling: flip(ceiling(), id) }))} />
            <span>{list().find(tool => tool.id === id)?.label ?? id}</span></label>}</For></div>
      </Section>
    </Show>
    <ActionState state={work} />
    <div class={css.opts}>
      <button type="button" class={css.btn} disabled={work.busy()} onClick={() => { kept.clear(); props.close(); }}>キャンセル</button>
      <button type="submit" class={css.go} disabled={work.busy() || !props.screen.online || !Object.keys(edits()).length}>{work.busy() ? '保存中…' : '保存'}</button>
    </div>
  </form>;
}
