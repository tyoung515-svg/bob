// Desktop port of look-shared/ref.py. Keep the wire document open to newer keys.
import { white, black } from './tokens';
import catalog from '../../../../look-shared/catalog.json';
import recommended from '../../../../look-shared/recommended.json';

export { catalog, recommended };
export type Patch = Record<string, any>;
export type Look = typeof recommended & { accent?: string };
export type Mode = 'light' | 'dark';
export type Palette = Record<string, string>;
export const object = (value: unknown): value is Patch => !!value && typeof value === 'object' && !Array.isArray(value);
const own = (doc: Patch, key: string) => Object.prototype.hasOwnProperty.call(doc, key) ? doc[key] : undefined;

export function merge(base: Patch, patch: Patch): Patch {
  if (!object(patch)) return patch;
  const out = object(base) ? { ...base } : {};
  for (const [k, v] of Object.entries(patch)) {
    if (v === null) delete out[k];
    else Object.defineProperty(out, k, { value: merge(own(out, k), v), enumerable:true, configurable:true, writable:true });
  }
  return out;
}

export function tidy(doc: Patch): Patch {
  if (!object(doc)) return doc;
  return Object.fromEntries(Object.entries(doc).map(([k,v]) => [k, tidy(v)])
    .filter(([,v]) => v !== null && (!object(v) || Object.keys(v).length)));
}

const rules: Record<string, (string|number)[]> = catalog.rules;
const patterns = Object.keys(rules).filter(key => key.includes('*'));
function ruleFor(path: string) {
  if (own(rules, path)) return rules[path];
  const parts = path.split('.');
  const wildcard = patterns.find(key => {
    const p = key.split('.');
    return p.length === parts.length && p.every((part,i) => part === '*' || part === parts[i]);
  });
  return wildcard && rules[wildcard];
}

