import { ApiError } from '../../platform';
import { readers, mentions } from './rules';
import { stableId } from '../../stableId';
import type { Ask, ChatDetail, ChatMember, ChatEvent, ChatMessage, Made, Schema, WorkApi } from './api';

// Isolated Vite preview. No session, configuration or user writes leave the browser.
export function demoResponse(path:string,method='GET') {
  if (method!=='GET') throw new ApiError(403,'見本では保存できません。');
  switch (path.split('?')[0]) {
    case '/api/v2/session': return Response.json({authenticated:true,user:{id:'demo',username:'demo',display_name:'本人',role:'admin',auth_source:'local'}});
    case '/api/capabilities': return Response.json({profile:'personal',features:{autonomous_agent_runtime:true}});
    case '/api/health': return Response.json({status:'ok'});
    case '/api/runtime/features': return Response.json({features:{},application_features:{}});
    case '/api/projects': return Response.json({projects:[]});
    case '/api/spaces': return Response.json({spaces:[]});
    case '/api/users/me/settings': return Response.json({settings:{}});
    case '/api/docs/browse': return Response.json({parent:null,nodes:[],has_children_ids:[],ancestors:[],next_cursor:null});
    case '/api/explorer/bookmarks': return Response.json({bookmarks:[]});
    case '/api/explorer/list': return Response.json({directories:[],files:[]});
    case '/api/conversations': return Response.json({conversations:[],has_more:false});
    case '/api/automations': return Response.json({automations:[{enabled:true,next_run_at:at(-1440)}]});
    case '/api/operations/actions': return Response.json([{id:'sample',action_type:'media.publish',status:'failed'}]);
    case '/api/tasks': case '/api/task-occurrences': return Response.json([]);
    default: throw new ApiError(404,'見本にこのデータはありません。');
  }
}

const examples = [
  ['sale','議事録アプリの販売ページ','blocked','値段が決まれば公開できます'],
  ['clip','クリップ取り込みの入口を1つにする','done','画像・URL・ファイルを同じ欄に入れられます'],
  ['voice','音声合成の新しいモデルを試す','running','聞き比べを作っています'],
  ['ledger','家計簿にサブスクとレシートを集める','running','読み取りの試験 31/40'],
  ['settings','設定画面の項目を引き直す','queued','担当の枠が戻るまで待っています'],
  ['report','今月の売上を集計する','queued','担当の空きを待っています'],
  ['links','壊れたリンクの修正','failed','移動先のページを開けませんでした'],
  ['login','配布用の画像を更新する','blocked','画像を登録する場所の確認です'],
] as const;

