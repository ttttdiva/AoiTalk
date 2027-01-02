import { fireEvent,render,screen,waitFor } from '@solidjs/testing-library';
import { createSignal,flush } from 'solid-js';
import { afterEach,expect,test,vi } from 'vitest';
import { PetProvider } from './index';
import Settings from './Settings';

const key = 'aoitalk-pet-view-v1:me';
const revision = '00000000-0000-4000-8000-000000000001';
const pet = {revision, updatedAt:'2026-12-15T10:30:00Z',
  manifest:{displayName:'テスト',description:'サンプル',spriteVersionNumber:2,spritesheetPath:'spritesheet.png'}};
const findPet = () => screen.findByRole('button',{name:/テストの移動・手振り・なでる/});
const visible = () => screen.queryByRole('button',{name:/テストの移動・手振り・なでる/});
const capabilities = {profile:'personal',features:{entertainment:true}};

function arrange() {
  vi.stubGlobal('matchMedia',() => ({matches:false,addEventListener:vi.fn(),removeEventListener:vi.fn()}));
  vi.stubGlobal('createImageBitmap',vi.fn(async() => ({width:1536,height:2288,close:vi.fn()})));
  vi.spyOn(HTMLCanvasElement.prototype,'getContext').mockReturnValue({drawImage:vi.fn(),clearRect:vi.fn()} as unknown as CanvasRenderingContext2D);
  const calls = vi.fn(async (url:string) => url.startsWith('/api/pets/image?revision=') ?
    new Response('sprite',{headers:{'Content-Type':'image/png'}}) : Response.json({pet}));
  vi.stubGlobal('fetch',calls);
  return calls;
}
afterEach(()=>{localStorage.clear();vi.restoreAllMocks();vi.unstubAllGlobals();});

test('表示指定のない利用者は登録画像を読み込まず、設定から表示できる',async()=>{
  const calls=arrange();
  const [settings,show] = createSignal(false);
  render(() => <PetProvider actor="me" capabilities={capabilities} online>
    <button onClick={()=>show(true)}>設定へ</button>{settings() ? <Settings/> : null}
  </PetProvider>);
  flush();
  expect(calls).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('設定へ'));flush();
  const toggle=await screen.findByLabelText('ペットを表示する');
  expect(toggle).not.toBeChecked();
  expect(visible()).toBeNull();
  fireEvent.click(toggle);flush();
  const pet=await findPet();
  expect(screen.queryByText('表示位置をリセット')).toBeNull();
  fireEvent.keyDown(pet,{key:'ArrowLeft'});flush();
  fireEvent.click(screen.getByText('表示位置をリセット'));flush();
  expect(screen.queryByText('表示位置をリセット')).toBeNull();
  expect(JSON.parse(localStorage.getItem(key)!).enabled).toBe(true);
  fireEvent.click(screen.getByRole('button',{name:'ペットを非表示'}));flush();
  expect(visible()).toBeNull();
  expect(JSON.parse(localStorage.getItem(key)!).enabled).toBe(false);
});

test('フォーカス中の移動は16px、Homeで初期位置。別の利用者へ引き継がない',async()=>{
  const calls=arrange();
  localStorage.setItem(key,JSON.stringify({enabled:true,x:.5,y:.5,reduceMotion:true}));
  const [actor,change]=createSignal('me');
  render(()=><PetProvider actor={actor()} capabilities={capabilities} online><span>作業中</span></PetProvider>);
  const button=await findPet();
  const root=button.parentElement!;
  const x=parseFloat(root.style.left), y=parseFloat(root.style.top);
  fireEvent.keyDown(button,{key:'ArrowRight',isComposing:true});flush();
  expect(parseFloat(root.style.left)).toBe(x);
  fireEvent.keyDown(button,{key:'ArrowLeft'});flush();
  expect(parseFloat(root.style.left)).toBeCloseTo(x-16);
  fireEvent.keyDown(button,{key:'ArrowDown'});flush();
  expect(parseFloat(root.style.top)).toBeCloseTo(y+16);
  fireEvent.keyDown(button,{key:'Home'});flush();
  expect(JSON.parse(localStorage.getItem(key)!)).toMatchObject({x:.94,y:.82});
  change('other');flush();
  await waitFor(()=>expect(visible()).toBeNull());
  expect(calls).toHaveBeenCalledTimes(2);
  expect(localStorage.getItem('aoitalk-pet-view-v1:other')).toBeNull();
});

test.each([{profile:'enterprise',features:{entertainment:true}}, {profile:'personal',features:{entertainment:false}}])(
  '権限なしでは保存済みの表示設定にかかわらず通信しない',caps=>{
    const calls=arrange();
    localStorage.setItem(key,JSON.stringify({enabled:true}));
    render(()=><PetProvider actor="me" capabilities={caps} online><Settings/></PetProvider>);
    flush();
    expect(calls).not.toHaveBeenCalled();
    expect(visible()).toBeNull();
  },
);

test('削除中の412は確認した版だけを対象にし、取り直した版に対する再操作を待つ',async()=>{
  arrange();
  const next = {...pet,revision:revision.slice(0,-1)+'2',manifest:{...pet.manifest,displayName:'新しいペット'}};
  let current:typeof pet|null = pet;
  const conditions: (string|null)[] = [];
  vi.stubGlobal('fetch',vi.fn(async (url:string, init:RequestInit) => {
    if (url.includes('/image')) return new Response('sprite',{headers:{'Content-Type':'image/png'}});
    if (init.method==='DELETE') {
      const headers = new Headers(init.headers);
      conditions.push(headers.get('if-match'));
      expect(headers.has('if-none-match')).toBe(false);
      if (conditions.length===1) {
        current=next;
        return Response.json({detail:'競合'},{status:412});
      }
      current=null;
    }
    return Response.json({pet:current});
  }));
  render(() => <PetProvider actor="me" capabilities={capabilities} online><Settings/></PetProvider>);
  const remove = async () => {
    const button = await screen.findByRole('button',{name:'サーバーのペット登録を削除'});
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);flush();
    fireEvent.click(screen.getByRole('button',{name:'サーバーから削除する'}));flush();
  };
  await remove();
  await screen.findByText('登録済み: 新しいペット');
  expect(screen.getByText(/登録が変更されたため/)).toBeVisible();
  expect(conditions).toEqual(['"'+revision+'"']);
  expect(screen.queryByRole('button',{name:'サーバーから削除する'})).toBeNull();
  await remove();
  await screen.findByText('サーバーにペットが登録されていません。');
  expect(conditions).toEqual(['"'+revision+'"','"'+next.revision+'"']);
});
