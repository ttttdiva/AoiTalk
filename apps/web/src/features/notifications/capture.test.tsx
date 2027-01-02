import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type ScreenProps } from '../../platform';
import { CaptureReview } from './CaptureReview';
import { loadReview, submitReview, target } from './capture';

const owner = '06692836-f6b9-4d5a-8823-e999d1fd1ee9';
const project = 'd7db5bcd-bf34-4cf0-879d-d9be6fb3b72e';
const id = '64c27871-2c1f-4124-a528-a9d20acaa625';
const candidate = '8095e479-e177-40ec-9b22-6d3cb0789411';
const question = 'bf102d27-ac35-45df-800e-72e5b753453b';
const item = {
  id,user_id:owner,project_id:project,status:'delivered',notification_type:'knowledge_capture_question',
  read_at:null,payload:{kind:'knowledge_capture',candidate_id:candidate,question_id:question,candidate_version:3},
};
const review = {
  id:candidate,project_id:project,version:3,status:'needs_user',can_write:true,can_publish:false,
  questions:[{id:question,candidate_id:candidate,candidate_version:3,status:'pending',
    title:'確認する内容',message:'内容は正しいですか？',options:[{id:'yes',label:'確認済み'}]}],
};
const actor:ScreenProps = {
  user:{id:owner,role:'user',username:'test',auth_source:'local',display_name:'test'},
  capabilities:{profile:'personal',features:{}},route:{section:'notifications',id},
  registerGuard:()=>()=>{},navigate:vi.fn(),online:true,
};
const single = '/api/notifications?notification_id=' + id;
const read = '/api/notifications/' + id + '/read';
const detail = '/api/knowledge-capture/candidates/' + candidate;
const answer = detail + '/questions/' + question + '/answer';

function fixture() {
  let info:unknown = review;
  let notification:unknown = item;
  const writes:string[] = [];
  const http = vi.fn(async (path:string, opts:RequestInit) => {
    expect(new Headers(opts.headers).get('X-AoiTalk-Push-Owner')).toBe(owner);
    if (path === single) return Response.json([notification]);
    if (path === detail) return Response.json(info);
    if (path === read) {
      expect(screen.getByRole('dialog')).toBeInTheDocument();
      writes.push('read');
      return Response.json({...item,read_at:'now'});
    }
    if (path === answer) {
      expect(JSON.parse(String(opts.body))).toEqual({expected_candidate_version:3,option_id:'yes'});
      writes.push('answer');
      return Response.json({...review,version:4,status:'draft_ready'});
    }
    throw new Error('unexpected request');
  });
  vi.stubGlobal('fetch',http);
  return {
    http,writes, set:(next:unknown)=>{info=next;},
    notify:(next:unknown)=>{notification=next;},
  };
}

afterEach(() => {vi.unstubAllGlobals();vi.restoreAllMocks();});

describe('Knowledge review notification', () => {
  it('marks read after the matching question is visible, then rechecks before answering',async () => {
    const {writes,http} = fixture();
    render(()=><CaptureReview screen={actor} id={id} close={()=>{}} />);
    const button = await screen.findByRole('button',{name:'確認済み'});
    await waitFor(()=>expect(writes).toEqual(['read']));
    fireEvent.click(button);
    await screen.findByText('回答を保存しました。');
    expect(writes).toEqual(['read','answer']);
    expect(http.mock.calls.map(row=>row[0])).toEqual([single,detail,read,single,detail,answer]);
  });

  it('never reads or mutates a superseded, transferred or resolved notice',async () => {
    const {set,writes} = fixture();
    const signal = new AbortController().signal;
    for (const data of [{...review,version:4},{...review,project_id:owner},
      {...review,id:question},{...review,questions:[{...review.questions[0]!,status:'answered'}]}]) {
      set(data);
      await expect(loadReview(id,owner,signal)).rejects.toThrow();
    }
    expect(writes).toHaveLength(0);
  });

  it('rejects hidden targets and capability loss at action time',async () => {
    const {set,writes} = fixture();
    const signal = new AbortController().signal;
    const state = await loadReview(id,owner,signal);
    set({...review,can_write:false});
    await expect(submitReview(state,owner,signal,'answer','','yes',[])).rejects.toThrow();
    expect(()=>target({...item,payload:{...item.payload,url:'https://outside.test'}},owner)).toThrow();
    expect(()=>target({...item,user_id:project},owner)).toThrow();
    expect(()=>target({...item,notification_type:'knowledge_capture_draft'},owner)).toThrow();
    expect(writes).toHaveLength(0);
  });

  it('does not mark read when a stale candidate is rejected by the UI',async () => {
    const {set,writes} = fixture();
    set({...review,version:7});
    render(()=><CaptureReview screen={actor} id={id} close={()=>{}} />);
    await screen.findByRole('alert');
    expect(screen.queryByRole('button',{name:'確認済み'})).toBeNull();
    expect(writes).toHaveLength(0);
  });

  it('keeps Docs publication separate from ordinary write access',async () => {
    const {set,notify,writes} = fixture();
    notify({...item,notification_type:'knowledge_capture_draft',payload:{...item.payload,question_id:null}});
    set({...review,status:'draft_ready',questions:[],draft:{title:'検証した手順',resolution:'結果'}});
    render(()=><CaptureReview screen={actor} id={id} close={()=>{}} />);
    await screen.findByRole('heading',{name:'検証した手順'});
    expect(screen.queryByRole('button',{name:'Docsに反映'})).toBeNull();
    expect(screen.getByRole('button',{name:'見送る'})).toBeEnabled();
    await waitFor(()=>expect(writes).toEqual(['read']));
  });
});
