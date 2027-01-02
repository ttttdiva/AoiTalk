import { createSignal, For, onSettled, Show } from 'solid-js';
import type { components } from '../../openapi';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { createDraft, deleteDraft, DraftNotice } from '../../shell/draft';
import { Read } from '../../shell/Read';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import styles from './owner.module.css';

type Schemas = components['schemas'];
type Agent = Schemas['PersonalAgentOwnerAgentOut'];
type Profile = Schemas['PersonalAgentProfileOut'];
const base = '/api/personal-agents/owner-agent';
const titles:Record<Profile['id'],string> = {
  'personal-finance-reviewer':'個人財務',
  'personal-career-planner':'キャリア',
  'personal-firearms-admin':'期限台帳',
  'personal-ammunition-bookkeeper':'在庫台帳',
};

export default function OwnerAgents(props:ScreenProps) {
  return (
    <main class={styles.page}>
      <div class={styles.head}>
        <h1>個人Agent</h1>
        <button class="outline" onClick={() => props.navigate('settings','memory')}>AI・個人の記憶に戻る</button>
      </div>
      <Show when={props.user?.id && props.capabilities?.profile === 'personal'}>
        <Read<Schemas['PersonalAgentProfilesOut']> path="/api/personal-agents/profiles">
          {profiles => (
            <Read<Schemas['PersonalAgentOwnerAgentsOut']> path={base}>
              {(agents, refresh) => (
                <div class={styles.split}>
                  <RefreshOnReturn run={refresh} />
                  <nav aria-label="個人Agent一覧">
                    <button class="outline" onClick={() => props.navigate('personal-agent')}>新規作成</button>
                    <For each={agents.items}>{agent => (
                      <button aria-current={props.route.id === agent.agent_id ? 'true':undefined}
                        onClick={() => props.navigate('personal-agent',agent.agent_id)}>
                        <strong>{agent.display_name}</strong><span>第{agent.revision_version}版</span>
                      </button>
                    )}</For>
                  </nav>
                  <Show keyed when={props.route}>
                    {route => {
                      const existing = agents.items.find(item => item.agent_id === route.id);
                      return (
                        <Show when={existing || !route.id} fallback={<p role="alert">対象の個人Agentが見つかりません。</p>}>
                          <Editor screen={props} agent={existing} profiles={profiles.items} refresh={refresh} />
                        </Show>
                      );
                    }}
                  </Show>
                </div>
              )}
            </Read>
          )}
        </Read>
      </Show>
    </main>
  );
}

function Editor(props:{screen:ScreenProps;agent:Agent|undefined;profiles:Profile[];refresh:()=>void}) {
  const draftKey = () => 'personal-agent:' + (props.agent?.agent_id ?? 'new');
  const draft = createDraft<{ name: string; profile: string }>({
    key: draftKey,
    actor: () => props.screen.user?.id,
    initial: () => ({ name: props.agent?.display_name ?? '', profile: props.agent?.profile_id ?? '' }),
  });
  const name = () => draft.value().name;
  const profile = () => draft.value().profile;
  const [error, setError] = createSignal('');
  const [busy, setBusy] = createSignal(false);
  const dirty = () => draft.dirty();
  let disposed = false;
  onSettled(() => () => { disposed = true; });
  let pending: { profile_id:Profile['id']; display_name:string; idempotency_key:string } | undefined;
  async function save() {
    if (!dirty() || !name().trim() || busy() || !props.screen.online) return;
    const chosen = props.profiles.find(row => row.id === profile());
    if (!chosen) return;
    if (pending?.display_name !== name().trim() || pending?.profile_id !== chosen.id) {
      pending = {display_name:name().trim(),profile_id:chosen.id,idempotency_key:crypto.randomUUID()};
    }
    const previous = props.agent?.agent_id;
    const owner = props.screen.user?.id;
    const savedKey = draftKey();
    if (!owner) return;
    setBusy(true);
    setError('');
    try {
      const init = json(previous ? 'PATCH':'POST',pending);
      const result = await api<Agent>(previous ? base+'/'+encodeURIComponent(previous) : base,
        {...init, headers:{...init.headers,'X-AoiTalk-Personal-Owner':owner}});
      if (!result?.agent_id || previous && result.agent_id !== previous || result.profile_id !== pending.profile_id) {
        throw new ApiError(502,'保存したAgentを確認できません。');
      }
      pending = undefined;
      deleteDraft('session', owner, savedKey);
      if (disposed) return;
      draft.clear();
      props.refresh();
    } catch (reason) { if (!disposed) setError(message(reason)); }
    finally { if (!disposed) setBusy(false); }
  }
  return (
    <section>
      <form onSubmit={e => {e.preventDefault(); void save();}}>
        <h2>{props.agent ? '個人Agentを編集' : '個人Agentを作成'}</h2>
        <DraftNotice resumed={draft.resumed()} disabled={busy()} onDiscard={() => { draft.discard(); setError(''); }} />
        <label>表示名
          <input name="name" required maxlength="160" autocomplete="off" disabled={busy()} value={name()}
            onInput={event => draft.set(prev => ({ ...prev, name: event.currentTarget.value }))} />
        </label>
        <label>利用するプロフィール
          <select name="profile" required value={profile()} disabled={busy()}
            onChange={event => draft.set(prev => ({ ...prev, profile: event.currentTarget.value }))}>
            <option value="">選択してください</option>
            <For each={props.profiles}>{row => <option value={row.id}>{titles[row.id] || row.id}</option>}</For>
          </select>
        </label>
        <button class="primary" disabled={!dirty() || busy() || !props.screen.online || !name().trim() || !profile()}>
          {busy() ? '保存中…' : '保存'}
        </button>
        <Show when={error()}><p role="alert">{error()}</p></Show>
      </form>
      <Show when={props.agent}>{agent => (
        <>
          <h3>このAgentの会話</h3>
          <Read<Schemas['PersonalAgentOwnerSessionsOut']> path={base+'/sessions?profile_id='+encodeURIComponent(agent().profile_id)}>
            {result => (
              <For each={result.items.filter(row => row.user_id === props.screen.user?.id && row.agent_id === agent().agent_id)}
                fallback={<p class="muted">会話はありません。</p>}>
                {session => <button onClick={() => props.screen.navigate('chat',session.id)}>{session.title}</button>}
              </For>
            )}
          </Read>
        </>
      )}</Show>
    </section>
  );
}
