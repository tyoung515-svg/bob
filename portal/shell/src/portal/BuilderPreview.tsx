import { useLook } from './look/store';
import { themeEditor } from './look/editor';
import { ReadFaultText } from './provider-restart';
import { useEffect, useRef, useState } from 'react';
import type { PortalClient } from './portal-client';
import type { BuilderPreviewData } from './portal-protocol';
import { portalMessage, recordText, toPortalError } from './portal-protocol';
import { useOpenPage } from './page-window';

export const BUILDER_PREVIEW_CAP = 5 * 1024 * 1024;
export const STATIC_IN_APP_PREVIEW_CSP = "default-src 'none'; script-src 'none'; connect-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src 'none'; media-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'";
export const rasterMime = (mime: string) => ['image/png', 'image/jpeg', 'image/gif', 'image/webp'].includes(mime);
export const textMime = (mime: string) => mime.startsWith('text/') || ['application/json', 'application/xml', 'application/javascript'].includes(mime);

// A drawing inside the page carries its shape and its colours in attributes. Without them every
// shape is drawn as SVG's own default: a black box, or nothing at all.
const DRAWING = new Set(`viewBox preserveAspectRatio d points pathLength x y x1 y1 x2 y2 dx dy cx cy r rx ry fx fy fr rotate transform
  textLength lengthAdjust startOffset offset spreadMethod gradientUnits gradientTransform patternUnits patternContentUnits patternTransform
  clipPathUnits maskUnits maskContentUnits markerUnits markerWidth markerHeight refX refY orient
  filterUnits primitiveUnits in in2 result stdDeviation mode operator k1 k2 k3 k4 type values
  color fill fill-opacity fill-rule stroke stroke-width stroke-opacity stroke-linecap stroke-linejoin stroke-miterlimit stroke-dasharray stroke-dashoffset
  stop-color stop-opacity flood-color flood-opacity opacity visibility display overflow paint-order vector-effect clip-path clip-rule mask filter
  marker-start marker-mid marker-end mix-blend-mode font-family font-size font-style font-weight letter-spacing word-spacing
  text-anchor text-decoration dominant-baseline alignment-baseline baseline-shift writing-mode`.split(/\s+/));
const CALLS = new Set(`rgb rgba hsl hsla hwb lab lch oklab oklch color color-mix var calc min max clamp matrix translate translatex translatey
  scale scalex scaley rotate skewx skewy blur brightness contrast drop-shadow grayscale hue-rotate invert opacity saturate sepia
  circle ellipse inset polygon`.split(/\s+/));
