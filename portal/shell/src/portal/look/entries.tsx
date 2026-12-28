import { createContext, useContext } from 'react';
import { catalog, object, shown, type Look, type Patch } from './resolve';
import { LookIcon } from './LookIcon';
import { looks, useLook } from './store';

export const line = (value: unknown, fallback = '') => (typeof value === 'string' && value.trim() ? value : fallback);
export function entries(look: Look, all = false) {
  const result = new Map<string, { id: string; name: string; icon: string; item: Patch }>();
  for (const group of ['pages', 'actions'] as const) {
    const page = group === 'pages';
    const rows = look[group] as Patch[];
    for (const item of all ? rows : shown(rows)) {
      const id = (page ? 'page:' : 'action:') + item.id;
      if (!result.has(id))
        result.set(id, {
          id,
          item,
          icon: catalog.icons.includes(item.icon) ? item.icon : page ? 'book' : 'bolt',
          name: line(page ? item.title : item.label, page ? 'Untitled page' : 'Untitled button'),
        });
    }
  }
  return result;
}

export const Navigation = createContext<(id: string) => void>(() => {});
export function EntryButton({ id }: { id: string }) {
  const { look } = useLook();
  const go = useContext(Navigation);
  const entry = entries(look).get(id);
  return entry ? (
    <button type="button" className="entry-button" onClick={() => go(id)}>
      <LookIcon name={entry.icon} />
      {entry.name}
    </button>
  ) : null;
}

export function madeBy(item: Patch, faces: { id: string; name: string }[]) {
  const by = line(item.by);
  if (!by) return null;
  return (
    <small className="subtle">
      Made by{' '}
      {faces.find((f) => f.id === by)?.name || (/^[a-z]+$/i.test(by) ? by[0].toUpperCase() + by.slice(1) : 'an agent')}
    </small>
  );
}

export function tiles(page: Patch) {
  return Array.isArray(page.tiles) ? page.tiles.filter((t): t is Patch => object(t) && !!line(t.id)) : [];
}
export function tileTarget(tile: Patch) {
  const id = line(tile.options?.action, tile.id);
  return /^(page|action):/.test(id) ? id : 'action:' + id;
}

// A local receipt, never part of a look, its history or anything sent to the server.
// Digest the pair so ordinary chat text isn't copied into browser settings.
async function receipt(owner: string, agent: string, text: string) {
  if (!owner || !agent || !text || !globalThis.crypto?.subtle) return '';
  const bytes = new TextEncoder().encode(JSON.stringify([owner, looks.device, agent, text]));
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  return 'bob.button.' + Array.from(digest, (x) => x.toString(16).padStart(2, '0')).join('');
}
export async function rememberPair(owner: string, agent: string, text: string) {
  try {
    const key = await receipt(owner, agent, text);
    if (key) localStorage.setItem(key, '1');
  } catch {
    /* Without local storage a press can still fill the box. */
  }
}
export async function familiar(owner: string, agent: string, text: string) {
  try {
    const key = await receipt(owner, agent, text);
    return !!key && localStorage.getItem(key) === '1';
  } catch {
    return false;
  }
}
