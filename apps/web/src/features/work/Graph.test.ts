import { expect, test, vi } from 'vitest';
import bundle from '../../../../../shared/kohaku/graph.js?raw';

// Compare the two inputs in the shipped KT GraphSurface, including layout and SVG routing.
test('担当全体とKT詳細が同じ小型ノード・ポートを使い、実親子と出力だけを結ぶ', async()=>{
  // Graph.tsx creates a new sandbox for each graph_id, not a second session in the same page.
  const frames:HTMLIFrameElement[]=[];
  function mount(){
    const frame=document.createElement('iframe');
    frames.push(frame);
    document.body.append(frame);
    const w=frame.contentWindow! as Window & typeof globalThis;
    const doc=w.document;
    doc.body.innerHTML='<div id="app"></div>';
    w.matchMedia=media=>({media,matches:false,onchange:null,addListener(){},removeListener(){},
      addEventListener(){},removeEventListener(){},dispatchEvent(){return true;}});
    for (const prop of ['clientWidth','offsetWidth','clientHeight','offsetHeight']) {
      Object.defineProperty(w.HTMLElement.prototype,prop,{get(this:HTMLElement){
        const wide=prop.endsWith('Width');
        return parseInt(wide?this.style.width:this.style.height) || (wide?1200:750);
      }});
    }
    w.ResizeObserver=class {
      constructor(private cb:ResizeObserverCallback) {}
      observe(target:HTMLElement){
        queueMicrotask(()=>{
          const contentRect=new w.DOMRect(0,0,target.clientWidth,target.clientHeight);
          const size={inlineSize:contentRect.width,blockSize:contentRect.height};
          this.cb([{target,contentRect,borderBoxSize:[size],contentBoxSize:[size],devicePixelContentBoxSize:[size]}],this);
        });
      }
      unobserve(){} disconnect(){}
    };
    w.eval(bundle);
    const port={onmessage:vi.fn(),postMessage:vi.fn()};
    const init=new w.MessageEvent('message',{source:w.parent,data:{type:'init'}});
    w.dispatchEvent(Object.defineProperty(init,'ports',{value:[port]}));
    const send=(graph:object,member_id='')=>port.onmessage({data:{type:'snapshot',
      data:{graph,member_id,editable:!!member_id,messages:[],levels:[]}}});
    const node=(id:string)=>doc.querySelector<HTMLElement>(`.vue-flow__node-creature[data-id="${id}"]`)!;
    const edge=(id:string)=>doc.querySelector(`.vue-flow__edge[data-id="${id}"]`);
    function card(id:string) {
      const n=node(id);
      expect(n.querySelector('.kt-graph-creature > .kt-graph-head .kt-graph-text-name')).toBeTruthy();
      const ports=Array.from(n.querySelectorAll<HTMLElement>('.kt-graph-ports > button.kt-graph-port'),p=>p.dataset.port);
      return [n.style.width,n.style.height,...ports];
    }
    // Read coordinates from the actual KT port buttons, not the API's endpoint fields.
    function point(id:string,port:string) {
      const n=node(id);
      const pos=n.style.transform.match(/-?[\d.]+(?=px)/g)!.map(Number);
      const {left,top}=n.querySelector<HTMLElement>(`[data-port="${port}"]`)!.style;
      return [pos[0]!+parseFloat(left)*(left.endsWith('%')?n.offsetWidth/100:1),
        pos[1]!+parseFloat(top)*(top.endsWith('%')?n.offsetHeight/100:1)];
    }
    function connection(id:string,from:string,to:string,wire=false) {
      const line=edge(id)!;
      const path=line.querySelector('.vue-flow__edge-path')!.getAttribute('d')!.match(/-?[\d.]+/g)!.map(Number);
      expect(path.slice(0,2)).toEqual(point(from,wire?'give':'say'));
      expect(path.slice(-2)).toEqual(point(to,wire?'take':'hear'));
      // GraphEdge draws a filled arrow at the rim of the receiving port, not marker-end.
      const tip=line.querySelector('path[fill]:not([fill="none"])')!.getAttribute('d')!.match(/-?[\d.]+/g)!.map(Number);
      expect(Math.hypot(tip[0]!-path.at(-2)!,tip[1]!-path.at(-1)!)).toBeCloseTo(7);
    }
    return {doc,send,node,edge,card,connection};
  }
  try {
    const detail=mount();
    const output_edges=[{from:'a',to_creature_id:'b',edge_id:'ab'}];
    detail.send({graph_id:'session',name:'KT',channels:[],output_edges,creatures:[
      {creature_id:'a',name:'coder',model:'internal',subagents:['configured']},
      {creature_id:'b',name:'reviewer',parent_creature_id:'a'},
    ]},'lead');
    await vi.waitFor(()=>expect(detail.edge('wire:session:a:ab')).toBeTruthy(),{timeout:4000});
    const native=detail.card('a');
    expect(native).toEqual(['208px','76px','hear','take','say','give']);
    expect(detail.node('a').textContent).toContain('coder');
    expect(detail.doc.querySelectorAll('.vue-flow__node-creature')).toHaveLength(2);
    expect(detail.doc.querySelector('[data-control="graph.add"]')).toBeTruthy();
    detail.connection('wire:session:a:ab','a','b',true);

    const {doc,send,node,edge,card,connection}=mount();

    const creatures=[
      {creature_id:'lead',role:'責任者',name:'AoiDots',model:'GPT 5(Codex)',provider:'codex',state:'作業中',status:'busy'},
      {creature_id:'a',parent_creature_id:'lead',role:'実装',name:'Opus 4(Claude Code)',model:'Opus 4(Claude Code)',provider:'claude-code',state:'準備中'},
      {creature_id:'b',parent_creature_id:'lead',role:'確認',name:'検算',model:'Gemini 2.5 Pro(Gemini API)',provider:'gemini',state:'停止中',status:'stopped'},
      {creature_id:'lost',parent_creature_id:'missing',role:'調査',name:'調査',model:'未選択',state:'空き待ち',relation:'親未確認'},
    ];
    const graph={graph_id:'work:fixture',kind:'work',name:'担当全体',creatures,channels:[],
      output_edges:[...output_edges,{from:'lost',to_creature_id:'missing',edge_id:'bad'}]};
    send(graph);
    await vi.waitFor(()=>expect(edge('lin:lead:a')).toBeTruthy(),{timeout:4000});
    expect(doc.documentElement.classList.contains('readonly')).toBe(true);
    expect(doc.querySelector('.vue-flow__controls-zoomin')).toBeTruthy();
    expect(doc.querySelector('.work-node')).toBeNull();
    for (const [id,brand,model] of [['lead','codex','GPT 5'],['a','claudecode','Opus 4'],['b','gemini','Gemini 2.5 Pro']] as const) {
      expect(card(id)).toEqual(native);
      expect(node(id).querySelector(`[data-provider-brand="${brand}"] path`)).toBeTruthy();
      expect(node(id).querySelector('.kt-graph-text-line .font-mono')?.textContent).toBe(model);
    }
    expect(node('a').textContent).toContain('実装');
    expect(node('a').textContent).toContain('準備中');
    expect(node('b').textContent).toContain('停止中');
    expect(node('lost').textContent).toContain('親未確認');
    expect(node('lost').textContent).toContain('未選択');
    connection('lin:lead:a','lead','a');
    connection('lin:lead:b','lead','b');
    connection('wire:work:fixture:a:ab','a','b',true);
    expect(doc.querySelectorAll('.vue-flow__edge')).toHaveLength(3);
    send({...graph,creatures:creatures.map(c=>c.creature_id==='a'?{...c,state:'作業中'}:c)});
    await vi.waitFor(()=>expect(node('a').textContent).toContain('作業中'));
  } finally { for (const frame of frames) frame.remove(); }
},12000);
