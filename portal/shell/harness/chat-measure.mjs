export function measure(){
  const style=e=>getComputedStyle(e);
  const rgb=c=>c.match(/[\d.]+/g).map(Number);
  const luminance=c=>rgb(c).slice(0,3).map(v=>v/255<=.04045?v/3294.6:((v/255+.055)/1.055)**2.4)
    .reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
  const ratio=(a,b)=>(Math.max(luminance(a),luminance(b))+.05)/(Math.min(luminance(a),luminance(b))+.05);
  function bg(e){
    while(e){const c=style(e).backgroundColor;if(rgb(c)[3]!==0)return c;e=e.parentElement}
    return style(document.querySelector('.portal')).backgroundColor;
  }
  const pairs=new Map();
  function record(el,kind,fg,ground){
    const key=kind+fg+ground;
    if(!pairs.has(key))pairs.set(key,{kind,fg,ground,ratio:ratio(fg,ground),where:el.tagName+'.'+el.className+' / '+el.parentElement.className});
  }
  for(const el of document.querySelectorAll('.portal *')){
    const r=el.getBoundingClientRect(),s=style(el);
    if(!r.width||!r.height||r.left>=innerWidth||r.top>=innerHeight||r.bottom<=0||r.right<=0||
      el.closest('.sr-only,[hidden]')||s.visibility==='hidden'||s.opacity==='0'||el.tagName==='OPTION')continue;
    if([...el.childNodes].some(c=>c.nodeType===3&&c.textContent.trim())||el.matches('input,select,textarea,.rail-badge')){
      const ink=el.matches(':placeholder-shown')?getComputedStyle(el,'::placeholder').color:s.color;
      record(el,'text',ink,bg(el));
    }
    if(el.matches('button,input,select,textarea,summary,.composer-content') && parseFloat(s.borderTopWidth)>0 && rgb(s.borderTopColor)[3]!==0)
      record(el,'edge',s.borderTopColor,bg(el.parentElement));
    if(el.matches('button,summary') && (!parseFloat(s.borderTopWidth) || rgb(s.borderTopColor)[3]===0))
      record(el,'edge',s.color,bg(el));
    if(el.matches('.disc-mark.working'))record(el,'edge',getComputedStyle(el,'::after').borderTopColor,bg(el));
    if(el.matches('.quick-reply'))record(el,'edge',getComputedStyle(el,'::before').borderTopColor,bg(el));
    if(el.matches('.reply-steps summary'))record(el,'edge',getComputedStyle(el,'::marker').color,bg(el));
  }
  return {pairs:[...pairs.values()],size:[document.documentElement.scrollWidth,document.documentElement.scrollHeight],
    overflow:[...document.querySelectorAll('.transcript,.composer-content,.agent-contact,.thread-title,.portal-main,.pending-decisions,.needs-page,.lib,.board')]
      .filter(e=>e.clientWidth && e.scrollWidth>e.clientWidth+2).map(e=>e.className)};
}
