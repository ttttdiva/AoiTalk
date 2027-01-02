import React, { useEffect, useRef, useState } from 'react';
import { ScrollView, StyleSheet, View } from 'react-native';
import { Button, Text, TextInput } from 'react-native-paper';
import { useLocalSearchParams, useRouter } from 'expo-router';
import * as Crypto from 'expo-crypto';
import { ScreenHeader } from '../../../components/screen-header';
import { request, scope, loadPending, savePending, clearPending, recoverPending, submitPending, isDefinitiveNoteRejection, type Account, type Detail, type Pending } from '../../../lib/roster-api';

const PAGE = 30;
export default function RosterScreen() {
  const router = useRouter();
  const { accountId } = useLocalSearchParams<{ accountId?: string }>();
  const [instance, setInstance] = useState('');
  const [query, setQuery] = useState('');
  const [rows, setRows] = useState<Account[]>([]);
  const [appliedQuery, setAppliedQuery] = useState('');
  const [more, setMore] = useState(false);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const detailRequest = useRef(0);
  const detailId = useRef<string | null>(null);
  const [unresolved, setUnresolved] = useState<{ relations: { id: string; source_id: string; kind: string; state: string; quote?: string; url?: string }[]; manual_notes: { id: string; account_id: string; text: string; url?: string }[]; csv_conflicts: { account_id: string; platform: string; handle_key: string; desired_name: string }[] } | null>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const [text, setText] = useState(''); const [url, setUrl] = useState(''); const [quote, setQuote] = useState('');
  const [sourceDate, setSourceDate] = useState('');
  const [state, setState] = useState('user_confirmed'); const [noteId, setNoteId] = useState<string | undefined>();
  const fail = (e: unknown) => setError(e instanceof Error ? e.message : '通信に失敗しました');
  async function search(id: string, offset = 0, q = query) {
    const result = await request<Account[]>('search', { query: q, limit: PAGE, offset }, id);
    setRows(old => offset ? [...old, ...result] : result); if (!offset) setAppliedQuery(q); setMore(result.length === PAGE);
  }
  function resetDraft() { setText(''); setUrl(''); setQuote(''); setSourceDate(''); setNoteId(undefined); setState('user_confirmed'); }
  async function initialize() {
    setBusy(true); setError('');
    try { const p = await loadPending(); setPending(p); const status = await request<{ instance_id: string }>('status'); setInstance(status.instance_id); await search(status.instance_id, 0, ''); if (accountId) await open(accountId, status.instance_id); } catch (e) { fail(e); } finally { setBusy(false); }
  }
  useEffect(() => { void initialize(); return () => { detailRequest.current += 1; }; }, []);
  async function open(id: string, instanceId = instance) {
    const seq = ++detailRequest.current;
    if (detailId.current !== id) { detailId.current = id; resetDraft(); }
    setDetail(null);
    setBusy(true); setError('');
    try { const result = await request<Detail>('get_account', { account_id: id }, instanceId); if (seq === detailRequest.current) setDetail(result); }
    catch (e) { if (seq === detailRequest.current) fail(e); }
    finally { if (seq === detailRequest.current) setBusy(false); }
  }
  async function rejectOrKeep(e: unknown) {
    if (isDefinitiveNoteRejection(e)) { await clearPending(); setPending(null); setError(`${e instanceof Error ? e.message : '保存できません'}。再取得して内容を確認してください。`); }
    else fail(e);
  }
  async function finish(p: Pending, retry: boolean) {
    if (lock.current) return; lock.current = true; setBusy(true); setError('');
    try {
      const status = await recoverPending(p);
      if (status !== 'committed') { if (!retry) { setError('保存結果は未確定です。同じ操作を再送できます。'); return; } try { await submitPending(p); } catch (e) { await rejectOrKeep(e); return; } }
      await clearPending(); setPending(null);
      if (detailId.current === p.args.account_id) { resetDraft(); await open(p.args.account_id); }
    } catch (e) {
      fail(e);
    } finally { lock.current = false; setBusy(false); }
  }
  async function save() {
    if (!detail || pending || lock.current) return;
    if (!text.trim()) { setError('メモを入力してください'); return; }
    lock.current = true; setBusy(true); setError('');
    try {
      const current = await scope(); const p: Pending = { ...current, instance, args: { operation_id: Crypto.randomUUID(), account_id: detail.account.id, expected_revision: detail.account.revision, text, url: url.trim() || null, quote: quote.trim() || null, source_date: sourceDate.trim() || null, state, ...(noteId ? { note_id: noteId } : {}) } };
      await savePending(p); setPending(p);
      try { await submitPending(p); } catch (e) { await rejectOrKeep(e); return; }
      await clearPending(); setPending(null); resetDraft(); await open(p.args.account_id);
    } catch (e) { fail(e); } finally { lock.current = false; setBusy(false); }
  }
  async function reference() { if (!detail) return; setBusy(true); setError(''); try { const result = await request<{ node_id: string }>('ensure_reference', { account_id: detail.account.id }, instance); router.push({ pathname: '/(tabs)/docs/[nodeId]', params: { nodeId: result.node_id } }); } catch (e) { fail(e); } finally { setBusy(false); } }
  return <View style={styles.screen}><ScreenHeader title="アカウント名簿" onBack={() => router.back()} /><ScrollView contentContainerStyle={styles.body} keyboardShouldPersistTaps="handled">
    <Text>EventMonitor の名簿（オンライン）</Text>
    {error ? <Text accessibilityRole="alert" style={styles.error}>{error}</Text> : null}
    {pending ? <View><Text>保存結果が未確定です。確認後、同じ操作を再送できます。</Text><Button disabled={busy} onPress={() => void finish(pending, false)}>結果を確認</Button><Button disabled={busy} onPress={() => void finish(pending, true)}>確認して同じ操作を再送</Button></View> : null}
    {!detail ? <><TextInput label="検索" value={query} onChangeText={setQuery} /><Button disabled={busy || !instance} onPress={() => { setBusy(true); setError(''); void search(instance).catch(fail).finally(() => setBusy(false)); }}>検索</Button><Button disabled={busy} onPress={() => void initialize()}>再取得</Button><Button disabled={busy || !instance} onPress={() => { setBusy(true); setError(''); void request<NonNullable<typeof unresolved>>('unresolved', { limit: PAGE, offset: 0 }, instance).then(setUnresolved).catch(fail).finally(() => setBusy(false)); }}>未解決を表示</Button>{unresolved ? <View><Text variant="titleMedium">未解決の関係</Text>{unresolved.relations.map(r => <Button key={r.id} disabled={busy} onPress={() => void open(r.source_id)}>{r.kind} / {r.state} {r.quote || ''} {r.url || ''}</Button>)}<Text variant="titleMedium">未解決のメモ</Text>{unresolved.manual_notes.map(n => <Button key={n.id} disabled={busy} onPress={() => void open(n.account_id)}>{n.text} {n.url || ''}</Button>)}<Text variant="titleMedium">CSV 名称競合</Text>{unresolved.csv_conflicts.map(c => <Button key={`${c.account_id}:${c.platform}:${c.handle_key}`} disabled={busy} onPress={() => void open(c.account_id)}>{c.desired_name} / {c.platform} / {c.handle_key}</Button>)}<Text>各分類の先頭 {PAGE} 件を表示</Text></View> : null}{rows.map(row => <Button key={row.id} disabled={busy} onPress={() => void open(row.id)}>{row.display_name || row.public_name || row.handle} · @{row.handle} ({row.platform})</Button>)}{more ? <Button disabled={busy} onPress={() => { setBusy(true); void search(instance, rows.length, appliedQuery).catch(fail).finally(() => setBusy(false)); }}>次のページ</Button> : null}</> : <>
      <Button disabled={busy} onPress={() => { detailRequest.current += 1; detailId.current = null; setDetail(null); resetDraft(); }}>一覧に戻る</Button><Text variant="titleLarge">{detail.identity.display_name} · @{detail.account.handle}</Text><Text>{detail.account.platform}</Text><Button disabled={busy} onPress={() => void open(detail.account.id)}>詳細を再取得</Button><Button disabled={busy} onPress={() => void reference()}>Docs 参照を開く</Button>
      <Text variant="titleMedium">関係</Text>{detail.relations.map(r => <Text key={r.id}>{r.kind} / {r.state} / {r.target_id || '相手未特定'}</Text>)}
      <Text variant="titleMedium">根拠</Text>{detail.evidence.map(e => <Text key={e.id}>{e.quote}{e.url ? `\n${e.url}` : ''}</Text>)}
      <Text variant="titleMedium">メモ</Text>{detail.notes.map(n => { const source = detail.evidence.find(e => e.id === n.evidence_id); return <View key={n.id}><Text>{n.text} ({n.state})</Text>{source ? <Text>{source.quote}{source.url ? `\n${source.url}` : ''}</Text> : null}{n.author === 'user' ? <Button disabled={busy || !!pending} onPress={() => { setNoteId(n.id); setText(n.text); setState(n.state); setUrl(source?.url || ''); setQuote(source?.quote || ''); setSourceDate(source?.source_date || ''); }}>訂正</Button> : null}</View>; })}
      <Text variant="titleMedium">{noteId ? 'メモを訂正' : 'メモを追加'}</Text><TextInput label="メモ" multiline value={text} onChangeText={setText} editable={!pending} /><TextInput label="出典 URL" value={url} onChangeText={setUrl} editable={!pending} autoCapitalize="none" /><TextInput label="引用" multiline value={quote} onChangeText={setQuote} editable={!pending} /><TextInput label="出典日" value={sourceDate} onChangeText={setSourceDate} editable={!pending} /><View style={styles.states}>{['user_confirmed', 'unresolved', 'rejected'].map(s => <Button key={s} compact disabled={!!pending} mode={s === state ? 'contained' : 'text'} onPress={() => setState(s)}>{s === 'user_confirmed' ? '確認済' : s === 'unresolved' ? '未解決' : '却下'}</Button>)}</View><Button disabled={busy || !!pending} onPress={() => void save()}>保存</Button>{noteId ? <Button onPress={() => { resetDraft(); }}>訂正をやめる</Button> : null}
    </>}
  </ScrollView></View>;
}
const styles = StyleSheet.create({ screen: { flex: 1, backgroundColor: '#11111b' }, body: { padding: 16, gap: 10 }, error: { color: '#f38ba8' }, states: { flexDirection: 'row', flexWrap: 'wrap' } });
