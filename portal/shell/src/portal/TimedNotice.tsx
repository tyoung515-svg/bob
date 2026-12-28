import { useEffect, useRef, useState, type ReactNode } from 'react';

/** A new notice gets a fresh interval. Leave keyboard and mouse users time to act. */
export function TimedNotice({children, dismiss}:{children:ReactNode; dismiss:()=>void}) {
  const [hover, setHover] = useState(false);
  const [focus, setFocus] = useState(false);
  const latest = useRef(dismiss);
  latest.current = dismiss;
  useEffect(()=>{
    if (hover || focus) return;
    const timer = window.setTimeout(()=>latest.current(),12000);
    return ()=>window.clearTimeout(timer);
  },[hover,focus]);
  return <div className="work-note timed-notice" role="status"
    onMouseEnter={()=>setHover(true)} onMouseLeave={()=>setHover(false)}
    onFocus={()=>setFocus(true)} onBlur={e=>setFocus(e.currentTarget.contains(e.relatedTarget))}>
    {children}
  </div>;
}
