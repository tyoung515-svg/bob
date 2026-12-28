import { useEffect, useState } from 'react';
import { Surface, useCustomStyles, useReviewOpen } from './Protected';
import { looks, useLook } from './store';

// Usually one button and one hit test. Skip covered navigation while a page
// or the command palette is modal, and stop the timer in background windows.
function useHiddenNavigation(enabled:boolean) {
  const [hidden,setHidden] = useState(false);
  useEffect(()=>{
    if (!enabled) { setHidden(false); return; }
    function check() {
      if (document.hidden || !innerWidth || !innerHeight) return;
      const rail = document.querySelector('.portal-rail') ?? document.querySelector('.portal.first-run, .portal.recovery-settings');
      const buttons = rail?.querySelectorAll('button');
      if (!buttons?.length) return;
      for (const button of buttons) {
        if (!button.checkVisibility({opacityProperty:true,visibilityProperty:true})) continue;
        const {left,top,width,height} = button.getBoundingClientRect();
        if (width && height && button.contains(document.elementFromPoint(left+width/2,top+height/2))) {
          setHidden(false);
          return;
        }
      }
      setHidden(!document.querySelector('.portal dialog[open]'));
    }
    let timer:number;
    function schedule() {
      window.clearInterval(timer);
      if (!document.hidden) timer = window.setInterval(check,1000);
    }
    schedule();
    document.addEventListener('visibilitychange',schedule);
    return ()=>{
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange',schedule);
    };
  },[enabled]);
  return enabled && hidden;
}

export function LookNotice() {
  const { safe, hint, message, mine, trying, css, cssError, patch, owner, revision } = useLook();
  const reviewing = useReviewOpen();
  const custom = useCustomStyles();
  const [closed,dismiss] = useState<{owner:string;revision:number;css:string}>();
  const dismissed = closed?.owner===owner && closed.revision===revision && closed.css===css;
  const hidden = useHiddenNavigation(custom && !reviewing && !trying && !dismissed);
  const local = patch.devices?.[looks.device]?.look?.css;
  if (safe) return <aside className="look-notice" role="alert">
    <strong>Using the recommended look</strong>
    <button onClick={looks.resume}>Use my look</button>
    <button onClick={() => void looks.action('undo')}>Undo last change</button>
    {(patch.css || local) && <button onClick={()=>void looks.change({
      ...(patch.css ? {css:null} : {}),
      ...(local ? {devices:{[looks.device]:{look:{css:null}}}} : {}),
    },'Removed styles',looks.resume)}>Remove my styles</button>}
    {message && <p>{message}</p>}
  </aside>;
  if (reviewing) return null;
  const error = cssError && <p role="alert">Your styles were not applied. {cssError}</p>;
  if (trying) return <Surface label="Style preview">
    <div><strong>Trying your styles</strong><p>Bob will go back after 15 seconds unless you keep them.</p>{error}</div>
    <button onClick={looks.keepStyles} disabled={!!cssError}>Keep</button>
    <button onClick={looks.undoStyles}>Undo</button>
  </Surface>;
  const author = hint && (mine.agents?.[hint.id]?.name?.trim() || hint.author);
  const change = hint && <>
    <div><strong>{author} changed your look{hint.summary==='while Bob was closed' ? ' while Bob was closed' : ': '+hint.summary}</strong>{hint.note && <p>{author} says: {hint.note}</p>}</div>
    {error}
    <button onClick={looks.keep}>Keep</button>
    <button onClick={() => void looks.action('undo',hint.revision)}>Undo</button>
    {message && <p>{message}</p>}
  </>;
  if (hint && !css) return <aside className="look-notice" role="status">{change}</aside>;
  if (!hint && !hidden && (!error || dismissed)) return null;
  return <Surface label={hint?'Look change':'Your styles'}>
    {hidden && <>
      <div>Your styles hide parts of Bob. Ctrl+Alt+0 always opens the recommended look.</div>
      <button onClick={looks.recover}>Use the recommended look</button>
    </>}
    {change || error}
    {(hidden || !hint) && <button onClick={()=>dismiss({owner,revision,css})}>Close</button>}
  </Surface>;
}
