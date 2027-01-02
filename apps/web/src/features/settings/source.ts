import {createContext, createSignal, onSettled, useContext} from 'solid-js';
import {api, message} from '../../platform';

export function createSources() {
  const lifetime = new AbortController();
  const jobs: {priority:number; run:()=>Promise<void>}[] = [];
  let active = 0;
  function drain() {
    while (active < 4 && jobs.length && !lifetime.signal.aborted) {
      const job = jobs.shift()!;
      active++;
      void job.run().finally(() => { active--; drain(); });
    }
  }
  function enqueue(run:()=>Promise<void>, priority=0) {
    jobs.push({priority,run});
    jobs.sort((a,b) => a.priority-b.priority);
    queueMicrotask(drain);
  }
  function resource<T>(path:string, priority:number) {
    const [data,setData] = createSignal<T>();
    const [failure,setFailure] = createSignal<unknown>();
    const [refreshing,setRefreshing] = createSignal(true);
    let revision = 0;
    let complete:Promise<void>;
    let last:T;
    let problem:unknown;
    function patch(next:T) {
      revision++;
      last=next;
      problem=undefined;
      setData(() => next);
      setFailure(undefined);
      setRefreshing(false);
    }
    function refresh() {
      const request = ++revision;
      if (request>1) setRefreshing(true);
      if (revision>1) setFailure(undefined);
      let done!:()=>void;
      complete=new Promise(resolve=>{done=resolve;});
      const fetchData=async () => {
        if (request !== revision) return;
        try {
          const value = await api<T>(path,{signal:lifetime.signal});
          if (!lifetime.signal.aborted && request === revision) patch(value);
        } catch (reason) {
          if (!lifetime.signal.aborted && request === revision) {
            problem=reason;
            setFailure(reason);
            setRefreshing(false);
          }
        }
      };
      enqueue(()=>fetchData().finally(done),priority);

    }
    refresh();
    async function read() {
      await complete;
      lifetime.signal.throwIfAborted();
      if (problem) throw problem;
      return last;
    }
    return {read, data, failure, error:() => failure() ? message(failure()) : '', refreshing, refresh, patch};
  }
  function fork() {
    const cache=new Map<string,ReturnType<typeof resource<unknown>>>();
    function get<T>(path:string,priority=0) {
      let item = cache.get(path);
      if (!item) {
        item = resource<unknown>(path,priority);
        cache.set(path,item);
      }
      return item as ReturnType<typeof resource<T>>;
    }
    function schedule<T>(load:()=>Promise<T>,priority=0) {
      return new Promise<T>((resolve,reject)=>{
        enqueue(async()=>{
          try {resolve(await load());} catch (reason) {reject(reason);}
        },priority);
      });
    }
    function invalidate(path:string) {
      cache.delete(path);
    }
    return {get,invalidate,enqueue,schedule,fork,dispose(){lifetime.abort();jobs.length=0;cache.clear();}};
  }
  return fork();
}

export const Sources = createContext<ReturnType<typeof createSources>|null>(null);
export const Priority = createContext(0);
export function useSources() {
  const shared = useContext(Sources);
  if (shared) return shared;
  const local = createSources();
  onSettled(() => local.dispose);
  return local;
}
export function useSource<T>(path:string) {
  return useSources().get<T>(path,useContext(Priority));
}
export function useLoad(run:(signal:AbortSignal)=>Promise<void>, priority=useContext(Priority)) {
  const sources = useSources();
  onSettled(() => {
    const controller = new AbortController();
    sources.enqueue(async () => {
      if (!controller.signal.aborted) await run(controller.signal);
    },priority);
    return () => controller.abort();
  });
}
