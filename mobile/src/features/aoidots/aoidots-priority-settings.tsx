import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ScrollView, View } from 'react-native';
import { Button, Menu, Text } from 'react-native-paper';
import { getConfiguredApiServerFingerprint } from '../../lib/api-client';
import { agentApi, type ModelPriorityRule, type PriorityCreateItem, type PriorityLedgerEntry, type PriorityProvider } from '../../lib/agents-api';
import { ModelBenchmarkHistory } from "./model-benchmark-history";
import { TemporaryModelPriorityForm } from '../operations/temporary-model-priority-form';

export function AoiDotsPrioritySettings({ online }: { online: boolean }) {
  const [menu, setMenu] = useState(false);
  const [selected, setSelected] = useState("");
  const [ledger, setLedger] = useState<PriorityLedgerEntry[]>([]);
  const entry = ledger.find(row => row.id === selected) ?? ledger[0];
  const [providers, setProviders] = useState<PriorityProvider[]>([]);
  const [rules, setRules] = useState<ModelPriorityRule[]>([]);
  const [server, setServer] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const version = useRef(0);
  const reload = useCallback(async () => {
    if (!online) return;
    const rev = ++version.current;
    setBusy(true); setError('');
    try {
      const fingerprint = await getConfiguredApiServerFingerprint();
      const [settings, priorities] = await Promise.all([agentApi.orgSettings(fingerprint), agentApi.modelPriorities(fingerprint)]);
      if (rev !== version.current) return;
      setServer(fingerprint);
      setLedger(settings.settings?.job_team?.model_ledger ?? []);
      setProviders(settings.settings?.job_team?.providers ?? []);
      setRules(priorities.rules);
    } catch { if (rev === version.current) setError('優先設定を取得できませんでした。'); }
    finally { if (rev === version.current) setBusy(false); }
  }, [online]);
  useEffect(() => { void reload(); return () => { version.current += 1; }; }, [reload]);
  async function create(items: PriorityCreateItem[]) {
    if (!server || busy || !online) return;
    const rev = version.current;
    setBusy(true); setError(''); setMessage('');
    try {
      const result = await agentApi.createModelPriorities(server, items);
      if (rev !== version.current) return;
      const keys = new Set(result.rules.map(rule => `${rule.ledger_id}:${rule.use}`));
      setRules(current => [...result.rules, ...current.filter(rule => !keys.has(`${rule.ledger_id}:${rule.use}`) && !result.rules.some(saved => saved.id === rule.id))]);
      setMessage(`期間限定の優先設定を ${result.rules.length} 件登録しました。`);
    } catch { if (rev === version.current) setError('優先設定を登録できませんでした。再取得してください。'); }
    finally { if (rev === version.current) setBusy(false); }
  }
  async function clear(items: ModelPriorityRule[]) {
    if (!server || busy || !online) return;
    const rev = version.current;
    setBusy(true); setError(''); setMessage('');
    try {
      const results = await Promise.allSettled(items.map(rule => agentApi.deleteModelPriority(server, rule.id)));
      if (rev !== version.current) return;
      const removed = new Set(items.filter((_, index) => results[index].status === 'fulfilled').map(rule => rule.id));
      setRules(current => current.filter(rule => !removed.has(rule.id)));
      setMessage(`${removed.size} 件の優先設定を解除しました。`);
      if (removed.size !== items.length) setError('一部を解除できませんでした。再取得してください。');
    } finally { if (rev === version.current) setBusy(false); }
  }
  return <View style={{ gap: 8, paddingBottom: 12 }} testID="aoidots-priority-settings">
    {error ? <Text accessibilityRole="alert">{error}</Text> : null}
    {message ? <Text>{message}</Text> : null}
    {server && entry && <>
      <Menu visible={menu} onDismiss={() => setMenu(false)} anchor={<Button mode="outlined" disabled={busy || !online} onPress={() => setMenu(true)} accessibilityLabel="履歴を見るモデルを選択">{entry.label}</Button>}>
        <ScrollView style={{maxHeight: 320}}>{ledger.map(row => <Menu.Item key={row.id} title={row.label} onPress={() => { setSelected(row.id); setMenu(false); }} />)}</ScrollView>
      </Menu>
      <ModelBenchmarkHistory key={entry.id} server={server} ledgerId={entry.id} label={entry.label} disabled={busy || !online}/>
    </>}
    {ledger.length || rules.length ? <TemporaryModelPriorityForm ledger={ledger} providers={providers} priorities={rules} busy={busy || !online} onCreate={items => void create(items)} onClear={items => void clear(items)} /> : <Button disabled={busy || !online} onPress={() => void reload()}>{busy ? '読み込み中…' : '再取得'}</Button>}
    {error && ledger.length ? <Button disabled={busy || !online} onPress={() => void reload()}>再取得</Button> : null}

  </View>;
}
