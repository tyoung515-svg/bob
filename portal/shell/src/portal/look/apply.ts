import { colors, forWidth, ink_for, messages, recommended, resolve, text, until, type Mode, type Patch } from './resolve';

import { codeSize, white } from './tokens';
const fonts: Record<string,string> = {system:'system-ui, sans-serif', serif:'serif', mono:'ui-monospace, "DejaVu Sans Mono", monospace'};
function family(value: string, title = false) {
  const fallback = (title ? '"Barlow Semi Condensed", ' : '') + 'Barlow, system-ui, sans-serif';
  if (Object.prototype.hasOwnProperty.call(fonts,value)) return fonts[value];
  if (!value || value === 'bob' || value === 'recommended') return fallback;
  return JSON.stringify(value) + ', ' + fallback;
}
/** What this app can fill from its own files. Add `projects.board` together with a stages page. */
export const offers = ['today','projects.list','library.list'];
export const media = (query: string) => typeof window !== 'undefined' && window.matchMedia?.(query)?.matches;
export const queries = ['(prefers-color-scheme: dark)','(prefers-reduced-motion: reduce)'];

export function drawing(patch: Patch, device: string) {
  const resolved = resolve(patch,device);
  const { look, mine } = resolved;
  const mode: Mode = look.theme === 'system' ? media(queries[0]) ? 'dark' : 'light' : look.theme as Mode;
  const palette = colors(look,mine,mode);
  const motion = look.motion === 'system' ? media(queries[1]) ? 'reduced' : 'full' : look.motion;
  const zoom = look.wide.scale/100;
  const width = typeof window === 'undefined' ? Infinity : window.innerWidth / zoom;
  const mono = family(look.type.mono);
  const weight = look.type.weight === 'bold' ? 700 : look.type.weight === 'medium' ? 500 : 400;
  // Between 600 and 839 the tabs, words, corners and text sizes are the phone's.
  const size = width < 840 ? 'narrow' : 'wide', own = forWidth(patch,size,device), {steps} = text(patch,size,device);
  return { ...resolved, mode, palette, motion, mono, scale:own.type.size/100, line:own.type.line, radius:own.shape.radius, steps, weight, zoom, width,
    narrow:width < 600, narrowTabs:width < 840, overlay:width <= 900 };
}

export const codeInk = (palette: ReturnType<typeof colors>, color = palette.ink) =>
  until(color,ink_for(palette.code),[palette.code],4.5);
const allowedColors = Object.keys(colors(recommended,{},'dark'));
export function applyTokens(view: ReturnType<typeof drawing>, previewing = false) {
  if (typeof document === 'undefined') return;
  const {look, mine, mode, palette, motion, mono, scale, weight, zoom, width} = view;
  const root = document.documentElement;
  const vars: Record<string,string|number> = {
    'selected-link':mine.colors?.[mode]?.link ?? until(palette.link,palette.ink,[palette.actionTint],4.5),
    'selected-working':mine.colors?.[mode]?.working ?? until(palette.working,palette.ink,[palette.actionTint],4.5),
    'label-size':view.steps.tiny.label+'px', 'disc-size':view.steps.small.label+'px',
    'scrim-amount':look.shape.scrimOpacity[ink_for(palette.canvas)===white?'dark':'light']+'%',
    scheme:mode, 'body-font':family(look.type.family), 'title-font':family(look.type.title,true), mono,
    'type-scale':scale, leading:view.line/100, weight, zoom,
    radius:view.radius+'px', density:look.shape.density === 'compact' ? .85 : look.shape.density === 'roomy' ? 1.2 : 1,
    stroke:look.shape.border === 'none' ? '0px' : look.shape.border === 'strong' ? '2px' : '1px',
    'list-width':look.wide.list.width+'px', 'inspector-width':look.wide.inspector.width+'px',
    'bubble-width':look.thread.width === 'full' ? '100%' : look.thread.width === 'narrow' ? 'min(540px, 76%)' : 'min(760px, 86%)',
    'code-ink':codeInk(palette), 'code-add':codeInk(palette,palette.good),
    'code-del':codeInk(palette,palette.danger), 'code-hunk':codeInk(palette,palette.warning),
    'handoff-ink':ink_for(palette.handoff),
  };
  for (const key of allowedColors) vars[key] = palette[key];
  // The variables keep the names of our PC sizes. The phone has no `large` and `huge`.
  for (const [name,step] of Object.entries({'text-12':'tiny','text-13':'small','text-14':'body','text-16':'title','text-20':'large','text-28':'huge'}))
    vars[name] = (view.steps[step] ?? view.steps.title).size+'px';
  for (const [key,value] of Object.entries(vars)) root.style.setProperty('--'+key,String(value));
  // Keep the settings controls under the pointer during text previews.
  if (!previewing) root.style.setProperty('--rail-scale',String(scale));
  root.style.colorScheme = mode;
  root.dataset.layout = [
    width <= 1180 && 'compact', width <= 960 && 'wrap', view.overlay ? 'overlay' : 'columns', width <= 720 && 'small',
  ].filter(Boolean).join(' ');
  root.dataset.large = String(scale>=1.3);
  root.dataset.motion = motion;
  const style = messages(look,view.mine);
  root.dataset.bubbles = style.lines ? 'lines' : style.you;
  root.dataset.replies = style.agent;
  root.dataset.sources = String(look.thread.show.sources);
}

export const codeFont = (view: ReturnType<typeof drawing>) => ({
  fontFamily:view.mono, fontSize:Math.round(codeSize*view.scale), fontWeight:String(view.weight),
});