const NEAR = /^#[\w:.-]+$/;
/** Only drawing: a value may point at a part of the same page and at nothing else. */
function drawingValue(name: string, value: string) {
  if (name === 'href' || name === 'xlink:href') return NEAR.test(value);
  if (!DRAWING.has(name)) return false;
  // Attributes of this kind are read as CSS, so an address can hide behind an escape or a comment.
  if (/[\\@]|\/\*/.test(value)) return false;
  const parts = value.split('(');
  return parts.slice(1).every((inside, index) => {
    const call = /([\w-]*)\s*$/.exec(parts[index].slice(-40))![1].toLowerCase();
    return call === 'url' ? NEAR.test(inside.split(')')[0].trim().replace(/^(['"])(.*)\1$/, '$2')) : CALLS.has(call);
  });
}
/** A drawing that repeats itself inside itself can grow without end and hold up the window. */
function endless(root: DocumentFragment) {
  const parts = new Map(Array.from(root.querySelectorAll('[id]'), node => ['#' + node.id, node]));
  let left = 5000;
  const visit = (from: ParentNode, above: Element[]) => {
    for (const use of from.querySelectorAll('use')) {
      if (--left < 0) return;
      const part = parts.get(use.getAttribute('href') ?? use.getAttribute('xlink:href') ?? '');
      if (part && !above.includes(part)) visit(part, [...above, part]);
    }
  };
  visit(root, []);
  return left < 0;
}

// Keep markup and formatting; strip active elements and navigation. CSP also
// blocks CSS URLs/imports, remote images, fonts and other network requests.
export function previewHtml(html: string): string {
  // Template contents remain inert while parsing, including resource URLs.
  // Do not parse into a browsing document before removing those attributes.
  const template = document.createElement('template');
  template.innerHTML = html;
  template.content.querySelectorAll('script,iframe,frame,object,embed,link,meta,base').forEach(node => node.remove());
  template.content.querySelectorAll('*').forEach(node => {
    const drawn = node.namespaceURI === 'http://www.w3.org/2000/svg' && !['a', 'image', 'feImage'].includes(node.localName);
    for (const attribute of Array.from(node.attributes)) {
      if (!['class', 'style', 'id', 'title', 'alt', 'width', 'height', 'colspan', 'rowspan', 'dir', 'lang', 'role'].includes(attribute.name) && !attribute.name.startsWith('aria-') && !(drawn && drawingValue(attribute.name, attribute.value)) &&
          !(node.tagName === 'IMG' && attribute.name === 'src' && /^data:image\/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]+$/.test(attribute.value))) node.removeAttribute(attribute.name);
    }
  });
  if (endless(template.content)) template.content.querySelectorAll('use').forEach(node => node.remove());
  return `<!doctype html><html><head><meta http-equiv="Content-Security-Policy" content="${STATIC_IN_APP_PREVIEW_CSP}"></head><body>${template.innerHTML}</body></html>`;
}

export function decodePreview(data: BuilderPreviewData): { text: string; image: string | null } {
  if (typeof data.mime !== 'string' || !Number.isSafeInteger(data.size) || data.size < 0 || typeof data.truncated !== 'boolean' ||
      (data.bytes_b64 !== null && (typeof data.bytes_b64 !== 'string' || data.bytes_b64.length > Math.ceil(BUILDER_PREVIEW_CAP / 3) * 4 || data.bytes_b64.length % 4 !== 0 || !/^[A-Za-z0-9+/]*={0,2}$/.test(data.bytes_b64)))) throw new Error('Invalid preview data.');
  if (data.bytes_b64 === null) return { text: 'No preview bytes returned by the server.', image: null };
  const bytes = Uint8Array.from(atob(data.bytes_b64), c => c.charCodeAt(0));
  if (bytes.length > BUILDER_PREVIEW_CAP || (!data.truncated && bytes.length !== data.size)) throw new Error('Invalid preview size.');
  return { text: textMime(data.mime) ? new TextDecoder().decode(bytes) : 'This file type has no inline preview.', image: rasterMime(data.mime) ? `data:${data.mime};base64,${data.bytes_b64}` : null };
}

type Mark = NonNullable<BuilderPreviewData['marks']>[number];
function PreviewText({ text, path, marks }: { text: string; path: string; marks: Mark[] }) {
  const view = useLook();
  const [highlighted, setHighlighted] = useState('');
  const box = useRef<HTMLPreElement>(null);
  useEffect(() => {
    let live = true; setHighlighted('');
    // Reuse the IDE's existing Monaco tokenizer; large files stay readable
    // without spending seconds colorizing megabytes on the UI thread.
    if (text.length <= 256 * 1024) void (async () => {
      const monaco = await import('monaco-editor/esm/vs/editor/editor.api');
      await import('monaco-editor/esm/vs/basic-languages/monaco.contribution');
      const extension = path.split('.').pop()?.toLowerCase();
      const language = ({ py: 'python', js: 'javascript', jsx: 'javascript', ts: 'typescript', tsx: 'typescript', json: 'json', css: 'css', md: 'markdown', rs: 'rust', sh: 'shell', ps1: 'powershell', yaml: 'yaml', yml: 'yaml', xml: 'xml', html: 'html' } as Record<string, string>)[extension ?? ''] ?? 'plaintext';
      if (!live) return;
      themeEditor(monaco,view);
      const html = await monaco.editor.colorize(text, language, { tabSize: 4 });
      if (live) setHighlighted(html);
    })().catch(() => { /* plaintext remains available when tokenizer is unavailable */ });
    return () => { live = false; };
  }, [text, path, view]);
  const style = { maxHeight: '24rem', overflow: 'auto', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' } as const;
  const code = view.mode === 'dark' ? 'monaco-colorized vs-dark' : 'monaco-colorized vs';
  // Monaco escapes source text before producing its trusted token markup.
  if (!marks.length) return highlighted ? <pre className={code} style={style} dangerouslySetInnerHTML={{ __html: highlighted }} /> : <pre style={style}>{text}</pre>;
  // With errors every line stands alone, so a line can carry its colour and be looked for. Monaco ends each line with <br/>.
  const lines = text.split(/\r\n|\r|\n/), tokens = highlighted.split(/<br\s*\/?>/), wrong = new Map(marks.map(mark => [mark.line, mark.message]));
  return <>
    <section className="preview-marks" aria-label="Errors in this file"><p role="status">{marks.length === 1 ? '1 error' : `${marks.length} errors`} in this file</p>
      <ul>{marks.map((mark, i) => <li key={i}><button type="button" className="link" onClick={() => box.current?.querySelector(`[data-line="${mark.line}"]`)?.scrollIntoView({ block: 'center' })}>Line {mark.line}</button>: {mark.message}</li>)}</ul></section>
    <pre ref={box} className={highlighted ? code : undefined} style={style}>{lines.map((line, i) => {
      const here = { 'data-line': i + 1, ...(wrong.has(i + 1) ? { className: 'preview-wrong', title: wrong.get(i + 1) } : {}) };
      return tokens.length >= lines.length && highlighted ? <div key={i} {...here} dangerouslySetInnerHTML={{ __html: tokens[i] || '&nbsp;' }} /> : <div key={i} {...here}>{line || ' '}</div>;
    })}</pre></>;
}

export function BuilderPreview({ client, conversationId, initialPath = '', autoLoad = false, readOnlyPath = false, onWindow }: { client: PortalClient; conversationId: string; initialPath?: string; autoLoad?: boolean; readOnlyPath?: boolean;
  /** It was a page, and it is open in the working window now. */
  onWindow?: () => void }) {
  const [path, setPath] = useState(initialPath);
  const [data, setData] = useState<BuilderPreviewData | null>(null);
  const [decoded, setDecoded] = useState<{ text: string; image: string | null } | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [opened, setOpened] = useState(false);
  const page = useOpenPage();
  const epoch = useRef(0);
  useEffect(() => { epoch.current++; setData(null); setDecoded(null); return () => { epoch.current++; }; }, [client, conversationId]);
  useEffect(() => { if (autoLoad && initialPath) void load(); }, [client, conversationId, initialPath, autoLoad]);
  async function load() {
    const generation = ++epoch.current;
    setData(null); setDecoded(null); setError(''); setOpened(false);
    // A page runs in the working window. Every way here began with a press on its name.
    if (page && /\.html?$/i.test(path)) { page.open({ kind: 'project', conversation: conversationId, path }); onWindow?.(); return; }
    setBusy(true);
    try {
      const value = await client.builderPreview(conversationId, path);
      if (value.path !== path) throw new Error('Preview path did not match the request.');
      const body = decodePreview(value);
      if (generation === epoch.current) { setData(value); setDecoded(body); }
    } catch (e) { if (generation === epoch.current) setError(JSON.stringify(toPortalError(e))); }
    finally { if (generation === epoch.current) setBusy(false); }
  }
  async function open() {
    if (!data || busy) return;
    const generation = epoch.current;
    setBusy(true); setError('');
    try {
      // Native re-fetches the scoped file. IPC cannot provide local paths/bytes.
      const result = await client.builderOpenCopy(conversationId, data.path);
      if (!result.opened) throw new Error('The default handler did not open.');
      if (generation === epoch.current) setOpened(true);
    } catch (e) { if (generation === epoch.current) setError(portalMessage(e)); }
    finally { if (generation === epoch.current) setBusy(false); }
  }
  return <section aria-label="Builder file preview" style={{ minWidth: 0 }}>
    <form onSubmit={e => { e.preventDefault(); void load(); }}>
      <label>Workspace path <input aria-label="Preview path" value={path} readOnly={readOnlyPath} disabled={busy} onChange={e => setPath(e.target.value)} placeholder="index.html" /></label>
      <button type="submit" disabled={busy || !path.trim()}>Preview</button>
    </form>
    {data && decoded && <>
      <p>{data.path} · {data.mime} · {data.size} bytes{data.truncated ? ' · Truncated' : ''}</p>
      <p>Workspace file{data.provenance?.modified_at ? `, modified ${new Date(data.provenance.modified_at * 1000).toISOString()}` : ''}. Current lane workspace; checked snapshots and publication receipts describe their recorded revisions.</p>
      {data.provenance && <details><summary>Details</summary><pre>{recordText(data.provenance)}</pre></details>}
      {decoded.image ? <img src={decoded.image} alt={data.path} style={{ maxWidth: '100%' }} /> : <PreviewText text={decoded.text} path={data.path} marks={Array.isArray(data.marks) ? data.marks : []} />}
      <button type="button" disabled={busy || data.truncated || data.bytes_b64 === null || !(textMime(data.mime) || rasterMime(data.mime))} onClick={() => void open()}>Open on this PC</button>
      <p>Opens a temporary copy in the program you normally use. Code files open as text.</p>
    </>}
    {opened && <p role="status">Opened a temporary copy.</p>}{error && <p role="alert"><ReadFaultText client={client} error={error} /></p>}
  </section>;
}
