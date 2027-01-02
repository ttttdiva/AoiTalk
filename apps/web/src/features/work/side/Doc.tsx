import { createSignal, For, Show } from 'solid-js';
import { browse } from '../../docs/api';
import { label, typedBlock, type Doc } from '../../docs/model';
import { Glyph } from '../../docs/navigation';
import { Title } from '../../docs/outline';
import { side, type SideProps } from '../Side';
import { Item, Resource } from './resource';
import { docRef } from './resourcePoint';
import css from './resource.module.css';

function Row(props:{node:Doc; title?:boolean}) {
  return <Item target={docRef(props.node)} title={!!props.title}>
    <Title value={label(props.node) || '空の段落'} open={id=>side.open('doc',id)}/>
    <Show when={typedBlock(props.node)}><pre>{String(props.node.body_json?.content??'')}</pre></Show>
    <Show when={props.node.description}><p>{props.node.description}</p></Show>
  </Item>;
}

function Branch(props:{panel:SideProps; id:string; cursor?:string; root?:boolean}) {
  const [more,setMore]=createSignal(false);
  return <Resource screen={props.panel.screen} id={props.id} quote={props.root ? props.panel.target?.quote : null}
    load={(id,signal)=>browse(id,props.cursor??null,signal)}>{page=>{
      const parents=new Set(page.has_children_ids);
      return <>
        <Show when={props.root && page.parent} keyed>{node=><Row node={node} title/>}</Show>
        <For each={page.nodes}>{node=>{
          const [open,setOpen]=createSignal(false);
          return <>
            <div class={css.entry}>
              <Show when={parents.has(node.id)} fallback={<span aria-hidden="true">•</span>}>
                <button type="button" aria-label={label(node)+'の下の項目'} aria-expanded={open()?'true':'false'}
                  onClick={()=>setOpen(value=>!value)}><Glyph name={open()?'open':'fold'}/></button>
              </Show>
              <Row node={node}/>
            </div>
            <Show when={open()}><div class={css.children}><Branch panel={props.panel} id={node.id}/></div></Show>
          </>;
        }}</For>
        <Show when={page.next_cursor} keyed>{cursor=>
          <Show when={more()} fallback={<button onClick={()=>setMore(true)}>続きを表示</button>}>
            <Branch panel={props.panel} id={props.id} cursor={cursor}/>
          </Show>}
        </Show>
      </>;
    }}</Resource>;
}

export default function DocPanel(props:SideProps) {
  return <div class={css.panel}><Branch panel={props} id={props.id} root/></div>;
}
