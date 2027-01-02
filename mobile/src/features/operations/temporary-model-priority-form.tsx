import React, { useEffect, useRef, useState } from 'react';
import { View, StyleSheet, ScrollView, PanResponder, Pressable, TextInput as NativeInput } from 'react-native';
import { Button, Checkbox, Icon, IconButton, Menu, Text, TextInput, useTheme } from 'react-native-paper';
import type { ModelPriorityRule, PriorityCreateItem, PriorityLedgerEntry, PriorityProvider, TemporaryPriorityUse } from '../../lib/agents-api';

const uses: Record<TemporaryPriorityUse, string> = {
  supervisor: '統括', design: '設計', team_lead: 'チームリーダー', review: 'レビュー',
  coding: '実装', research: '調査・情報収集', worker: '一般作業',
  verify: '動作検証', aux: '補助', secretary: '秘書', librarian: '司書',
};
const useKeys: TemporaryPriorityUse[] = ['supervisor', 'design', 'team_lead', 'review', 'coding', 'research', 'worker', 'verify', 'secretary', 'librarian', 'aux'];
const activeRule = (rule: ModelPriorityRule) => !!rule.expires_at && Date.parse(rule.expires_at) > Date.now();
const rankedRule = (rule: ModelPriorityRule) => activeRule(rule) && rule.direction === 'prefer' && rule.rank != null;
export function providerState(provider: PriorityProvider | undefined): string {
  if (provider?.quota?.exhausted_until && Date.parse(provider.quota.exhausted_until) > Date.now()) return '枠切れ';
  if (provider?.quota?.used_ratio != null && provider.quota.used_ratio >= 1 && provider.quota.resets_at && Date.parse(provider.quota.resets_at) > Date.now()) return '枠切れ';
  if (provider?.quota?.recovery_pending) return 'クールタイム';
  return provider?.status_label ?? (provider?.available === false ? 'サーバーエラー' : provider?.available ? '接続可' : '未確認');
}
function routeStatus(entry: PriorityLedgerEntry | undefined, provider: PriorityProvider | undefined): string {
  return !entry ? '未確認' : !entry.enabled ? 'モデルが無効' : entry.status_label ?? providerState(provider);
}
type Direction = ModelPriorityRule['direction'];
type Choice = { value: string; label: string };
type Deadline = Pick<PriorityCreateItem, 'expires_at' | 'until_reset'>;
const periods: Choice[] = [
  {value: '1', label: '24時間'}, ...[3, 7, 14, 30].map(day => ({value: String(day), label: `${day}日間`})),
  {value: 'month', label: '今月末まで'}, {value: 'reset', label: '週次リセットまで'}, {value: 'custom', label: '日時を指定'},
];
const sortRank = (a: ModelPriorityRule, b: ModelPriorityRule) => (a.rank ?? Infinity) - (b.rank ?? Infinity) || a.ledger_label.localeCompare(b.ledger_label, 'ja');
const keyOf = (rule: Pick<ModelPriorityRule, 'ledger_id' | 'use'>) => `${rule.ledger_id}:${rule.use}`;
function itemOf(rule: ModelPriorityRule, patch: Partial<PriorityCreateItem> = {}): PriorityCreateItem {
  return {ledger_id: rule.ledger_id, use: rule.use as TemporaryPriorityUse, direction: rule.direction, rank: rule.rank, effort: rule.effort,
    expires_at: rule.expires_at ?? null, until_reset: rule.until_reset, reason: rule.reason ?? '', replace_rule_id: rule.id, ...patch};
}
function orderItem(rule: ModelPriorityRule, rank: number | null): PriorityCreateItem {
  return {ledger_id: rule.ledger_id, use: rule.use as TemporaryPriorityUse, direction: rule.direction, rank, replace_rule_id: rule.id, order_only: true};
}
function getDeadline(preset: string, custom: string): Deadline | null {
  const now = new Date();
  if (preset === 'reset') return {until_reset: true, expires_at: null};
  let date: Date;
  if (preset === 'month') {
    const japan = new Date(now.getTime() + 9 * 3600000);
    date = new Date(Date.UTC(japan.getUTCFullYear(), japan.getUTCMonth() + 1, 1) - 9 * 3600000);
  } else if (preset === 'custom') {
    const value = custom.trim().replace(' ', 'T');
    if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) return null;
    date = new Date(value + ':00+09:00');
  } else date = new Date(now.getTime() + Number(preset) * 86400000);
  return Number.isFinite(date.getTime()) && date > now && date.getTime() <= now.getTime() + 31 * 86400000
    ? {expires_at: date.toISOString(), until_reset: false} : null;
}
function formatDeadline(rule: ModelPriorityRule): string {
  if (!rule.expires_at) return rule.until_reset ? '週次リセットまで' : '期限未設定';
  const date = new Date(rule.expires_at);
  const text = Number.isFinite(date.getTime()) ? new Intl.DateTimeFormat('ja-JP', {
    timeZone: 'Asia/Tokyo', month: 'numeric', day: 'numeric', weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).format(date).replace(/\s+/g, ' ') : rule.expires_at;
  return rule.until_reset ? `週次リセットまで（${text}）` : `${text} まで`;
}
function ChoiceMenu({ label, value, options, onChange, disabled }: {
  label: string; value: string; options: Choice[]; onChange: (value: string) => void; disabled: boolean;
}) {
  const [open, setOpen] = useState(false);
  return <Menu visible={open} onDismiss={() => setOpen(false)} anchor={
    <Button mode="outlined" compact disabled={disabled} accessibilityLabel={label} onPress={() => setOpen(true)}>
      {options.find(option => option.value === value)?.label ?? label}
    </Button>
  }><ScrollView style={{ maxHeight: 320 }}>{options.map(option =>
    <Menu.Item key={option.value} title={option.label} onPress={() => { setOpen(false); onChange(option.value); }} />
  )}</ScrollView></Menu>;
}
function DeadlineInput({ value, onChange, custom, setCustom, busy, keep }: {
  value: string; onChange: (v: string) => void; custom: string; setCustom: (v: string) => void; busy: boolean; keep?: boolean;
}) {
  return <View style={styles.container}>
    <ChoiceMenu label="優先期間" value={value} options={[...(keep ? [{value: 'keep', label: '現在の期限を維持'}] : []), ...periods]} onChange={onChange} disabled={busy} />
    {value === 'custom' && <TextInput dense mode="outlined" label="期限（日本時間）" placeholder="YYYY-MM-DD HH:mm" value={custom} onChangeText={setCustom} disabled={busy} autoCapitalize="none" />}
  </View>;
}
function EditRules({rules, ledger, all, busy, deadlineOnly, onSave, onCancel}: {
  rules: ModelPriorityRule[]; ledger: PriorityLedgerEntry[]; all: ModelPriorityRule[]; busy: boolean; deadlineOnly: boolean;
  onSave: (items: PriorityCreateItem[]) => void; onCancel: () => void;
}) {
  const [model, setModel] = useState('');
  const [use, setUse] = useState<TemporaryPriorityUse | ''>('');
  const [direction, setDirection] = useState<Direction | ''>('');
  const [period, setPeriod] = useState('keep');
  const [custom, setCustom] = useState('');
  const [showReason, setShowReason] = useState(false);
  const [reason, setReason] = useState<string | null>(null);
  const [effort, setEffort] = useState<string | null>(null);
  const row = ledger.find(r => r.id === (model || rules[0].ledger_id));
  const targets = ledger.filter(r => r.enabled);
  const deadline = period === 'keep' ? {} : getDeadline(period, custom);
  const ids = new Set(rules.map(r => r.id));
  const items = rules.map(rule => itemOf(rule, {
    ...(model ? {ledger_id: model, effort: null} : {}),
    ...(effort !== null ? {effort: effort || null} : {}),
    ...(use ? {use, ...(use !== rule.use ? {rank: null} : {})} : {}),
    ...(direction ? {direction, ...(direction === 'avoid' ? {rank: null, effort: null} : {})} : {}),
    ...(deadline ?? {}), ...(reason !== null ? {reason} : {}),
  }));
  const collision = new Set(items.map(keyOf)).size !== items.length || items.some(item => all.some(rule => !ids.has(rule.id) && keyOf(rule) === keyOf(item)));
  const changed = !!(model || use || direction || period !== 'keep' || reason !== null || effort !== null);
  return <View style={{gap: 8, paddingVertical: 8}}>
    {!deadlineOnly && <>
      <ChoiceMenu label="変更先モデル" value={model} options={[{value: '', label: '現在のモデルを維持'}, ...targets.map(r => ({value: r.id, label: r.label}))]} onChange={v => {setModel(v); setUse(''); setEffort(null);}} disabled={busy} />
      {rules.length === 1 && <ChoiceMenu label="変更先用途" value={use} options={[{value: '', label: '現在の用途を維持'}, ...useKeys.map(u => ({value: u, label: uses[u]}))]} onChange={v => setUse(v as TemporaryPriorityUse | '')} disabled={busy} />}
      <ChoiceMenu label="変更先の優先方向" value={direction} options={[{value: '', label: '現在の方向を維持'}, {value: 'prefer', label: '優先'}, {value: 'avoid', label: '回避'}]} onChange={v => setDirection(v as Direction | '')} disabled={busy} />
      {rules.length === 1 && direction !== 'avoid' && (direction === 'prefer' || rules[0].direction === 'prefer') && !!row?.priority_effort_options?.length && <ChoiceMenu label="推論レベル" value={effort ?? (model ? '' : rules[0].effort ?? '')} options={[{value: '', label: '既定のEffort'}, ...row.priority_effort_options.map(value => ({value, label: value}))]} onChange={setEffort} disabled={busy} />}
    </>}
    <DeadlineInput value={period} onChange={setPeriod} custom={custom} setCustom={setCustom} busy={busy} keep />
    {!deadlineOnly && <>
      <Button compact onPress={() => setShowReason(v => !v)}>{showReason ? '設定理由を閉じる' : '設定理由'}</Button>
      {showReason && <TextInput multiline dense mode="outlined" label="設定理由" value={reason ?? (rules.length === 1 ? rules[0].reason ?? '' : '')} onChangeText={setReason} maxLength={500} />}
    </>}
    {collision && <Text accessibilityRole="alert">同じモデル・用途に既存の設定があります。</Text>}
    {!deadline && <Text accessibilityRole="alert">現在から31日以内の期限を指定してください。</Text>}
    <View style={[styles.row, {justifyContent: 'flex-end'}]}><Button compact onPress={onCancel}>キャンセル</Button><Button compact mode="contained" disabled={!changed || !deadline || collision || busy} onPress={() => onSave(items)}>保存</Button></View>
  </View>;
}
const ROW_HEIGHT = 96;
const ROW_GAP = 8;
// Only the dedicated handle captures the gesture, so scrolling and row editing stay independent.
function DragHandle({rule, disabled, onMove, onOffset}: {
  rule: ModelPriorityRule; disabled: boolean; onMove: (delta: number) => void; onOffset: (offset: number | null) => void;
}) {
  const active = useRef(false), timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const handlers = useRef({disabled, onMove, onOffset});
  handlers.current = {disabled, onMove, onOffset};
  const clear = () => {if (timer.current) clearTimeout(timer.current); timer.current = null;};
  useEffect(() => clear, []);
  const responder = useRef(PanResponder.create({
    onStartShouldSetPanResponder: () => !handlers.current.disabled,
    onPanResponderGrant: () => {active.current = false; timer.current = setTimeout(() => {active.current = true; handlers.current.onOffset(0);}, 200);},
    onPanResponderMove: (_, gesture) => {if (active.current) handlers.current.onOffset(gesture.dy);},
    onPanResponderRelease: (_, gesture) => {clear(); const delta = Math.round(gesture.dy / (ROW_HEIGHT + ROW_GAP)); if (active.current && delta) handlers.current.onMove(delta); active.current = false; handlers.current.onOffset(null);},
    onPanResponderTerminate: () => {clear(); active.current = false; handlers.current.onOffset(null);},
    onPanResponderTerminationRequest: () => !active.current,
  })).current;
  return <View {...responder.panHandlers} accessible accessibilityRole="adjustable"
    accessibilityLabel={`${rule.ledger_label}を並べ替え`} accessibilityHint="長押しして上下に移動"
    accessibilityActions={[{name: 'increment', label: '下へ移動'}, {name: 'decrement', label: '上へ移動'}]}
    onAccessibilityAction={e => {if (!disabled) onMove(e.nativeEvent.actionName === 'decrement' ? -1 : 1);}}>
    <View style={{padding: 10, opacity: disabled ? 0.5 : 1}}><Icon source="drag-vertical" size={18} /></View>
  </View>;
}
export function TemporaryModelPriorityForm({ ledger, busy, onCreate, priorities = [], providers = [], onClear }: {
  ledger: PriorityLedgerEntry[]; busy: boolean; onCreate?: (rules: PriorityCreateItem[]) => void;
  priorities?: ModelPriorityRule[]; providers?: PriorityProvider[]; onClear?: (rules: ModelPriorityRule[]) => void;
}) {
  const theme = useTheme();
  const [target, setTarget] = useState('');
  const [newEffort, setNewEffort] = useState('');
  const [direction, setDirection] = useState<Direction>('prefer');
  const [period, setPeriod] = useState('7');
  const [custom, setCustom] = useState('');
  const [use, setUse] = useState<TemporaryPriorityUse | 'all'>('supervisor');
  const [filter, setFilter] = useState<TemporaryPriorityUse | 'all'>('supervisor');
  const [query, setQuery] = useState('');
  const [adding, setAdding] = useState(false);
  const [showDetails, setShowDetails] = useState(false);
  const [showCopy, setShowCopy] = useState(false);
  const [copyUses, setCopyUses] = useState<Set<TemporaryPriorityUse>>(new Set());
  const [showBulkDeadline, setShowBulkDeadline] = useState(false);
  const [bulkExecutor, setBulkExecutor] = useState('');
  const [bulkPeriod, setBulkPeriod] = useState('month');
  const [bulkCustom, setBulkCustom] = useState('');
  const [selecting, setSelecting] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [editing, setEditing] = useState<{ids: string[]; deadlineOnly: boolean} | null>(null);
  const [drag, setDrag] = useState<{id: string; offset: number} | null>(null);
  const rows = ledger.filter(row => row.enabled);
  const executorIds = [...new Set(rows.map(row => row.executor))];
  const addRows = filter === "all" ? rows : rows.filter(row=>!priorities.some(r=>activeRule(r)&&r.use===filter&&r.ledger_id===row.id));
  const targets = [
    ...(filter === "all" ? executorIds : []).map(id => ({ value: `provider:${id}`, label: `${id.replaceAll('_', ' ')}（全モデル）` })),
    ...addRows.map(row => ({ value: `model:${row.id}`, label: row.label })),
  ];
  const matched = addRows.filter(row => target === `provider:${row.executor}` || target === `model:${row.id}`);
  const applicable = matched.length ? useKeys : [];
  const pairs = matched.flatMap(row => applicable.filter(key => use === 'all' ? key !== 'aux' : use === key).map(key => ({ ledger_id: row.id, use: key })));
  const newOptions = matched.length === 1 ? matched[0].priority_effort_options ?? [] : [];
  function createItems(): PriorityCreateItem[] {
    const ranks = new Map<TemporaryPriorityUse, number>();
    return pairs.map(pair => {
      const existing = priorities.find(r => keyOf(r) === keyOf(pair));
      const rank = existing?.rank ?? ranks.get(pair.use) ?? Math.max(0, ...priorities.filter(r => r.use === pair.use && r.direction === 'prefer').map(r => r.rank ?? 0)) + 1;
      ranks.set(pair.use, Math.max(rank + 1, ranks.get(pair.use) ?? 0));
      return {...pair, direction, ...deadline!, rank: direction === 'prefer' ? rank : null, effort: direction === 'prefer' && newOptions.includes(newEffort) ? newEffort : null};
    });
  }
  const deadline = getDeadline(period, custom);
  const roleRules = priorities.filter(r => activeRule(r) && r.use === filter);
  const ranked = roleRules.filter(rankedRule).sort(sortRank);
  const automatic = roleRules.filter(r => r.direction === 'prefer' && r.rank == null).sort(sortRank);
  const avoided = roleRules.filter(r => r.direction === 'avoid').sort(sortRank);
  const nextRank = (targetUse: string) => Math.max(0, ...priorities.filter(r => activeRule(r) && r.use === targetUse && rankedRule(r)).map(r => r.rank ?? 0)) + 1;
  const bulkTargets = priorities.filter(r => activeRule(r) && r.executor === bulkExecutor);
  const bulkDeadline = getDeadline(bulkPeriod,bulkCustom);
  function selectRole(role: TemporaryPriorityUse | 'all') {
    setFilter(role); setUse(role); setQuery(''); setSelected(new Set()); setSelecting(false);
    setEditing(null); setAdding(false); setTarget(''); setNewEffort(''); setDirection('prefer');
    setShowDetails(false); setShowCopy(false); setCopyUses(new Set()); setShowBulkDeadline(false);
  }
  function startAdd(dir: Direction = 'prefer') {
    setAdding(v => direction === dir ? !v : true); setUse(filter); setDirection(dir);
    setTarget(''); setNewEffort('');
  }
  function copyOrder() {
    const items: PriorityCreateItem[] = [];
    for (const targetUse of copyUses) {
      const existing = priorities.filter(r => activeRule(r) && r.use === targetUse);
      const sourceIds = new Set(ranked.map(r => r.ledger_id));
      let rank = 0;
      for (const source of ranked) {
        const targetRule = existing.find(r => r.ledger_id === source.ledger_id);
        if (targetRule?.direction === 'avoid') continue;
        if (targetRule) items.push(orderItem(targetRule,++rank));
        else if (rows.some(row => row.id === source.ledger_id)) items.push({ledger_id:source.ledger_id,use:targetUse,direction:'prefer',rank:++rank,effort:source.effort,expires_at:source.expires_at,until_reset:source.until_reset,reason:source.reason});
      }
      for (const rule of existing.filter(rankedRule).sort(sortRank)) if (!sourceIds.has(rule.ledger_id)) items.push(orderItem(rule,++rank));
    }
    if (items.length) onCreate?.(items);
    setShowCopy(false); setCopyUses(new Set());
  }
  const filtered = priorities.filter(rule => (filter === 'all' || rule.use === filter) && `${rule.ledger_label} ${rule.use_label} ${rule.executor}`.toLowerCase().includes(query.toLowerCase().trim()));
  const selectedRules = priorities.filter(rule => selected.has(rule.id));
  const editItems = priorities.filter(rule => editing?.ids.includes(rule.id));
  function edit(group: ModelPriorityRule[], deadlineOnly = false) {if (onCreate && !busy) setEditing({ids: group.map(r => r.id), deadlineOnly});}
  function toggle(group: ModelPriorityRule[]) {
    setSelected(prev => {const next = new Set(prev); const remove = group.every(r => next.has(r.id)); group.forEach(r => remove ? next.delete(r.id) : next.add(r.id)); return next;});
  }
  function move(rule: ModelPriorityRule, delta: number) {
    if (!onCreate || busy || filter === 'all') return;
    const ordered = ranked.slice();
    const index = ordered.findIndex(r => r.id === rule.id);
    if (index < 0) return;
    const to = Math.min(ordered.length-1,Math.max(0,index+delta));
    if (to === index) return;
    ordered.splice(index,1); ordered.splice(to,0,rule);
    onCreate(ordered.map((r, i) => orderItem(r, i + 1)));
  }
  function groups(direction: Direction) {
    const map = new Map<string, ModelPriorityRule[]>();
    filtered.filter(r => r.direction === direction).sort(sortRank).forEach(r => {
      const key = filter === 'all' ? `${r.ledger_id}|${r.expires_at}|${r.until_reset}` : r.id;
      const group = map.get(key) ?? []; group.push(r); map.set(key, group);
    });
    const result = [...map.values()];
    return filter === 'all' ? result.sort((a,b) => a[0].ledger_label.localeCompare(b[0].ledger_label, 'ja')) : result;
  }
  function editor() {
    if (!editing || !editItems.length) return null;
    return <View style={{padding: 10, borderWidth: 1, borderColor: theme.colors.outlineVariant, borderRadius: 4}}>
      <Text variant="titleSmall">{editing.deadlineOnly ? '期限を変更' : '優先設定を編集'} · {editItems.length}件</Text>
      <EditRules key={editing.ids.join(',') + editing.deadlineOnly} rules={editItems} ledger={ledger} all={priorities} busy={busy} deadlineOnly={editing.deadlineOnly} onSave={items => {onCreate?.(items); setEditing(null);}} onCancel={() => setEditing(null)} />
    </View>;
  }
  const bulkEditing = editing && !groups('prefer').concat(groups('avoid')).some(group => editItems.every(item => group.some(r => r.id === item.id)));
  return <View style={styles.container} testID="temporary-model-priority-form">
    <View style={[styles.row, {justifyContent: 'space-between'}]}>
      <Text variant="titleSmall">一時優先順位</Text>
      {onCreate && <Button compact mode={adding ? 'outlined' : 'contained'} icon="plus" disabled={busy} onPress={() => startAdd()}>追加</Button>}
    </View>
    <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{gap:4,paddingVertical:3}} accessibilityLabel="優先順位の用途">
      {useKeys.map(role => <Pressable key={role} accessibilityRole="button" accessibilityState={{selected: filter===role, disabled:busy}} disabled={busy} onPress={()=>selectRole(role)} style={{borderRadius:6,paddingHorizontal:10,paddingVertical:8,backgroundColor:filter===role?theme.colors.secondaryContainer:theme.colors.surface}}><Text variant="labelMedium" style={{color:filter===role?theme.colors.onSecondaryContainer:theme.colors.onSurfaceVariant}}>{uses[role]}</Text></Pressable>)}
      </ScrollView>
    <View style={[styles.row,{justifyContent:"flex-end"}]}><Button compact mode={filter==='all'?'contained-tonal':'text'} disabled={busy} onPress={()=>selectRole('all')}>全設定・詳細</Button></View>
    {filter !== 'all' && <>
      <View style={[styles.row,{justifyContent:'space-between'}]}>
        <Text variant="titleSmall">{uses[filter]} <Text variant="labelSmall" style={{color:theme.colors.onSurfaceVariant}}>{ranked.length}モデル</Text></Text>
        {onCreate && <View style={styles.row}>
          {ranked.length > 0 && <Button compact disabled={busy} onPress={()=>{setShowCopy(v=>!v);setShowBulkDeadline(false);}}>コピー</Button>}
          <Button compact disabled={busy} onPress={()=>{setShowBulkDeadline(v=>!v);setShowCopy(false);}}>期限一括</Button>
        </View>}
      </View>
      {showCopy && <View style={[styles.container,{padding:8,borderRadius:6,borderWidth:StyleSheet.hairlineWidth,borderColor:theme.colors.outlineVariant}]}>
        <Text variant="labelSmall" style={{color:theme.colors.onSurfaceVariant}}>既存の期限・Effort・回避は維持し、候補と順位をコピー</Text>
        <View style={styles.row}>{useKeys.filter(role=>role!==filter).map(role=><Checkbox.Item key={role} label={uses[role]} status={copyUses.has(role)?'checked':'unchecked'} position="leading" style={{paddingHorizontal:0,paddingVertical:0}} labelStyle={{fontSize:12}} onPress={()=>setCopyUses(prev=>{const next=new Set(prev);if(next.has(role))next.delete(role);else next.add(role);return next;})}/>)}</View>
        <Button compact mode="contained" disabled={busy||!copyUses.size} onPress={copyOrder}>順位をコピー</Button>
      </View>}
      {showBulkDeadline && <View style={[styles.container,{padding:8,borderRadius:6,borderWidth:StyleSheet.hairlineWidth,borderColor:theme.colors.outlineVariant}]}>
        <ChoiceMenu label="一括変更するハーネス" value={bulkExecutor} options={[{value:'',label:'ハーネスを選択'},...[...new Set(priorities.filter(activeRule).map(r=>r.executor))].map(id=>({value:id,label:providers.find(p=>p.id===id)?.label??id}))]} onChange={setBulkExecutor} disabled={busy}/>
        <DeadlineInput value={bulkPeriod} onChange={setBulkPeriod} custom={bulkCustom} setCustom={setBulkCustom} busy={busy}/>
        <Text variant="labelSmall">全用途の{bulkTargets.length}件の期限のみ変更</Text>
        <Button compact mode="contained" disabled={busy||!bulkDeadline||!bulkTargets.length} onPress={()=>{if(bulkDeadline){onCreate?.(bulkTargets.map(rule=>itemOf(rule,bulkDeadline)));setShowBulkDeadline(false);}}}>適用</Button>
      </View>}
    </>}
    {adding && <View style={styles.container}>
      <ChoiceMenu label="優先対象" value={target} options={targets} onChange={v => {setTarget(v); setUse(filter); setNewEffort('');}} disabled={busy} />
      {filter === "all" && <View style={styles.row}>
        <ChoiceMenu label="対象用途" value={use} options={[{value: 'all', label: '全役割（窓口・補助を除く）'}, ...applicable.map(key => ({value: key, label: uses[key]}))]} onChange={v => setUse(v as TemporaryPriorityUse | 'all')} disabled={busy} />
        <ChoiceMenu label="一時的な優先方向" value={direction} options={[{value: 'prefer', label: '優先'}, {value: 'avoid', label: '回避'}]} onChange={v => setDirection(v as Direction)} disabled={busy} />
      </View>}
      {filter !== "all" && <Text variant="labelSmall">{direction==="prefer"?"優先候補を追加":"回避候補を追加"}</Text>}
      {direction === 'prefer' && newOptions.length > 0 && <ChoiceMenu label="推論レベル" value={newEffort} options={[{value: '', label: '既定のEffort'}, ...newOptions.map(value => ({value, label: value}))]} onChange={setNewEffort} disabled={busy} />}
      <DeadlineInput value={period} onChange={setPeriod} custom={custom} setCustom={setCustom} busy={busy} />
      <View style={[styles.row, {justifyContent: 'flex-end'}]}>
        <Button compact onPress={() => setAdding(false)}>キャンセル</Button>
        <Button compact mode="contained" disabled={busy || !pairs.length || !deadline} onPress={() => {if (deadline) {onCreate?.(createItems()); setAdding(false);}}}>適用{pairs.length ? ` (${pairs.length})` : ''}</Button>
      </View>
    </View>}
    {filter !== 'all' && <>
      {ranked.map((rule,index)=>{
        const entry=ledger.find(row=>row.id===rule.ledger_id);
        const status=routeStatus(entry,providers.find(p=>p.id===rule.executor));
        const options=entry?.priority_effort_options??[];
        const defaultEffort=entry?.route?.kind==='llm'?entry.route.effort:null;
        const isDragging=drag?.id===rule.id;
        const editingThis=editing?.ids.includes(rule.id);
        return <React.Fragment key={rule.id}>
          <View testID={'model-priority-card-'+rule.id} style={[styles.entry,{height:ROW_HEIGHT,borderWidth:StyleSheet.hairlineWidth,borderColor:theme.colors.outlineVariant,borderRadius:8,backgroundColor:isDragging?theme.colors.surfaceVariant:theme.colors.surface},isDragging&&{transform:[{translateY:drag.offset}],zIndex:10}]}>
            {onCreate&&<DragHandle rule={rule} disabled={busy||!!editing} onMove={delta=>move(rule,delta)} onOffset={offset=>setDrag(offset===null?null:{id:rule.id,offset})}/>}
            <Text variant="titleMedium" style={{minWidth:18,textAlign:'center',color:theme.colors.onSurfaceVariant}}>{index+1}</Text>
            <View style={{flex:1,minWidth:0,gap:3}}>
              <Pressable disabled={!onCreate||busy} accessibilityRole="button" accessibilityLabel={rule.ledger_label+'を編集'} onPress={()=>edit([rule])}><Text variant="bodyMedium" numberOfLines={2}>{rule.ledger_label}</Text></Pressable>
              <Text variant="labelSmall" style={{color:status==='枠切れ'?theme.colors.error:theme.colors.onSurfaceVariant}}>{status}{entry?.route?.kind==='llm'&&entry.route.billing==='paid'?' · 課金可':''}</Text>
              <View style={[styles.row,{gap:4,flexWrap:'nowrap'}]}>
                {options.length&&onCreate?<ChoiceMenu label={rule.ledger_label+'のEffort'} value={rule.effort??''} options={[{value:'',label:defaultEffort?'既定: '+defaultEffort:'既定'},...options.map(value=>({value,label:value}))]} onChange={effort=>onCreate([itemOf(rule,{effort:effort||null})])} disabled={busy||!entry?.enabled}/>:<Text variant="labelSmall">{rule.effort??defaultEffort??'固定'}</Text>}
                <Pressable style={{flex:1,minWidth:0,paddingVertical:5}} disabled={!onCreate||busy} accessibilityRole="button" accessibilityLabel={rule.ledger_label+'の期限を変更'} onPress={()=>edit([rule],true)}><Text variant="labelSmall" numberOfLines={1} style={{color:theme.colors.onSurfaceVariant}}>{formatDeadline(rule)}</Text></Pressable>
              </View>
            </View>
            {onCreate&&<View style={{gap:0}}>
              <IconButton icon="chevron-up" size={16} style={{margin:0,width:30,height:30}} disabled={busy||!!editing||index===0} accessibilityLabel={rule.ledger_label+'を上へ'} onPress={()=>move(rule,-1)}/>
              <IconButton icon="chevron-down" size={16} style={{margin:0,width:30,height:30}} disabled={busy||!!editing||index===ranked.length-1} accessibilityLabel={rule.ledger_label+'を下へ'} onPress={()=>move(rule,1)}/>
            </View>}
            {onClear&&<IconButton icon="close" size={16} style={{margin:0,width:30,height:30}} disabled={busy} accessibilityLabel={rule.ledger_label+'の優先を解除'} onPress={()=>onClear([rule])}/>}
          </View>
          {editingThis&&editor()}
        </React.Fragment>;
      })}
      <View style={[styles.row,{padding:10,borderRadius:8,borderWidth:StyleSheet.hairlineWidth,borderStyle:'dashed',borderColor:theme.colors.outlineVariant}]}>
        <Icon source="sitemap-outline" size={18} color={theme.colors.onSurfaceVariant}/>
        <View style={{flex:1}}><Text variant="bodyMedium">通常の自動モデル選択</Text><Text variant="labelSmall" style={{color:theme.colors.onSurfaceVariant}}>{ranked.length?'上記候補がすべて利用不可の場合':'一時優先順位の指定なし'}</Text></View>
      </View>
      <Pressable accessibilityRole="button" accessibilityState={{expanded:showDetails}} onPress={()=>setShowDetails(v=>!v)} style={[styles.row,{paddingVertical:8}]}><Icon source={showDetails?'chevron-up':'chevron-down'} size={16}/><Text variant="labelMedium">詳細設定</Text><Text variant="labelSmall" style={{marginLeft:'auto',color:theme.colors.onSurfaceVariant}}>順位未指定 {automatic.length}・回避 {avoided.length}</Text></Pressable>
      {showDetails&&<View style={styles.container}>
        {([{label:'順位未指定',rules:automatic},{label:'回避',rules:avoided}]).map(section=><View key={section.label} style={{gap:4}}>
          <View style={[styles.row,{justifyContent:'space-between'}]}><Text variant="labelMedium">{section.label}</Text>{section.label==='回避'&&onCreate&&<Button compact disabled={busy} onPress={()=>startAdd('avoid')}>回避を追加</Button>}</View>
          {section.rules.map(rule=><React.Fragment key={rule.id}><View style={[styles.row,{borderBottomWidth:StyleSheet.hairlineWidth,borderColor:theme.colors.outlineVariant,paddingVertical:4}]}>
            <Pressable style={{flex:1,minWidth:0}} disabled={!onCreate||busy} onPress={()=>edit([rule])} accessibilityRole="button" accessibilityLabel={rule.ledger_label+'を編集'}><Text variant="bodySmall">{rule.ledger_label}</Text><Text variant="labelSmall" style={{color:theme.colors.onSurfaceVariant}}>{formatDeadline(rule)}</Text></Pressable>
            {onCreate&&<Button compact disabled={busy} onPress={()=>onCreate([{...orderItem(rule,nextRank(rule.use)),direction:'prefer'}])}>優先に追加</Button>}
            {onClear&&<IconButton icon="close" size={16} style={{margin:0}} disabled={busy} accessibilityLabel={rule.ledger_label+'の設定を解除'} onPress={()=>onClear([rule])}/>}
          </View>{editing?.ids.includes(rule.id)&&editor()}</React.Fragment>)}
          {!section.rules.length&&<Text variant="labelSmall" style={{color:theme.colors.onSurfaceVariant}}>設定なし</Text>}
        </View>)}
      </View>}
    </>}
    {filter === 'all' && <>
    <View style={styles.row}>
      <ChoiceMenu label="表示用途" value={filter} options={[{value: 'all', label: '全用途'}, ...useKeys.map(key => ({value: key, label: uses[key]}))]} onChange={v => selectRole(v as TemporaryPriorityUse | 'all')} disabled={busy} />
      <NativeInput accessibilityLabel="モデルを検索" placeholder="モデルを検索…" placeholderTextColor={theme.colors.onSurfaceVariant} style={{flex: 1, minWidth: 80, borderWidth: 1, borderColor: theme.colors.outline, borderRadius: 4, paddingHorizontal: 8, paddingVertical: 5, color: theme.colors.onSurface}} value={query} onChangeText={setQuery} />
      {(onCreate || onClear) && <IconButton icon={selecting ? 'close' : 'checkbox-multiple-outline'} accessibilityLabel={selecting ? '選択を終了' : '複数選択'} size={18} style={{margin: 0}} onPress={() => {setSelecting(!selecting); setSelected(new Set());}} />}
    </View>
    {selecting && selectedRules.length > 0 && <View style={styles.row}>
      <Text variant="labelSmall">{selectedRules.length}件選択</Text>
      {onCreate && <Button compact disabled={busy} onPress={() => edit(selectedRules)}>編集</Button>}
      {onClear && <Button compact disabled={busy} onPress={() => {onClear(selectedRules); setSelected(new Set());}}>解除</Button>}
    </View>}
    {bulkEditing && editor()}
    {(['prefer','avoid'] as const).map(dir => <View key={dir} style={{borderWidth: StyleSheet.hairlineWidth, borderColor: theme.colors.outlineVariant, borderRadius: 4}}>
      <View style={[styles.row, {paddingHorizontal: 8, paddingVertical: 6, backgroundColor: theme.colors.surfaceVariant}]}>
        <Text variant="labelMedium" style={{color: dir === 'prefer' ? theme.colors.primary : theme.colors.onSurfaceVariant}}>{dir === 'prefer' ? '優先' : '回避'}</Text>
        <Text variant="labelSmall">{filtered.filter(r => r.direction === dir).length}</Text>
      </View>
      {groups(dir).map(group => {
        const rule = group[0], singleUse = false;
        const isDragging = drag?.id === rule.id;
        return <React.Fragment key={rule.id}><View testID={`model-priority-card-${rule.id}`} style={[styles.entry, {borderColor: theme.colors.outlineVariant, backgroundColor: isDragging ? theme.colors.surfaceVariant : theme.colors.surface}, singleUse && {height: ROW_HEIGHT}, isDragging && {transform: [{translateY: drag.offset}], zIndex: 10}]}>
          {selecting && <Checkbox status={group.every(r => selected.has(r.id)) ? 'checked' : 'unchecked'} onPress={() => toggle(group)} />}
          {singleUse && dir === 'prefer' && <>
            {onCreate && <DragHandle rule={rule} disabled={busy} onMove={delta => move(rule, delta)} onOffset={offset => setDrag(offset === null ? null : {id: rule.id, offset})} />}
            <Text variant="labelSmall" style={{color: theme.colors.onSurfaceVariant, minWidth: 23}}>{rule.rank ?? '自動'}</Text>
          </>}
          <View style={{flex: 1, minWidth: 0}}>
            <Pressable disabled={!onCreate || busy} onPress={() => edit(group)} accessibilityLabel={`${rule.ledger_label}を編集`}><Text variant="bodyMedium" numberOfLines={singleUse ? 1 : 2}>{rule.ledger_label}{rule.effort ? " · " + rule.effort : ""}</Text></Pressable>
            {<View style={[styles.row, {gap: 5}]}>{group.map(r => <Pressable key={r.id} disabled={!onCreate || busy} onPress={() => edit([r])} accessibilityLabel={`${r.ledger_label}の${r.use_label}を編集`}><Text variant="labelSmall" style={{color: theme.colors.onSurfaceVariant}}>{r.use_label}</Text></Pressable>)}</View>}
            <Pressable disabled={!onCreate || busy} onPress={() => edit(group, true)} accessibilityLabel={`${rule.ledger_label}の期限を変更`}><Text variant="labelSmall" numberOfLines={1} style={{color: theme.colors.onSurfaceVariant}}>{formatDeadline(rule)}</Text></Pressable>
          </View>
          {onClear && <IconButton icon="close" size={18} style={{margin: 0}} disabled={busy} accessibilityLabel={`${rule.ledger_label}（${group.map(r => r.use_label).join('・')}）の優先指示を解除`} onPress={() => onClear(group)} />}
        </View>{editing && !bulkEditing && editItems.length > 0 && editItems.every(item => group.some(r => r.id === item.id)) && editor()}</React.Fragment>;
      })}
      {!groups(dir).length && <Text variant="labelSmall" style={{padding: 8, color: theme.colors.onSurfaceVariant}}>{query ? '一致する設定なし' : '設定なし'}</Text>}
    </View>)}
    </>}

  </View>;
}
const styles = StyleSheet.create({
  container: { gap: 8 },
  row: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
  entry: {flexDirection: 'row', alignItems: 'center', gap: 4, borderTopWidth: StyleSheet.hairlineWidth, paddingHorizontal: 6, paddingVertical: 5},
});