function valid(rule: (string|number)[], v: unknown) {
  switch (rule[0]) {
    case 'enum': return typeof v === 'string' && rule.slice(1).includes(v);
    case 'bool': return typeof v === 'boolean';
    case 'int': return Number.isInteger(v);
    case 'color': return typeof v === 'string' && /^#[\da-f]{6}$/i.test(v);
    case 'text': return typeof v === 'string' && [...v].length <= Number(rule[1]);
    case 'time': return typeof v === 'string' && /^([01]\d|2[0-3]):[0-5]\d$/.test(v);
    case 'key': return typeof v === 'string' && (v === '' || (
      /^((Ctrl|Alt|Shift|Meta)\+)*([A-Za-z0-9]|F[1-9]|F1[0-2]|Space|Enter|Escape|Tab|Up|Down|Left|Right|[,./;'\[\]\\`=-])$/.test(v)
      && v !== 'Ctrl+Alt+0' && (/(Ctrl|Alt|Meta)\+/.test(v) || /F\d+$/.test(v))));
    case 'ids': return Array.isArray(v) && v.every(x => typeof x === 'string' && x && [...x].length <= 80);
    case 'tiles': case 'actions': case 'pages':
      return Array.isArray(v) && v.every(x => object(x) && typeof x.id === 'string' && x.id);
  }
}

/** Whether a rule lives below this path. "*" in a rule matches any name. */
function isGroup(path: string) {
  const parts = path.split('.');
  return Object.keys(rules).some(k => {
    const rule = k.split('.');
    return rule.length > parts.length && parts.every((p, i) => rule[i] === '*' || rule[i] === p);
  });
}

export function clean(patch: Patch) {
  const problems: string[] = [];
  function visit(value: any, path: string): any {
    const rule = ruleFor(path);
    if (rule) {
      if (!valid(rule, value)) { problems.push(path); return null; }
      if (rule[0] === 'int') return Math.max(+rule[1], Math.min(+rule[2], value));
      return rule[0] === 'color' ? value.toLowerCase() : value;
    }
    if (!object(value)) {
      if (isGroup(path)) { problems.push(path); return null; }
      return value;
    }
    return Object.fromEntries(Object.entries(value).filter(([k]) => path || k !== 'devices')
      .map(([k,v]) => [k, visit(v, path ? path + '.' + k : k)]).filter(([,v]) => v != null));
  }
  return { patch: visit(patch, '') as Patch, problems };
}

export function resolve(patch: Patch, device = '') {
  const personal = clean(patch);
  const override = patch.devices?.[device]?.look;
  const local = clean(object(override) ? override : {});
  const mine = merge(personal.patch, local.patch);
  const problems = personal.problems.concat(local.problems.map(p => 'devices.' + device + '.look.' + p)).sort();
  return { look: merge(recommended, mine) as Look, mine, problems };
}

/** Only what has a rule. The rest is kept when saving and never drawn. */
function known(doc: any, path = ''): any {
  if (path && ruleFor(path)) return doc;
  if (!object(doc)) return {};
  return Object.fromEntries(Object.entries(doc).map(([k,v]) => [k, known(v, path ? path+'.'+k : k)])
    .filter(([,v]) => !object(v) || Object.keys(v).length));
}
export type Width = 'wide'|'narrow';
export function forWidth(patch: Patch, width: Width, device = ''): Patch {
  const local = patch.devices?.[device]?.look;
  let out: Patch = {};
  for (const layer of [recommended, known(clean(patch).patch), known(clean(object(local) ? local : {}).patch)] as Patch[]) {
    for (const group of ['type','shape','words']) out = {...out, [group]: merge(merge(out[group] ?? {}, layer[group] ?? {}), layer[width]?.[group] ?? {})};
  }
  return out;
}
export function word(patch: Patch, width: Width, id: string, device = ''): string {
  for (const words of [forWidth(patch,width,device).words, width === 'narrow' ? catalog.narrow_words : {}, catalog.words] as Patch[]) {
    const mine = own(words,id);
    if (typeof mine === 'string' && mine.trim()) return mine;
  }
  return id.startsWith('dock.') ? word(patch,width,'composer.placeholder',device) : '';
}
const ratio = (n: number, d: number) => Math.floor((n*200+d)/(2*d))/100;
export function text(patch: Patch, width: Width, device = '', system = 100) {
  const t = forWidth(patch,width,device).type, total = Math.floor((t.size*system+50)/100);
  const steps = Object.fromEntries(Object.entries(catalog.text_lines[width]).map(([name,[n,d]]) => {
    const px = t.steps[name];
    return [name, {size:ratio(px*t.size,100), line:Math.max(ratio(px*n*t.line*t.size,d*15000), ratio(px*t.size*12,1000)),
      label:ratio(px*Math.min(total,130),100), map:ratio(px*Math.min(total,150),100)}];
  }));
  return {steps, large:total >= 130};
}

const custom = (id: string) => /^(action|page):/.test(id);
export function order(ids: string[], setting: {order?: string[], hidden?: string[]}) {
  return [...new Set([...(setting.order ?? []).filter(id => ids.includes(id) || custom(id)), ...ids])].filter(id => !setting.hidden?.includes(id));
}
export const shown = <T extends Patch>(items: T[]) => items.filter(item => item.hidden !== true);
export const made = (look: Look) => new Set([...shown(look.pages as Patch[]).map(p => 'page:'+p.id), ...shown(look.actions as Patch[]).map(a => 'action:'+a.id)]);
export function tabs(look: Look, patch: Patch, width: Width, offers?: string[]) {
  const places = catalog.tabs.filter(t => t.scope.includes(width)), ids = places.map(t => t.id), mine = made(look);
  const here = places.filter(t => !offers || (t.data ?? []).every(x => offers.includes(x))).map(t => t.id);
  const show = (line: string[]) => line.filter(i => here.includes(i) || mine.has(i));
  const s = merge(look.tabs, (look[width] as Patch).tabs ?? {}), placed = patch[width]?.tabs ?? {};
  const shared = width === 'wide' ? {} : patch.tabs ?? {}, first: string[] = shared.order ?? [];
  const at = (i: string) => first.includes(i) ? first.indexOf(i) : first.length;
  if (first.length && !placed.order) s.order = [...s.order].sort((a,b) => at(a)-at(b));
  let line: string[], bar: string[], more: string[];
  if (width === 'wide') {
    line = order(ids,{order:s.order}); bar = show(order(ids,s)); more = here.filter(i => !bar.includes(i));
    if (more.length || !bar.length) bar = [...bar,'more'];
  } else {
    line = order(ids,{order:s.order}).filter(i => s.order.includes(i));
    const hidden: string[] = (look.narrow.tabs as Patch).hidden ?? (placed.order ? [] : look.tabs.hidden);
    bar = show(line).filter(i => !hidden.includes(i)).slice(0,5);
    const rest = show(order(ids,{order:[...look.narrow.more.order,...line,...look.tabs.order]}));
    more = rest.filter(i => !bar.includes(i));
    if (!bar.length || (more.length && look.narrow.more.place === 'tab')) { bar = [...bar.slice(0,4),'more']; more = rest.filter(i => !bar.includes(i)); }
  }
  let start: string = s.start; const screens = bar.filter(i => !i.startsWith('action:'));
  if (!placed.start && screens.includes(shared.start)) start = shared.start;
  if (![...bar, ...(width === 'wide' || placed.start ? more : [])].includes(start)) {
    const after = line.includes(start) ? [...line.slice(line.indexOf(start)),...line] : width === 'narrow' ? ['agents'] : [];
    start = [...after,...screens].find(i => screens.includes(i)) ?? 'needs';
  }
  return {bar, more, start};
}
export function box(look: Look, patch: Patch, width: Width) {
  const c = look.composer, n = look.narrow.composer, mine = made(look);
  const kept: string[] = patch.narrow?.composer?.hidden ? [] : c.order;
  const s = width === 'wide' ? c : {order:n.order.length ? n.order : c.order, hidden:[...c.hidden,...n.hidden.filter(i => !kept.includes(i))]};
  const every = order(catalog.composer,{order:s.order}).filter(i => catalog.composer.includes(i) || mine.has(i));
  return {shown:every.filter(i => !(s.hidden as string[]).includes(i)), behind:every.filter(i => (s.hidden as string[]).includes(i))};
}
export function dock(look: Look, tab: string, agents?: string[]) {
  const d = look.narrow.dock, id = d.show && (own(d.agents,tab) ?? '').trim();
  return id ? !agents || agents.includes(id) ? id : 'assistant' : null;
}
const only = (ids: string[], list: string[]) => { const out = [...new Set(list)].filter(i => ids.includes(i)); return out.length ? out : ids; };
export const stages = (look: Look) => only(catalog.board, order(catalog.board,look.board.columns));
export const tools = (look: Look) => only(catalog.markup, look.markup.tools);
export function messages(look: Look, patch: Patch) {
  const style = look.shape.bubbles, chose = patch.shape?.bubbles;
  return {you:style === 'bubble' ? 'bubble' : 'plain', agent:patch.thread?.replies ?? (chose ? chose === 'bubble' ? 'bubble' : 'plain' : look.thread.replies), lines:style === 'lines'};
}

const rgb = (c: string) => [1,3,5].map(i => parseInt(c.slice(i,i+2),16));
export function mix(a: string,b: string,p: number) {
  const other = rgb(b);
  return '#' + rgb(a).map((x,i) => Math.floor((x*(100-p)+other[i]*p+50)/100).toString(16).padStart(2,'0')).join('');
}
function luminance(c: string) {
  const [r,g,b] = rgb(c).map(n => n/255 <= .04045 ? n/255/12.92 : ((n/255+.055)/1.055)**2.4);
  return .2126*r + .7152*g + .0722*b;
}
export function contrast(a: string,b: string) {
  const x = luminance(a), y = luminance(b);
  return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);
}

export const ink_for = (fill: string) => contrast(white,fill) >= contrast(black,fill) ? white : black;
export function until(color: string, to: string, on: string[], least: number, start = 0) {
  for (const all of [on, on.slice(0,1)]) for (let p=start; p<105; p+=5) {
    const c = mix(color,to,Math.min(p,100));
    if (all.every(g => contrast(c,g) >= least)) return c;
  }
  return ink_for(on[0]);
}
const fills = {action:'actionInk', attentionFill:'attentionInk', danger:'dangerInk', mark:'markInk', highlight:'highlightInk', live:'liveInk', fail:'failInk'};
export function colors(look: Look, patch: Patch, mode: Mode): Palette {
  const c: Palette = {...look.colors[mode]};
  const mine = patch.colors?.[mode] ?? {};
  const moved = new Set(Object.keys(mine));
  if (look.accent) {
    if (!mine.action) c.action = look.accent;
    moved.add('action');
    if (!mine.link) for (let p=0; p<=100; p+=5) {
      c.link = mix(look.accent,c.ink,p);
      if (Math.min(contrast(c.link,c.canvas),contrast(c.link,c.raised)) >= 4.5) break;
    }
  }
  // How dark the page is, not which mode it is for.
  const dark = ink_for(c.canvas) === white, grounds = [c.canvas,c.panel,c.raised];
  for (const name of ['attention','good','warning','danger',...(look.accent ? [] : ['link'])]) if (!mine[name]) {
    const ours = c[name];
    c[name] = until(ours,c.ink,grounds,4.5);
    if (c[name] !== ours) moved.add(name);
  }
  if (!mine.attentionTint && Math.min(contrast(c.ink,c.attentionTint),contrast(c.attention,c.attentionTint)) < 4.5) c.attentionTint = mix(c.canvas,c.attention,10);
  for (const [fill,ink] of Object.entries(fills)) if (!mine[ink] && moved.has(fill)) c[ink] = ink_for(c[fill]);
  if (!mine.markEdge) c.markEdge = c.markInk;
  const tints = (dark ? [35,30,25,20,15,10,5,0] : [12,7,2,0]).map(p => mix(c.canvas,c.action,p));
  const palette: Palette = {
    userBubble:dark ? mix(c.raised,c.action,42) : c.action, agentBubble:c.raised, code:c.field, focus:c.link, working:c.link, handoff:c.attention,
    outline:until(mix(c.line,c.muted,dark ? 60 : 70),c.ink,grounds,3), faint:until(mix(c.muted,c.canvas,dark ? 18 : 10),c.ink,grounds,4.5),
    suggest:until(mix(c.muted,c.ink,45),c.ink,[c.panel],4.5), own:until(c.action,c.ink,[c.canvas],5),
    scrim:dark ? mix(c.canvas,black,75) : c.ink, raisedLow:mix(c.canvas,c.panel,50), raisedHigh:mix(c.raised,c.ink,8),
    bright:mix(c.raised,c.ink,6), actionTint:tints.find(t => Math.min(contrast(c.muted,t),contrast(c.attention,t)) >= 4.5) ?? tints[0],
    selected:mix(c.raised,c.action,25), linkTint:mix(c.canvas,c.link,25), dangerTint:mix(c.canvas,c.danger,22), ...c,
  };
  palette.userBubbleInk ??= palette.userBubble === c.action ? c.actionInk : ink_for(palette.userBubble);
  return Object.fromEntries(Object.entries(palette).sort(([a],[b]) => a < b ? -1 : 1));
}
export function agentColor(look: Look, id: string): string {
  id ||= 'assistant';
  const color = (look.agents as Patch)[id]?.color;
  if (color) return color;
  let n = 7;
  for (const ch of id) n = (n*31+ch.codePointAt(0)!)%360;
  return catalog.agent_colors[n%catalog.agent_colors.length];
}
export function agentShades(color: string, c: Palette) {
  const dark = ink_for(c.canvas) === white, to = dark ? white : black;
  const disc = dark ? mix(color,c.canvas,55) : mix(color,white,66);
  return {disc, letters:until(color,to,[disc],4.5,dark ? 62 : 58), bar:until(color,to,[c.canvas],4.5)};
}
function initials(name: string) {
  const words = name.split(/[^\p{L}\p{N}]+/u).filter(Boolean).map(w => [...w]);
  return !words.length ? '?' : (words.length === 1 ? words[0].slice(0,2).join('') : words[0][0]+words[1][0]).toUpperCase();
}
export function agentMark(look: Look, id: string, name: string) {
  const a = (look.agents as Patch)[id || 'assistant'] ?? {};
  if (catalog.icons.includes(a.icon)) return {icon:a.icon};
  const letters = a.letters?.trim() || initials(a.name || name);
  return {letters:look.shape.disc === 'one' ? [...letters][0] : letters};
}
// Rotate the accent in sixths of a turn. A channel cycle is 120 degrees,
// and reflecting all channels about their midpoint adds 180 degrees.
export function initialStyle(action: string, hue: number) {
  let channels = rgb(action);
  if (Math.max(...channels)-Math.min(...channels) < 48) {
    channels = rgb(mix(action,recommended.colors.light.action,65));
  }
  const sum = Math.max(...channels)+Math.min(...channels);
  const fill = '#' + channels.map((_,i) => {
    const channel = channels[(i+hue)%3];
    return (hue%2 ? sum-channel : channel).toString(16).padStart(2,'0');
  }).join('');
  return {backgroundColor:fill,color:ink_for(fill)};
}

const words = ['ink/canvas','ink/raised','muted/canvas','link/canvas','actionInk/action','attentionInk/attentionFill','dangerInk/danger',
  'ink/panel','faint/canvas','suggest/panel','attention/canvas','good/canvas','warning/canvas','danger/canvas','ink/attentionTint','muted/actionTint',
  'userBubbleInk/userBubble','markInk/mark','highlightInk/highlight','liveInk/live','failInk/fail'];
export function warnings(c: Palette) {
  const low = (pairs: string[], least: number) => pairs.filter(pair => { const [a,b] = pair.split('/'); return contrast(c[a],c[b]) < least; });
  return [...low(words,4.5),...low(['outline/canvas','own/canvas'],3)];
}

function leaves(doc: Patch, path: string[] = []): string[][] {
  return object(doc) && Object.keys(doc).length ? Object.keys(doc).flatMap(k => leaves(doc[k], [...path,k])) : [path];
}
const get = (doc: Patch,path: string[]) => path.reduce((d,k) => object(d) ? own(d,k) ?? null : null,doc);
export function equal(a: unknown,b: unknown): boolean {
  if (Array.isArray(a)) return Array.isArray(b) && a.length === b.length && a.every((v,i) => equal(v,b[i]));
  if (!object(a)) return a === b;
  return object(b) && Object.keys(a).length === Object.keys(b).length && Object.keys(a).every(k => equal(a[k],own(b,k)));
}
export function save(current: Patch, base: Patch, patch: Patch) {
  for (const path of leaves(patch)) {
    const now = get(current,path);
    if (path.length && !equal(now,get(base,path)) && !equal(now,get(patch,path))) return {conflict:path.join('.')};
  }
  return {patch:tidy(merge(current,patch))};
}
export function undo(current: Patch, before: Patch, after: Patch) {
  let out = current;
  for (const path of leaves(before).concat(leaves(after))) {
    const a = get(after,path), b = get(before,path);
    if (!path.length || equal(a,b) || object(a) || object(b) || !equal(get(current,path),a)) continue;
    out = merge(out,path.reduceRight<Patch>((value,k) => ({[k]:value}),b));
  }
  return tidy(out);
}
