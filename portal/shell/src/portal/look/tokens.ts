// Contrast calculation endpoints and pre-v1 migration baseline.
export const white = '#ffffff';
export const black = '#000000';
export const oldDefaults = { experience:'simple', scale:100, accent:'#c8dccd', density:'comfortable' } as const;
export const codeSize = 13;

// Deliberately independent of the look, including custom properties (which
// 'all' cannot reset). Only installed inside the closed review shadow tree.
export const protectedSize = (scale:number) => ({fontSize:16*Math.max(1,scale)});
export const protectedStyles = `
:host, dialog, aside {
  all: initial;
  box-sizing: border-box;
  direction: ltr;
  unicode-bidi: isolate;
  color-scheme: light;
  accent-color: #155856;
  color: #192c33;
  background: #fff;
  font: 16px/1.5 system-ui, sans-serif;
  text-align: left;
  overflow-wrap: anywhere;
}
* { box-sizing: border-box; max-width: 100%; }
dialog[open], aside {
  display: block;
  position: fixed;
  z-index: 2147483647;
  inset: 0;
  margin: auto;
  width: min(37.5em, 94vw);
  height: fit-content;
  max-height: 92dvh;
  overflow: auto;
  overscroll-behavior: contain;
  border: 2px solid #33575b;
  border-radius: 16px;
  padding: 20px 24px;
  box-shadow: 0 12px 40px #102b3540;
}
dialog::backdrop { background: #20333e; }
aside {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  inset: 76px 0 auto;
  width: min(780px, 96vw);
  max-height: 40dvh;
  padding: 12px 18px;
}
aside.corner {
  inset: 6px 6px auto auto;
  width: fit-content;
  max-width: calc(100vw - 12px);
  padding: 2px 6px 2px 12px;
  gap: 6px;
  flex-wrap: nowrap;
  white-space: nowrap;
  box-shadow: 0 2px 8px #102b3520;
}
aside.corner span, aside.corner button { font-size: min(1em, 5vw); }
aside.corner button { margin: 0; padding: 0 6px; }
aside div { flex: 1 1 320px; max-height: 21dvh; overflow: auto; }
aside p { margin: 0; }
.waiting-item { border-top: 1px solid #cbd8db; margin-top: 16px; padding-top: 8px; }
.waiting-item:has(> .approval-row > .approval-about) > h2 { display: none; }
header, .decision-row { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
header { justify-content: space-between; color: #245957; border-bottom: 1px solid #cbd8db; padding-bottom: 12px; margin-bottom: 18px; }
h1,h2,h3 { font-size: 1.25em; line-height: 1.3; }
p,dl,blockquote,pre { margin: 12px 0; }
.phone-digits { font-size: 2em; letter-spacing: .06em; }
pre { white-space: pre-wrap; }
dt { font-weight: 600; }
dd { margin: 0 0 10px; white-space: pre-wrap; }
.approval-risk, [role=alert] { padding: 12px; background: #fff1d8; color: #713713; border-radius: 8px; }
button, input, select, textarea, summary {
  font: inherit; color: inherit; background: #fff; border: 1px solid #567178;
  border-radius: 8px; padding: 8px 14px; min-height: 44px; min-width: 44px; margin: 4px 0;
}
button, summary { cursor: pointer; font-weight: 600; }
button + button { margin-left: 6px; }
button.primary, button.caution { color: #fff; background: #155856; border-color: #155856; }
button.caution { background: #883b15; border-color: #883b15; }
button:disabled { opacity: .58; cursor: default; }
button:hover:enabled { text-decoration: underline; }
:focus-visible { outline: 3px solid #275fc6; outline-offset: 2px; }
label { display: block; margin: 8px 0; }
input:not([type=checkbox]):not([type=radio]), textarea { display: block; width: 100%; }
input[type=checkbox],input[type=radio] { vertical-align: middle; min-width: 22px; width: 22px; }
fieldset { min-width: 0; }
`;
