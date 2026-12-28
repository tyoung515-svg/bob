import { useEffect, useState } from 'react';

export type PanelCollapse = { left: boolean; right: boolean };
export const panelStorageKey = (viewer: string) => `bob:panels:v1:${viewer}`;
export const agentConversationsKey = (viewer: string) => `bob:agent-conversations:v1:${viewer}`;
function readAgentConversations(viewer: string): Record<string, boolean> {
  try {
    const value = JSON.parse(window.localStorage.getItem(agentConversationsKey(viewer)) ?? 'null');
    if (value && typeof value === 'object' && !Array.isArray(value))
      return Object.fromEntries(Object.entries(value).filter(([, open]) => open === true).map(([agent]) => [agent, true]));
  } catch { /* Storage is optional, as it is for panel collapse. */ }
  return {};
}

/** Per account and agent on this PC; searching never writes this preference. */
export function useAgentConversations(viewer: string) {
  const [state, setState] = useState(() => ({ viewer, value: readAgentConversations(viewer) }));
  useEffect(() => { setState({ viewer, value: readAgentConversations(viewer) }); }, [viewer]);
  useEffect(() => {
    if (state.viewer === viewer) try { window.localStorage.setItem(agentConversationsKey(viewer), JSON.stringify(state.value)); } catch { /* optional storage */ }
  }, [viewer, state]);
  return {
    opened: state.viewer === viewer ? state.value : readAgentConversations(viewer),
    toggle: (agent: string) => setState(prior => {
      const value = prior.viewer === viewer ? prior.value : readAgentConversations(viewer);
      return { viewer, value: { ...value, [agent]: value[agent] !== true } };
    }),
  };
}

export function readPanelCollapse(viewer: string): PanelCollapse {
  try {
    const value = JSON.parse(window.localStorage.getItem(panelStorageKey(viewer)) ?? 'null');
    if (value && typeof value.left === 'boolean' && typeof value.right === 'boolean') return value;
  } catch { /* Storage may be disabled; controls still work in memory. */ }
  // The overlay state is handled separately using the scaled window width.
  return { left: false, right: false };
}
export function panelShortcut(event: KeyboardEvent): keyof PanelCollapse | null {
  const target = event.target;
  if (event.defaultPrevented || event.repeat || !event.ctrlKey || event.metaKey || event.shiftKey || event.key.toLowerCase() !== 'b' ||
    target instanceof window.Element && target.closest('.monaco-editor, .xterm, [contenteditable="true"], [data-panel-shortcuts="off"]')) return null;
  return event.altKey ? 'right' : 'left';
}
export function usePanelCollapse(viewer: string, overlay = false, list = 'auto', inspector = 'auto', idle=false, blank=false, showSteps=false, defaultShortcuts=true) {
  // Opening an overlay must leave the person's wide-window choices alone.
  const [open,setOpen] = useState<keyof PanelCollapse | null>(null);
  useEffect(() => setOpen(overlay && blank ? 'left' : overlay && showSteps ? 'right' : null),[viewer,overlay,blank,showSteps]);
  const [state, setState] = useState(() => ({ viewer, value: readPanelCollapse(viewer) }));
  useEffect(() => { setState({ viewer, value: readPanelCollapse(viewer) }); }, [viewer]);
  useEffect(() => {
    if (state.viewer === viewer) try { window.localStorage.setItem(panelStorageKey(viewer), JSON.stringify(state.value)); } catch { /* optional storage */ }
  }, [viewer, state]);
  // A temporary toggle must not rewrite a shared preference or overwrite
  // the legacy auto state. Discard it when the saved setting changes.
  const [changes,change] = useState<Partial<PanelCollapse>>({});
  useEffect(() => change({}),[viewer,list,inspector,overlay]);
  const saved = state.viewer === viewer ? state.value : readPanelCollapse(viewer);
  const autoClosed = idle && typeof document !== 'undefined' && !!document.documentElement.clientWidth;
  const collapsed = {
    left:list === 'auto' ? saved.left : changes.left ?? list === 'closed',
    right:inspector === 'auto' ? changes.right ?? (autoClosed || saved.right) : changes.right ?? inspector === 'closed',
  };
  const toggle = (side: keyof PanelCollapse) => {
    if (overlay) return setOpen(current => current === side ? null : side);
    if ((side === 'right' && (autoClosed || changes.right !== undefined)) || (side === 'left' ? list : inspector) !== 'auto') {
      change(previous => ({...previous,[side]:!collapsed[side]}));
      return;
    }
    setState(prior => {
      const value = prior.viewer === viewer ? prior.value : readPanelCollapse(viewer);
      return { viewer, value: { ...value, [side]: !value[side] } };
    });
  };
  useEffect(() => {
    if (!defaultShortcuts) return;
    const key = (event: KeyboardEvent) => { const side = panelShortcut(event); if (side) { event.preventDefault(); toggle(side); } };
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
  }, [defaultShortcuts,viewer,overlay,list,inspector,collapsed.left,collapsed.right]);
  if (overlay) return {collapsed:{left:open !== 'left',right:open !== 'right'},toggle};
  return { collapsed, toggle };
}
