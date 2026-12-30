import { useState } from 'react';
import { previewHtml } from './BuilderPreview';
import { opensHere, siteName, targetKey, useOpenPage, useWindows } from './page-window';
import type { App, Picture } from './work-protocol';
import type { WorkDesk } from './work-desk';

const WINDOW = 800;
const WIDEST = 2400;
/** A page that is wider than its window would lose its right side. Look how far it really reaches. */
async function pageWidth(draw: (wide: number, seen: number) => Promise<HTMLImageElement>, canvas: HTMLCanvasElement) {
  const width = (canvas.width = 600),
    height = (canvas.height = 375);
  const ctx = canvas.getContext('2d', { willReadFrequently: true })!;
  ctx.drawImage(await draw(WINDOW, WIDEST), 0, 0, width, height);
  const pixels = ctx.getImageData(0, 0, width, height).data;
  let right = 0;
  for (let at = 3; at < pixels.length; at += 4) if (pixels[at] > 8) right = Math.max(right, ((at >> 2) % width) + 1);
  const reach = (right * WIDEST) / width;
  // A shadow or a rounded edge may stick out a little.
  return reach > WINDOW + 16 ? reach : WINDOW;
}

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
  // `seen` is how much of the drawing the picture takes in; the page itself gets a window of `wide`.
  async function draw(wide: number, seen = wide) {
    const image = new Image();
    image.src =
      'data:image/svg+xml;charset=utf-8,' +
      encodeURIComponent(
        `<svg xmlns="http://www.w3.org/2000/svg" width="${wide}" height="${(wide * 5) / 8}" viewBox="0 0 ${seen} ${(seen * 5) / 8}">` +
          // Around a short page its colour goes on to the end, as in a window.
          `<style>body{min-height:${(wide * 5) / 8}px}</style><foreignObject width="${wide}" height="${(wide * 5) / 8}" style="overflow:visible">${content}</foreignObject></svg>`,
      );
    await image.decode();
    return image;
  }
  const canvas = document.createElement('canvas');
  const image = await draw(await pageWidth(draw, canvas));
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
function coverIsNew(id: string, sha: string, made = false) {
  try {
    const key = 'bobportal.cover.2:' + id;
    if (made) localStorage.setItem(key, sha);
    return localStorage.getItem(key) === sha;
  } catch {
    return true;
  }
}
const pictures = new WeakMap<WorkDesk, Map<string, Promise<string>>>();
const redrawn = new Map<string, number>();
/** Goes up when a cover is drawn again for the same page. */
export const coverTimes = (id: string) => redrawn.get(id) ?? 0;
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

/** The picture of a page in the Library, made from what was just opened. */
export async function keepCover(desk: WorkDesk, app: App, html: string, sha: string) {
  // Pictures made before 29 December 2026 lost the colours of drawings and the right side of wide pages: make each once more.
  if ((sha === app.picture_sha256 && coverIsNew(app.id, sha)) || !desk.can('library.picture_set')) return;
  const picture = await coverPicture(previewHtml(html), sha);
  if (!picture || !desk.online) return;
  await desk.client.libraryPictureSet(app.id, picture);
  coverIsNew(app.id, sha, true);
  pictures.get(desk)?.delete(JSON.stringify([app.id, sha]));
  redrawn.set(app.id, coverTimes(app.id) + 1);
  await desk.refresh();
}

/** A website needs no server. */
export const canOpen = (desk: WorkDesk, app: App) => !!app.url || desk.can('builder.preview');

export function LibraryPage({ desk, app }: { desk: WorkDesk; app: App }) {
  const page = useOpenPage(),
    [busy, setBusy] = useState(false);
  useWindows(page?.windows);
  if (!opensHere(app)) {
    if (!app.found_url) return null;
    return (
      <span className="lib-found">
        <span>
          This app has a web address in its text: <strong>{siteName(app.found_url)}</strong>
        </span>
        <button
          className="primary"
          disabled={busy || !desk.can('library.change')}
          onClick={() => {
            setBusy(true);
            void desk
              .apply('Web address of ' + app.name + ' saved.', () => desk.store.change('app', app, { url: app.found_url }))
              .finally(() => setBusy(false));
          }}
        >
          Use this address
        </button>
      </span>
    );
  }
  const target = { kind: 'app', id: app.id } as const,
    key = targetKey(target);
  return (
    <>
      <button
        className="primary play"
        disabled={!page || !canOpen(desk, app)}
        onClick={() => page?.open(target, app.name)}
      >
        Open
      </button>
      {app.url && page?.windows.inBrowser(key) && (
        <span className="lib-found">
          <span>Opens in your browser.</span>
          <button className="link" onClick={() => page.windows.setBrowser(key, false)}>
            Open in Bob instead
          </button>
        </span>
      )}
    </>
  );
}
