import { createSignal, For, Show } from 'solid-js';
import { api, ApiError, type ScreenProps } from '../../platform';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import css from '../settings/page.module.css';
import { Disclosure, Empty, ServiceState, Source, StatusBadge, Table } from '../settings/Section';
import { createCommand, Result, ServiceRow } from '../settings/Connections';

type Context = { screen: ScreenProps };
type Server = { name: string; status: string };
const mcpRoot = '/api/mcp/servers';

export default function Mcp(props: Context) {
  const [enabled, setEnabled] = createSignal<boolean>();
  const [reloadCount, setReloadCount] = createSignal(0);
  const command = createCommand();
  const toolsPath = (name: string) => mcpRoot + '/' + encodeURIComponent(name);

  function onServiceChanged(next: boolean, initial = false) {
    setEnabled(next);
    if (!initial && next) setReloadCount(n => n + 1);
  }

  async function restart(server: Server, refresh: () => void) {
    if (props.screen.user?.role !== 'admin' || !props.screen.online || !window.confirm(
      '「' + server.name + '」を再起動しますか？ 接続中の処理が中断される可能性があります。')) return;
    const name = server.name;
    await command.invoke(
      async () => {
        const result = await api<{ success: boolean; server: string; status: string }>(toolsPath(name) + '/restart', { method: 'POST' });
        if (!result.success || result.server !== name || result.status !== 'connected') {
          throw new ApiError(502, `「${name}」への再接続を確認できませんでした。状態を更新してください。`);
        }
        refresh();
        return name + ' に再接続しました。';
      },
      { target: `「${name}」の再起動` },
    );
  }

  return (
    <div>
      <Result command={command} />
      <div class={css.rows}>
        <ServiceRow
          screen={props.screen}
          setting="mcp_enabled"
          title="MCP連携"
          sourceLabel="MCP連携設定"
          value={data => data.settings.agents?.mcp?.enabled}
          changed={onServiceChanged}
        />
      </div>
      <Show when={enabled() !== false}>
        <Source<{ servers: Server[] }>
          path={mcpRoot}
          label="MCPサーバー一覧"
          reload={reloadCount()}
          rows={2}
          serviceMessage={e => e.status === 503 ? 'MCPサーバー一覧を取得できません。MCP連携の設定とプラグインの起動状態を確認してください。' : undefined}
        >
          {(data, refresh) => {
            const connectedServers = () => data.servers.filter(s => s.status === 'connected');
            return (
              <>
                <div class={css.rows}>
                  <RefreshOnReturn blocked={command.busy()} run={refresh} />
                  <ServiceState
                    name="つながっているサーバー"
                    status={data.servers.length ? `接続中 ${connectedServers().length} / ${data.servers.length}台` : '登録なし'}
                    tone={connectedServers().length > 0 ? 'ok' : 'neutral'}
                    setting="つながっているサーバー MCPサーバー"
                  />
                </div>
                <Show
                  when={data.servers.length > 0}
                  fallback={
                    <Empty
                      title="登録されたサーバーはありません。"
                    />
                  }
                >
                  <Table headings={['サーバー', '状態', '']} columns="minmax(0,1fr) 8rem 32px">
                    <For each={data.servers}>{server => (
                      <div class={css.tr}>
                        <strong>{server.name}</strong>
                        <span>
                          <StatusBadge tone={server.status === 'connected' ? 'ok' : 'neutral'}>
                            {server.status === 'connected' ? '接続中' : '未接続'}
                          </StatusBadge>
                        </span>
                        <Show when={props.screen.user?.role === 'admin'} fallback={<span />}>
                            <button type="button" disabled={!props.screen.online || command.busy()} onClick={() => void restart(server, refresh)}>
                              再起動
                            </button>
                        </Show>
                      </div>
                    )}</For>
                  </Table>
                </Show>

                <For each={connectedServers()}>{server => (
                  <Source<{ tools: { name: string }[] }>
                    path={toolsPath(server.name) + '/tools'}
                    label={`${server.name} のツール一覧`}
                    rows={1}
                  >
                    {tools => (
                      <Disclosure
                        title={`${server.name} のツール一覧`}
                        summary={tools.tools.length ? `${tools.tools.length}件のツールが利用可能` : '利用可能なツールなし'}
                        setting={`${server.name} ツール 利用可能なツール`}
                      >
                        <Show
                          when={tools.tools.length > 0}
                          fallback={
                            <Empty
                              title="利用可能なツールはありません"
                            />
                          }
                        >
                          <div class={css.rows}>
                            <For each={tools.tools}>{tool => (
                              <div class={css.cell}>
                                <strong>{tool.name}</strong>
                              </div>
                            )}</For>
                          </div>
                        </Show>
                      </Disclosure>
                    )}
                  </Source>
                )}</For>
              </>
            );
          }}
        </Source>
      </Show>
    </div>
  );
}
