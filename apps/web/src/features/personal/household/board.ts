import { sendFile } from '../../../upload';
import { createEffect, createSignal, onSettled, untrack } from 'solid-js';
import type { components } from '../../../openapi';
import { api, ApiError, json, message } from '../../../platform';
import { idPart } from '../../docs/api';
import type { Board, Entry, Recurring, Source } from './stats';

type Schema = components['schemas'];
export type EntryChange = Partial<Schema['LedgerEntryUpdateRequest']>;
export type RecurringChange = Schema['LedgerRecurringChange'];
export const base = '/api/docs/supertag-apps/ledger';
type RowState = {busy:boolean; percent?:number; error:string; retry?:() => void};

/** 家計簿の読み込みと自動保存。入力はすぐ画面へ反映し、保存に失敗した行だけ再試行を出す。 */
export function createBoard(online:() => boolean) {
  const [board,setBoard] = createSignal<Board>();
  const [loading,setLoading] = createSignal(true);
  const [error,setError] = createSignal('');
  const [states,setStates] = createSignal<Record<string,RowState>>({});
  const queues = new Map<string,Promise<unknown>>();
  let disposed = false;
  onSettled(() => () => {disposed = true;});

  async function load() {
    setLoading(true);
    setError('');
    try {
      let next = await api<Board>(base + '/dashboard');
      // 新しい領収書や購入記録があれば、明細にしてから見せる。
      if (next.sources.some(row => row.state === 'new')) {
        await api<Schema['LedgerSyncResult']>(base + '/sync',{method:'POST',timeoutMs:180_000} as RequestInit);
        next = await api<Board>(base + '/dashboard');
      }
      if (!disposed) setBoard(next);
    } catch (reason) {
      if (!disposed) setError(message(reason));
    } finally {
      if (!disposed) setLoading(false);
    }
  }
  createEffect(online,ready => {if (ready && !untrack(board)) void load();});

  const mark = (id:string,state:RowState) => {if (!disposed) setStates(all => ({...all,[id]:state}));};
  /** 同じ行の保存は順番に送る。後から入れた値が前の応答で戻らない。 */
  function write<T>(id:string,call:() => Promise<T>,done:(value:T) => void) {
    mark(id,{busy:true,error:''});
    const task = (queues.get(id) ?? Promise.resolve()).then(call).then(value => {
      if (!disposed) done(value);
      if (queues.get(id) === task) mark(id,{busy:false,error:''});
    },reason => mark(id,{busy:false,error:message(reason),retry:() => write(id,call,done)}));
    queues.set(id,task);
  }
  const entries = (change:(rows:Entry[]) => Entry[]) => setBoard(now => now && {...now,entries:change(now.entries)});
  const place = (id:string,change:Partial<Entry>) => entries(rows => rows.map(row => row.id === id ? {...row,...change} : row));

  function saveEntry(row:Entry,change:EntryChange) {
    const local = Object.fromEntries(Object.entries(change).filter(([,value]) => value != null)) as Partial<Entry>;
    place(row.id,{...local,...(change.date && {date_precision:'日' as const})});
    write(row.id,() => api<Schema['LedgerEntryMutationResult']>(base + '/entries/' + idPart(row.id),json('PATCH',change)),reply => {
      if (reply.entry.id !== row.id) throw new ApiError(409,'反映結果を確認できません。');
      place(row.id,Object.fromEntries(Object.keys(local).map(key => [key,reply.entry[key as keyof typeof reply.entry]])) as Partial<Entry>);
    });
  }
  function removeEntry(row:Entry) {
    write(row.id,() => api<Schema['LedgerEntryDeleteResult']>(base + '/entries/' + idPart(row.id),{method:'DELETE'}),reply => {
      if (!reply.deleted || reply.id !== row.id) throw new ApiError(409,'削除結果を確認できません。');
      setBoard(now => now && {...now,entries:now.entries.filter(item => item.id !== row.id),
        sources:now.sources.map(item => item.entry_id === row.id ? {...item,state:'removed' as const,entry_id:null} : item)});
    });
  }
  function addEntry(values:Schema['LedgerEntryCreateRequest'],done:() => void,source?:Source) {
    write(source?.id ?? 'new',() => api<Schema['LedgerEntryMutationResult']>(base + '/entries',json('POST',values)),reply => {
      const entry:Entry = {...reply.entry,origin:source ? source.kind : 'ledger',date_precision:'日',item_type:source?.item_type ?? ''};
      setBoard(now => now && {...now,entries:[entry,...now.entries.filter(row => row.id !== entry.id)],
        sources:now.sources.map(row => row.id === source?.id ? {...row,state:'linked' as const,entry_id:entry.id} : row)});
      done();
    });
  }
  function attach(row:Entry,file:File) {
    const path = base + '/entries/' + idPart(row.id) + '/receipts';
    write(row.id,() => sendFile<Schema['LedgerReceipt']>(path,file,{
      ...(/^(image|video)\//.test(file.type) && { destination:{album:'true'} }),
      progress:(_,percent) => mark(row.id,{busy:true,error:'',percent}),
    }),
      receipt => entries(rows => rows.map(item => item.id === row.id ? {...item,receipts:[...item.receipts ?? [],receipt]} : item)));
  }
  function saveRecurring(row:Recurring | undefined,change:RecurringChange,done?:() => void) {
    const put = (next:Recurring) => setBoard(now => now && {...now,recurring:now.recurring.some(item => item.id === next.id)
      ? now.recurring.map(item => item.id === next.id ? next : item) : [...now.recurring,next]});
    if (row) put({...row,...change} as Recurring);
    write(row?.id ?? 'recurring',() => api<Recurring>(base + '/recurring' + (row ? '/' + idPart(row.id) : ''),
      json(row ? 'PATCH' : 'POST',change)),reply => {put(reply); done?.();});
  }
  function saveBudget(category:string,amount:number) {
    write('budget',() => api<Schema['LedgerBudget']>(base + '/budgets',json('PUT',{category,amount,month:'default'})),reply =>
      setBoard(now => now && {...now,budgets:[...now.budgets.filter(row => row.id !== reply.id),
        {id:reply.id,month:reply.month,category:reply.category,amount:reply.amount}]}));
  }
  return {board,loading,error,load,saveEntry,removeEntry,addEntry,attach,saveRecurring,saveBudget,
    state:(id:string) => states()[id] ?? {busy:false,error:''}};
}
export type BoardStore = ReturnType<typeof createBoard>;
