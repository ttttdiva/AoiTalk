// Rebuild visible text and shapes only. Never clone URLs, handlers, user input or live media.
const privateContent='input,textarea,select,[contenteditable],[data-private],[data-sensitive],iframe,canvas,video,audio,object,embed,img,script,style,template,[hidden]';
const properties=('display box-sizing width height padding margin gap flex flex-direction align-items justify-content '+
  'border-radius border-width border-color border-style background-color color font-family font-weight font-size '+
  'line-height letter-spacing white-space text-align overflow-wrap overflow opacity fill stroke stroke-width').split(' ');

export function visibleText(element:Element) {
  if (element.closest(privateContent)) return '';
  const walker=element.ownerDocument.createTreeWalker(element,NodeFilter.SHOW_TEXT);
  let text='';
  while (walker.nextNode() && text.length<2000) {
    const node=walker.currentNode;
    const parent=node.parentElement!;
    if (!parent.closest(privateContent) && parent.getClientRects().length && getComputedStyle(parent).visibility==='visible')
      text+=' '+node.textContent?.trim();
  }
  return text.trim().slice(0,2000).toWellFormed();
}

function render(node:Element):Element {
  const svg=node.namespaceURI==='http://www.w3.org/2000/svg';
  const tag=svg && /^(svg|g|path|circle|rect|line|polyline|polygon)$/.test(node.localName)?node.localName:'div';
  const part=document.createElementNS(tag==='div'?'http://www.w3.org/1999/xhtml':'http://www.w3.org/2000/svg',tag);
  if (svg) for (const key of ['viewBox','d','points','cx','cy','r','x','y','x1','x2','y1','y2']) {
    const value=node.getAttribute(key);
    if (value) part.setAttribute(key,value);
  }
  const style=getComputedStyle(node);
  part.setAttribute('style',properties.map(key=>key+':'+style.getPropertyValue(key)).filter(v=>!v.includes('url(')).join(';'));
  if (!node.matches(privateContent) && style.visibility==='visible' && style.display!=='none') {
    for (const child of node.childNodes) {
      if (child.nodeType===Node.TEXT_NODE) part.append(child.textContent??'');
      if (child.nodeType===Node.ELEMENT_NODE) part.append(render(child as Element));
    }
  }
  return part;
}

export async function capture(element:Element):Promise<Blob|null> {
  try {
    const {width,height}=element.getBoundingClientRect();
    if (!width || !height || width>1600 || height>1200 || element.closest(privateContent) ||
        element.querySelectorAll('*').length>300) return null;
    const root=render(element);
    root.setAttribute('style',root.getAttribute('style')+';margin:0');
    const xml=new XMLSerializer().serializeToString(root);
    const image=new Image();
    image.src='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(
      `<svg xmlns="http://www.w3.org/2000/svg" width="${Math.ceil(width)}" height="${Math.ceil(height)}"><foreignObject width="100%" height="100%">${xml}</foreignObject></svg>`);
    await image.decode();
    const canvas=document.createElement('canvas');
    canvas.width=image.width;
    canvas.height=image.height;
    const context=canvas.getContext('2d');
    if (!context) return null;
    context.fillStyle=getComputedStyle(document.body).backgroundColor;
    context.fillRect(0,0,image.width,image.height);
    context.drawImage(image,0,0);
    return await new Promise<Blob|null>(resolve=>canvas.toBlob(resolve));
  } catch { return null; }
}
