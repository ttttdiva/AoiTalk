import { expect, test } from 'vitest';
import type { ChatMessage, Conversation } from './conversation';
import { planRegeneration } from './regeneration';

const session:Conversation={id:'s',character_name:'',agent_id:'a',project_id:'p'};
const source:ChatMessage={id:'u',session_id:'s',role:'user',sender_id:'owner',content:'確認して',metadata:{
  attachments:[{name:'memo.txt',path:'memo.txt'}],
  ...{context_project_hint_id:'p',generation_profile:'autonomous_work'},
}};
const answer:ChatMessage={id:'a1',session_id:'s',role:'assistant',parent_message_id:'u',content:'完了'};
const after:ChatMessage={id:'u2',session_id:'s',role:'user',parent_message_id:'a1',content:'次の質問'};
test('同じ入力を現会話の読み取り専用分岐として送る',()=>{
  const plan=planRegeneration(session,[source,answer],answer,'owner','new');
  expect('body' in plan && plan.body).toMatchObject({message:source.content,edit_message_id:'u',
    client_message_id:'new',generation_profile:'review',attachments:source.metadata?.attachments,include_project_context:true});
});
test('エラー回答でも親入力が確定していれば同じ分岐で再実行できる',()=>{
  const failed={...answer,metadata:{is_error:true}};
  expect('body' in planRegeneration(session,[source,failed],failed,'owner','new')).toBe(true);
});
test('過去回答は直前ではなく親IDを使い、元の履歴を変更しない',()=>{
  const rows=[source,answer,after], prior=JSON.stringify(rows);
  const plan=planRegeneration(session,rows,answer,'owner','new');
  expect('body' in plan && plan.body.edit_message_id).toBe('u');
  expect(JSON.stringify(rows)).toBe(prior);
  expect('reason' in planRegeneration(session,[answer,after],answer,'owner','new')).toBe(true);
});
test('専用コマンド、共有/アプリ会話、他人の元入力を再実行しない',()=>{
  for(const row of [{...source,content:'/inbox x'},{...source,metadata:{...source.metadata,...{command_capabilities:['work_intake']}}},{...source,sender_id:'other'}])
    expect('reason' in planRegeneration(session,[row,answer],answer,'owner','new')).toBe(true);
  expect('reason' in planRegeneration({...session,is_group_chat:true},[source,answer],answer,'owner','new')).toBe(true);
  expect('reason' in planRegeneration({...session,app_id:'external'},[source,answer],answer,'owner','new')).toBe(true);
});
test('対象が別会話・削除済み・非アクティブなら再実行を拒む',()=>{
  for(const row of [{...answer,session_id:'other'},{...answer,deleted_at:'2027-01-01'},{...answer,is_active_branch:false}])
    expect('reason' in planRegeneration(session,[source,row],row,'owner','new')).toBe(true);
});