const at = (minutes=0)=>new Date(Date.now()-minutes*60000).toISOString();
function person(handle:string,state:ChatMember['state'],lead=false):ChatMember {
  return {id:handle,handle,label:handle,state,lead,kind:handle==='AoiDots'?'aoidots':'worker',
    logo:handle==='Codex'?'codex-cli':'gemini',purpose:lead?'責任者':'実装と確認',hears:'now',turns:2,unread:0,named:false};
}
function line(text:string,by='owner',ago=0):ChatMessage {
  return {id:stableId(),text,at:at(ago),by,handle:by==='owner'?'本人':by,logo:'',kind:'say',can_withdraw:by==='owner'};
}
// When each member worked: the lead first, then the others, partly at the same time.
function lanes(chat:ChatDetail,i:number):Schema['TimelineLane'][] {
  if (chat.status==='queued') return [];
  const run=(from:number,to:number|undefined,model:string,state:Schema['TimelineRun']['state'],reason:string|null=null)=>
    ({run_id:chat.id+from,model,state,reason,started_at:at(from),ended_at:to===undefined?null:at(to)});
  const live=chat.status==='running', base=live?0:i*20+10;
  return [
    {member_id:'AoiDots',label:'AoiDots',logo:'',lead:true,runs:[run(base+150,base+146,'Astra','done'),run(base+40,base+37,'Astra','done')]},
    {member_id:'Codex',label:'Codex',logo:'codex-cli',lead:false,runs:[run(base+145,base+118,'Astra','limited','quota_exhausted'),
      live?run(35,undefined,'Astra','running'):run(base+36,base+8,'Astra',chat.status==='failed'?'failed':'done')]},
    {member_id:'Gemini',label:'Gemini',logo:'gemini',lead:false,runs:[run(base+140,base+90,'Gemini Pro','done'),...(live?[run(22,undefined,'Gemini Pro','running')]:[])]},
  ].slice(0,i%3===2?2:3);
}
export function createFake() {
  let emit:(event:ChatEvent)=>void = ()=>{};
  const histories=new Map<string,ChatMessage[]>();
  const chats:ChatDetail[]=examples.map(([id,title,status,text],i)=>{
    const lead=person('AoiDots',status==='blocked'?'waiting':'resting',true);
    const worker=person('Codex',status==='running'?'running':status==='failed'?'stopped':status==='queued'?'ready':'resting');
    if (worker.state==='running') worker.doing=text;
    const members=[lead,worker];
    const rows=[line(title,'owner',210),line(text,'AoiDots',i*4+2)];
    if (id==='clip') rows.splice(0,1,
      line('画像もURLもファイルも、1か所に投げたら勝手に片付くようにして。入口が3つあって迷う','owner',60),
      line('@Codex 受け口と画面をお願いします。','AoiDots',59),
      {...line('入口をまとめました。右クリックのメニューの位置も直しました。','Codex',10),made:['menu']});
    if (id==='ledger') rows.splice(1,0,...Array.from({length:145},(_,i)=>
      line('領収書 '+(i+1)+' 枚目　'+['日付と金額を確認しました','店名の表記をそろえました','重複する明細を除きました'][i%3],'Codex',180-i)));
    histories.set(id,rows);
    return {id,card_id:'card-'+id,status,title,line:text,created_at:at(210),updated_at:at(i*4+2),
      members,members_full:members,asks:status==='blocked'?1:0,unread:i<2,pinned:i===0,priority:0,
      local:false,source:'screen',error:status==='failed'?text:null,waits_until:status==='queued'?at(-65):null};
  });
  const clip=chats[1]!;
  const made:Made[]=[{id:'menu',key:'clip-menu',chat_id:'clip',chat_title:clip.title,kind:'diff',handle:'Codex',
    member_id:'Codex',version:2,versions:2,title:'ClipMenu.tsx',summary:'メニューを押した場所に表示',added:2,removed:1,
    path:'src/ClipMenu.tsx',files:1,at:at(10),seen:false,can_undo:true,landed:{branch:'main',commit:'ac35dd8',live_at:at(5)}}];
  const versions=[made[0]!,{...made[0]!,id:'first',version:1}];
  const page:Made={id:'preview',key:'clip-preview',chat_id:'clip',chat_title:clip.title,kind:'screen',
    member_id:'Codex',handle:'Codex',title:'取り込み画面',summary:'入口をまとめました',at:at(12),version:1,versions:1,seen:true,can_undo:false,mime:'text/html'};
  clip.made=[...made,page];
  clip.decisions=[{id:'d1',by:'AoiDots',handle:'AoiDots',at:at(57),text:'行き先に迷った物は総合倉庫に入れる'}];
  const asks:Ask[]=chats.filter(c=>c.asks).map(c=>({id:'ask-'+c.id,chat_id:c.id,chat_title:c.title,member_id:'AoiDots',
    place:'chat',handle:'AoiDots',kind:c.id==='sale'?'choice':'text',question:c.id==='sale'?'月額はいくらにしますか？':'配布先の名前を教えてください',
    choices:c.id==='sale'?['980円','1,480円'].map((label,i)=>({label,id:String(i),recommended:i===0,detail:''})):[],
    about:c.line,state:'open',version:1,can_reopen:false,at:c.updated_at}));
  const diary:Schema['DiaryEntry'][]=[{id:'morning',kind:'morning',state:'done',at:at(120),can_undo:true,
    text:'昨日の会話から仕事のルールを1件整理しました',effects:[{label:'クリップの行き先',before:'毎回聞く',after:'総合倉庫',changed_since:false}]}];
  const missing=():never=>{throw new ApiError(404,'見つかりません。');};
  const get=(key:string)=>chats.find(c=>c.id===key || c.card_id===key)??missing();
  const history=(key:string)=>histories.get(get(key).id)!;
  const ask=(id:string)=>asks.find(a=>a.id===id)??missing();
  const open=()=>asks.filter(a=>a.state==='open');
  function change(c:ChatDetail,data:Partial<ChatDetail>) {
    Object.assign(c,data,{updated_at:at()});
    emit({type:'chat.changed',chat:structuredClone(c),chat_id:c.id});
    return structuredClone(c);
  }
  function answer(a:Ask,data:Partial<Ask>) {
    Object.assign(a,data,{version:a.version+1});
    emit({type:'chat.ask',ask:structuredClone(a)});
    const chat=get(a.chat_id);
    chat.members_full!.find(m=>m.id===a.member_id)!.state=a.state==='open'?'waiting':'running';
    const summary=a.state==='open'?a.about:'返事を受け取り、続きを進めています';
    change(chat,{line:summary,status:a.state==='open'?'blocked':'running',asks:a.state==='open'?1:0});
    return structuredClone(a);
  }
  function note(chat:ChatDetail,text:string) {
    const message:ChatMessage={...line(text,'note'),kind:'note'};
    history(chat.id).push(message);
    emit({type:'chat.message',chat_id:chat.id,message});
  }
  const started=new Map<string,ChatDetail>();
  const api:WorkApi={
    chats:async p=>({chats:structuredClone(chats.filter(c=>(!p?.status || p.status.split(',').includes(c.status)) &&
      (!p?.q || c.title.includes(p.q)))),more:false}),
    today:async()=>structuredClone({asks:open(),look:made[0]!.seen?[]:[{chat_id:clip.id,title:clip.title,summary:clip.line,at:clip.updated_at,made}],
      look_more:0,running:chats.filter(c=>c.status==='running'),queued:chats.filter(c=>c.status==='queued'),
      failed:chats.filter(c=>c.status==='failed'),diary,paused:false}),
    detail:async key=>structuredClone({...get(key),asks_open:open().filter(a=>a.chat_id===get(key).id)}),
    messages:async(key,p)=>{
      const rows=history(key),limit=p?.limit??60;
      const index=rows.findIndex(m=>m.id===(p?.around??p?.before??p?.after));
      const end=p?.before?index:p?.after?index+1+limit:p?.around?index+Math.ceil(limit/2):rows.length;
      return {messages:structuredClone(rows.slice(Math.max(0,end-limit),end)),more_before:end>limit,more_after:end<rows.length};
    },
    start:async data=>{
      const prev=started.get(data.client_message_id);
      if (prev) return prev;
      const id=stableId(),members=[person('Codex','running',true)];
      const chat:ChatDetail={id,card_id:id,task_id:data.task_id??null,project_id:data.project_id??null,title:data.title||data.text.slice(0,40)||'新しいチャット',status:'running',
        members,members_full:members,asks:0,line:data.text,unread:false,pinned:false,priority:0,source:'screen',local:false,created_at:at(),updated_at:at()};
      chats.unshift(chat);
      started.set(data.client_message_id,chat);
      histories.set(id,[{...line(data.text),...data}]);
      return change(chat,{});
    },
    say:async(key,data)=>{
      const rows=history(key);
      const old=rows.find(m=>m.client_message_id===data.client_message_id);
      if (old) return old;
      const row={...line(data.text),client_message_id:data.client_message_id,refs:data.refs??[],attachments:data.attachments??[]};
      rows.push(row);
      emit({type:'chat.message',chat_id:key,message:row});
      const chat=get(key);
      const members=chat.members_full!;
      const [named]=mentions(data.text,['Codex','Antigravity']);
      for (const handle of named) if (!members.some(m=>m.handle===handle)) members.push(person(handle,'ready'));
      const makers=(data.refs??[]).flatMap(ref=>'made_id' in ref && ref.made_id?['Codex']:[]);
      const {now}=readers('owner',data.text,members,{to:data.to??[],makers,reply_to:rows.find(m=>m.id===data.reply_to)?.by??null});
      for (const m of members) if (now.includes(m.id)) m.state='running';
      if (chat.status==='cancelled') note(chat,now.join('、')+' が再開しました');
      change(chat,{line:data.text,status:'running',members});
      if (chat===clip && data.refs?.some(r=>r.kind==='diff')) {
        const version=versions.length+1;
        const revision={...made[0]!,version,versions:version,id:'menu-'+version,at:at(),seen:false,summary:'表示位置を画面内に収めました'};
        versions.unshift(revision);
        made[0]=revision;
        const message={...line(revision.summary,'Codex'),made:[revision.id]};
        rows.push(message);
        emit({type:'chat.made',chat_id:key,made:revision});
        emit({type:'chat.message',chat_id:key,message});
        change(chat,{made:[revision,page],line:message.text});
      }
      return row;
    },
    withdraw:async(key,id)=>{
      const rows=history(key),index=rows.findIndex(m=>m.id===id && m.can_withdraw);
      if (index<0) throw new ApiError(409,'すでに読まれています。');
      rows.splice(index,1);emit({type:'chat.gone',chat_id:key,message_id:id});return {ok:true};
    },
    stop:async key=>{
      const members=get(key).members_full!;
      for (const member of members) {member.state='stopped';member.doing=null;}
      note(get(key),members.map(m=>m.handle).join('、')+' を止めました');
      return change(get(key),{status:'cancelled',members,line:'全員を止めました'});
    },
    again:async key=>{
      const chat=get(key);
      const lead=chat.members_full!.find(m=>m.lead)!;
      lead.state='running';
      note(chat,lead.handle+' が再開しました');
      return change(chat,{status:'running',error:null,members:chat.members_full!});
    },
    patch:async(key,data)=>change(get(key),{title:data.title??get(key).title,pinned:data.pinned??get(key).pinned,
      priority:data.priority??get(key).priority,unread:data.read?false:get(key).unread}),
    choices:async()=>({members:['Codex','Antigravity'].map(handle=>({id:handle,handle,label:handle,logo:'',hears:'now'})),models:[]}),
    invite:async(key,data)=>{
      const m={...person(data.assignee,'ready'),purpose:data.purpose};
      get(key).members_full!.push(m);change(get(key),{});return m;
    },
    member:async(key,id,data)=>{
      const m=get(key).members_full!.find(m=>m.id===id)??missing();
      if (data.lead) for(const other of get(key).members_full!) other.lead=other===m;
      m.state=data.state??m.state;m.purpose=data.purpose??m.purpose;change(get(key),{});return m;
    },
    did:async key=>({turns:[{run_id:key,handle:'Codex',started_at:at(20),state:'done',lines:[{at:at(10),kind:'tool',tool:'読み取り',what:'ClipMenu.tsx',result:'確認しました',ok:true}]}],more:false}),
    decide:async(key,data)=>{
      const decision={id:stableId(),text:data.text,by:'owner',handle:'本人',at:at()};
      change(get(key),{decisions:[...get(key).decisions??[],decision]});return decision;
    },
    undecide:async(key,id)=>{change(get(key),{decisions:(get(key).decisions??[]).filter(d=>d.id!==id)});return {ok:true};},
    timeline:async p=>({since:at((p?.hours??6)*60),chats:chats.map((chat,i)=>({chat:structuredClone(chat),lanes:lanes(chat,i).map(lane=>({...lane,
      runs:lane.runs?.filter(run=>!run.ended_at || Date.parse(run.ended_at)>=Date.now()-(p?.hours??6)*3600000)})).filter(lane=>lane.runs?.length)}))}),
    log:async p=>({more:false,groups:chats.filter(chat=>!p?.chat_id || chat.id===p.chat_id).flatMap((chat,i)=>lanes(chat,i).slice(0,2).map(lane=>({
      id:chat.id+lane.member_id,chat_id:chat.id,title:chat.title,label:lane.label,model:lane.runs?.at(-1)?.model??null,lines:[
        ...(lane.runs?.at(-1)?.ended_at?[{kind:'end' as const,tool:'',what:'',at:lane.runs.at(-1)!.ended_at!,ok:true,state:lane.runs.at(-1)!.state}]:[]),
        {kind:'tool' as const,at:at(i*9+6),tool:'テスト',what:'pnpm vitest run',ok:i%3!==0},{kind:'tool' as const,at:at(i*9+8),tool:'編集',what:'src/ClipMenu.tsx',ok:true},
        {kind:'start' as const,tool:'',what:'',at:at(i*9+12),ok:true}]})))}),
    asks:async()=>structuredClone(open()),ask:async key=>structuredClone(ask(key)),
    answer:async(key,data)=>{
      const a=ask(key);
      if (a.version!==data.version || a.state!=='open') throw new ApiError(409,'すでに返事があります。');
      return answer(a,{state:'answered',answer:data.text,choice:data.choice??null,answered_at:at(),can_reopen:true});
    },
    reopen:async key=>answer(ask(key),{state:'open',can_reopen:false,answer:null,choice:null}),
    made:async p=>({made:[...made,page].filter(m=>!p?.kind || m.kind===p.kind),more:false}),
    versions:async key=>({made:structuredClone(key===page.id?[page]:versions),more:false}),
    diff:async key=>({made_id:key,base:'123abc',head:'ac35dd8',files:[{path:'src/ClipMenu.tsx',change:'changed',added:2,removed:1,
      binary:false,cut:false,handle:'Codex',hunks:[{head:'@@ -18 +18,2 @@',lines:[{kind:'del',old:18,text:'left: offsetX'},
      {kind:'add',new:18,text:key.startsWith('menu-')?'left: Math.min(clientX, width),':'left: clientX,'},{kind:'add',new:19,text:'top: clientY'}]}]}]}),
    content:async key=>key===page.id?new Response('<style>body{font:14px sans-serif;padding:24px;color:#233443}input,button{font:inherit;padding:8px}</style><h2>クリップを追加</h2><input placeholder="画像・URL・ファイル"><button>取り込む</button>'):new Response('left: clientX,\ntop: clientY'),contentUrl:()=> 'data:text/plain,left%3A%20clientX',
    seen:async key=>{const item=versions.find(v=>v.id===key);if(item && !item.seen){item.seen=true;change(clip,{});}return {ok:true};},
    undo:async()=>Object.assign(made[0]!,{can_undo:false,undo_state:'undone' as const}),
    redo:async()=>Object.assign(made[0]!,{can_undo:true,undo_state:null}),
    diary:async()=>({entries:diary,more:false}),entry:async()=>diary[0]!,
    undoEntry:async()=>Object.assign(diary[0]!,{state:'undone' as const,can_undo:false}),
  };
  function play(receive:typeof emit,signal:AbortSignal) {
    emit=receive;
    const words=['新しいモデルで','同じ文を読み上げました。','声の違いを確認できます。'];
    const timer=setInterval(()=>{
      if (get('voice').status!=='running') {clearInterval(timer);return;}
      const delta=words.shift();
      if (delta) emit({type:'chat.stream',chat_id:'voice',run_id:'listen',member_id:'Codex',delta});
      else {
        clearInterval(timer);
        const message={...line('新しいモデルで同じ文を読み上げました。声の違いを確認できます。','Codex'),run_id:'listen'};
        history('voice').push(message);emit({type:'chat.message',chat_id:'voice',message});
        const voice=get('voice');
        for (const member of voice.members_full!) {member.state='resting';member.doing=null;}
        change(voice,{status:'done',line:message.text,unread:true});
      }
    },3500);
    signal.addEventListener('abort',()=>clearInterval(timer),{once:true});
  }
  return {api,play};
}