import React, { forwardRef, useEffect, useId, useRef, useState } from "react";
import { loadIrodoriTags, findContext, suggestions, acceptTag, wrapTag, SCOPED_TAGS, TIER_LABELS } from "./core.js";
import "./tag-editor.css";

export const IrodoriTagTextarea = forwardRef(function IrodoriTagTextarea({
  enabled=false, showTools=true, value="", onValueChange, onKeyDown, onClick, onBlur, onSelect, onFocus, ...props
}, forwardedRef) {
  const ref=useRef(null), id=useId(), selected=useRef({start:0,end:0}), composing=useRef(false);
  const [rows,setRows]=useState([]), [menu,setMenu]=useState(null), [active,setActive]=useState(0);
  const [tools,setTools]=useState(false), [loadError,setLoadError]=useState(false);
  useEffect(()=>{
    if(!enabled){setMenu(null);setTools(false);return;}
    let live=true;
    loadIrodoriTags().then(tags=>{if(live)setRows(tags);}).catch(()=>{if(live)setLoadError(true);});
    return ()=>{live=false;};
  },[enabled]);
  const setRef=node=>{ref.current=node;if(typeof forwardedRef==="function")forwardedRef(node);else if(forwardedRef)forwardedRef.current=node;};
  function remember(el){selected.current={start:el.selectionStart??0,end:el.selectionEnd??0};}
  function refresh(el){
    remember(el);
    if(!enabled||composing.current||el.selectionStart!==el.selectionEnd){setMenu(null);return;}
    const ctx=findContext(el.value,el.selectionStart);
    const items=suggestions(rows,ctx);
    if(!items.length||(items.length===1&&ctx.kind==="free"&&items[0].tag===ctx.query)){setMenu(null);return;}
    setActive(0);setMenu({ctx,items,caret:el.selectionStart,source:el.value});
  }
  function replace(result){
    setMenu(null);setTools(false);
    onValueChange(result.text);
    selected.current={start:result.caret,end:result.caret};
    requestAnimationFrame(()=>{if(ref.current){ref.current.focus();ref.current.setSelectionRange(result.caret,result.caret);}});
  }
  function accept(index){
    if(!menu||!menu.items[index]||ref.current?.value!==menu.source){setMenu(null);return;}
    replace(acceptTag(menu.source,menu.caret,menu.ctx,menu.items[index].tag));
  }
  function keydown(e){
    if(enabled&&menu&&!e.nativeEvent.isComposing&&e.keyCode!==229){
      if(e.key==="ArrowDown"||e.key==="ArrowUp"){e.preventDefault();e.stopPropagation();setActive((active+(e.key==="ArrowDown"?1:menu.items.length-1))%menu.items.length);return;}
      if(e.key==="Enter"||e.key==="Tab"){e.preventDefault();e.stopPropagation();accept(active);return;}
      if(e.key==="Escape"){e.preventDefault();e.stopPropagation();setMenu(null);return;}
    }
    onKeyDown?.(e);
  }
  const textarea=<textarea {...props} ref={setRef} value={value}
    aria-autocomplete={enabled?"list":undefined} aria-controls={enabled&&menu?id:undefined}
    aria-activedescendant={enabled&&menu?id+"-"+active:undefined}
    onChange={e=>{onValueChange(e.target.value);refresh(e.currentTarget);}}
    onKeyDown={keydown} onSelect={e=>{remember(e.currentTarget);onSelect?.(e);}}
    onClick={e=>{if(enabled)refresh(e.currentTarget);onClick?.(e);}}
    onFocus={e=>{remember(e.currentTarget);onFocus?.(e);}}
    onBlur={e=>{setMenu(null);onBlur?.(e);}}
    onCompositionStart={()=>{composing.current=true;setMenu(null);}} onCompositionEnd={e=>{composing.current=false;refresh(e.currentTarget);}}
  />;
  if(!enabled||props.readOnly||props.disabled)return textarea;
  return <div className="irodori-tag-editor">
    {textarea}
    {menu&&<div className="irodori-tag-menu" id={id} role="listbox" aria-label="Irodori v5 タグ候補">
      {menu.items.map((item,i)=><div role="option" aria-selected={i===active} id={id+"-"+i} key={item.tag} className={"irodori-tag-option"+(i===active?" is-active":"")} onMouseDown={e=>{e.preventDefault();accept(i);}}>
        <span>{menu.ctx.kind==="free"?item.tag:menu.ctx.kind==="close"?"</"+item.tag+">":"<"+item.tag+">…</"+item.tag+">"}</span>
        {item.tier?<small data-tier={item.tier}>{TIER_LABELS[item.tier]}</small>:<small>{item.meaning}</small>}
      </div>)}
    </div>}
    {showTools&&!props.readOnly&&!props.disabled&&<div className="irodori-tag-tools">
      <button type="button" aria-expanded={tools} onMouseDown={e=>e.preventDefault()} onClick={()=>{setMenu(null);setTools(!tools);}}>演技タグ ▾</button>
      {tools&&<div className="irodori-tag-tools-panel">
        <button type="button" onMouseDown={e=>e.preventDefault()} onClick={()=>{const p=selected.current;replace(wrapTag(value,p.start,p.end,"",true));}}>[ … ]</button>
        {SCOPED_TAGS.map(([tag,meaning])=><button type="button" key={tag} title={meaning} onMouseDown={e=>e.preventDefault()} onClick={()=>{const p=selected.current;replace(wrapTag(value,p.start,p.end,tag));}}>{tag} · {meaning}</button>)}
      </div>}
      {loadError&&<small>タグ辞書の読込に失敗しました</small>}
    </div>}
  </div>;
});
