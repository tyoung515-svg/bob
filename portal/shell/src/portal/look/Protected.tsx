import { createContext, useContext, useLayoutEffect, useRef, useState, useSyncExternalStore, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { looks, useLook } from './store';
import { protectedStyles, protectedSize } from './tokens';

const Inside = createContext(false);
const custom = () => {
  const {css,cssError} = looks.get();
  return !!css.trim() && !cssError;
};
export const useCustomStyles = () => useSyncExternalStore(looks.subscribe,custom);
const reviewListeners = new Set<()=>void>();
function subscribeReview(listener:()=>void) {
  reviewListeners.add(listener);
  return () => { reviewListeners.delete(listener); };
}
function reviewCount(delta:number) {
  looks.reviews += delta;
  reviewListeners.forEach(listener=>listener());
}
export const useReviewOpen = () => useSyncExternalStore(subscribeReview,()=>looks.reviews>0);

// Keep the real React subtree (including refs, validation and decision locks) in
// one place. Only a launch button ever belongs to the customizable page.
export function Protected({label,children,when=true,cancel,context,anchor}: {
  label:string; children:ReactNode; when?:boolean; cancel?:()=>void; context?:ReactNode; anchor?:string;
}) {
  const active = useCustomStyles();
  const inside = useContext(Inside);
  if (!active || !when || (inside && !cancel)) return <>{children}</>;
  if (cancel) return <Surface label={label} close={cancel}>{children}</Surface>;
  return <Launcher label={label} anchor={anchor}>{context}{children}</Launcher>;
}

function Launcher({label,children,anchor}:{label:string; children:ReactNode; anchor?:string}) {
  const [open,show] = useState(false);
  return <>
    <button id={anchor} type="button" aria-haspopup="dialog" onClick={()=>show(true)}>{label}</button>
    {open && <Surface label={label} close={()=>show(false)}>{children}</Surface>}
  </>;
}

// Notices use a non-modal top-layer popover so ignoring an agent edit keeps
// it. Decisions use showModal, which also makes the rest of the window inert.
export function Surface({label,close,children,corner}: {
  label:string; close?:()=>void; children:ReactNode; corner?:boolean;
}) {
  const {scale,zoom} = useLook();
  const size = protectedSize(scale*zoom);
  const [root] = useState(()=>{
    const host = document.createElement('div');
    host.dataset.panelShortcuts = 'off';
    return host.attachShadow({mode:'closed'});
  });
  const box = useRef<HTMLDialogElement>(null);
  const line = useRef<HTMLElement>(null);
  useLayoutEffect(()=>{
    const modal = box.current, notice = line.current;
    document.body.append(root.host);
    if (modal) {
      modal.showModal();
      reviewCount(1);
      modal.querySelector<HTMLElement>('button')?.focus();
    } else if (notice?.showPopover) {
      notice.setAttribute('popover','manual');
      notice.showPopover();
    }
    return ()=>{
      if (modal) { modal.close(); reviewCount(-1); }
      notice?.hidePopover?.();
      root.host.remove();
    };
  },[root,!!close]);
  return createPortal(<Inside.Provider value={true}>
    <style>{protectedStyles}</style>
    {close ? <dialog ref={box} style={size} aria-label={label}
      onClick={e=>e.stopPropagation()}
      onCancel={e=>{e.preventDefault(); close();}}
      onKeyDown={e=>{
        e.stopPropagation();
        if (e.key !== 'Tab' || e.defaultPrevented) return;
        const controls = [...e.currentTarget.querySelectorAll<HTMLElement>('a[href],button,input,textarea,select,summary,[tabindex]')]
          .filter(node=>node.tabIndex>=0 && !node.matches(':disabled') && node.getClientRects().length && (!node.closest('details:not([open])') || node.matches('summary')));
        const i = controls.indexOf(root.activeElement as HTMLElement);
        if (i<0 || (e.shiftKey ? i===0 : i===controls.length-1)) {
          e.preventDefault();
          (e.shiftKey ? controls[controls.length-1] : controls[0])?.focus();
        }
      }}>
      <header><strong>Bob · Protected review</strong><button type="button" onClick={close}>Close</button></header>
      {children}
    </dialog> : <aside ref={line} style={size} className={corner?'corner':undefined} aria-label={label} role="status" onClick={e=>e.stopPropagation()}>{children}</aside>}
  </Inside.Provider>,root);
}
