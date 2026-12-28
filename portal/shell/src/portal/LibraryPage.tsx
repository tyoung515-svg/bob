import { useEffect, useState } from 'react';
import { decodePreview, hasPreviewScripts, previewHtml } from './BuilderPreview';
import type { App, Picture } from './work-protocol';
import { workError, type WorkDesk } from './work-desk';

// Render the same inert markup as the static preview. SVG in an image has
// no browsing context. No reading screen pixels or the surrounding shell.
export async function coverPicture(html: string, sha256: string): Promise<Picture | null> {
  const template = document.createElement('template');
  template.innerHTML = html;
  const body = document.createElementNS('http://www.w3.org/1999/xhtml', 'body');
  body.append(template.content);
  const visible = body.cloneNode(true) as Element;
  visible.querySelectorAll('style,title,template').forEach((node) => node.remove());
  if (!visible.textContent?.trim() && !visible.querySelector('img,svg')) return null;
  const content = new XMLSerializer().serializeToString(body);
  const svg =
    '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="500"><foreignObject width="800" height="500">' +
    content +
    '</foreignObject></svg>';
  const image = new Image();
  image.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
  await image.decode();
  const canvas = document.createElement('canvas');
  for (const width of [640, 400, 256]) {
    canvas.width = width;
    canvas.height = (width * 5) / 8;
    const ctx = canvas.getContext('2d')!;
    ctx.fillStyle = getComputedStyle(document.querySelector('.portal')!).getPropertyValue('--paper');
    ctx.fillRect(0, 0, width, canvas.height);
    ctx.drawImage(image, 0, 0, width, canvas.height);
    // Check the drawing itself, including pages hidden by a stylesheet.
    const pixels = ctx.getImageData(0, 0, width, canvas.height).data;
    const colors = new Uint32Array(pixels.buffer);
    if (!colors.some((color) => color !== colors[0])) return null;
    const bytes_b64 = canvas.toDataURL('image/jpeg', 0.85).split(',')[1];
    if (bytes_b64 && bytes_b64.length <= 240000) return { sha256, bytes_b64, mime: 'image/jpeg' };
  }
  throw Error('Could not make the picture.');
}
const pictures = new WeakMap<WorkDesk, Map<string, Promise<string>>>();
export function coverUrl(desk: WorkDesk, id: string, sha: string) {
  let cache = pictures.get(desk);
  if (!cache) pictures.set(desk, (cache = new Map()));
  const key = JSON.stringify([id, sha]);
  const prior = cache.get(key);
  if (prior) return prior;
  if (!desk.can('library.picture')) return Promise.resolve('');
  const promise = desk.client
    .libraryPicture(id)
    .then((p) => {
      if (p.sha256 !== sha || !['image/jpeg', 'image/png', 'image/webp'].includes(p.mime)) throw Error();
      return 'data:' + p.mime + ';base64,' + p.bytes_b64;
    })
    .catch(() => {
      cache.delete(key);
      return '';
    });
  if (cache.size >= 100) cache.delete(cache.keys().next().value!);
  cache.set(key, promise);
  return promise;
}

export function LibraryPage({ desk, app }: { desk: WorkDesk; app: App }) {
  const [page, setPage] = useState(''),
    [scripts, setScripts] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  useEffect(() => {
    setPage('');
    setError('');
  }, [app.id]);
  async function openCopy() {
    if (!app.project_id || busy) return;
    setBusy(true);
    setError('');
    try {
      const result = await desk.client.builderProjectResult(app.project_id);
      if (result.project_id !== app.project_id || !/\.html$/i.test(result.path))
        throw Error('This project has no page to open yet.');
      await desk.client.builderOpenCopy(result.conversation_id, result.path);
    } catch (e) {
      setError(workError(e));
    } finally {
      setBusy(false);
    }
  }
  async function open() {
    setBusy(true);
    setError('');
    try {
      const data = await desk.client.libraryPreview(app.id);
      if (data.truncated || !data.bytes_b64 || data.mime !== 'text/html') throw Error('Could not open the full page.');
      const { text } = decodePreview(data);
      const html = previewHtml(text);
      setScripts(hasPreviewScripts(text));
      setPage(html);
      const sha = data.provenance?.sha256;
      if (desk.can('library.change')) {
        const prior = desk.apps.find((a) => a.id === app.id);
        if (prior)
          await desk.saveApp(
            { ...prior, last_launched: new Date().toISOString(), launches: prior.launches + 1 },
            app,
            prior,
          );
      }
      if (sha && sha !== app.picture_sha256 && desk.can('library.picture_set')) {
        try {
          const picture = await coverPicture(html, sha);
          if (picture && desk.online) {
            await desk.client.libraryPictureSet(app.id, picture);
            await desk.refresh();
          }
        } catch {
          setError('The page opened, but its picture could not be saved.');
        }
      }
    } catch (e) {
      setError(workError(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <button className="primary play" disabled={busy || !desk.can('builder.preview')} onClick={() => void open()}>
        {busy ? 'Opening…' : 'Open page'}
      </button>
      {!page && error && <p role="alert">{error}</p>}
      {page && (
        <div className="library-page">
          <header className="cal-toolbar">
            <strong>{app.name}</strong>
            <span className="spacer" />
            {!app.project_id ? (
              <span>Choose the project in Edit to open this page on your PC.</span>
            ) : !desk.has('builder.project.result') ? (
              <span>Open this page from its project to use its buttons.</span>
            ) : (
              <>
                {scripts && <span>Open this preview on your PC to use its buttons.</span>}
                <button disabled={busy || !desk.online} onClick={() => void openCopy()}>
                  Open on this PC
                </button>
              </>
            )}
            {error && <span role="alert">{error}</span>}
            <button autoFocus onClick={() => setPage('')}>
              Close page
            </button>
          </header>
          <iframe sandbox="" referrerPolicy="no-referrer" title={app.name} srcDoc={page} />
        </div>
      )}
    </>
  );
}
