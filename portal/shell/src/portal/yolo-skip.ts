// "Don't show this again" for the yolo risk dialogs.
// This only skips the app's own warning dialogs. The server still needs an active owner
// session and the yolo acknowledgement, yolo still expires, and protected actions still ask.
// 'pc-bar' is the line at the top while Yolo is on: the owner may hide it. The mode beside the message box still says Yolo.
export type YoloKind = 'builder' | 'pc' | 'pc-bar';

const key = (kind: YoloKind, scope: string) => `bob:yolo-skip:v1:${kind}:${scope}`;

export function yoloSkipped(kind: YoloKind, scope = ''): boolean {
  try { return localStorage.getItem(key(kind, scope)) === '1'; } catch { return false; }
}

export function setYoloSkipped(kind: YoloKind, skip: boolean, scope = ''): void {
  try {
    if (skip) localStorage.setItem(key(kind, scope), '1'); else localStorage.removeItem(key(kind, scope));
  } catch { /* The dialog keeps showing; nothing else depends on this. */ }
  window.dispatchEvent(new Event('bob-yolo-skip-changed'));
}

// Every remembered skip, any scope: Settings turns them all back on at once.
export function anyYoloSkipped(): boolean {
  try { return Object.keys(localStorage).some(k => k.startsWith('bob:yolo-skip:v1:')); } catch { return false; }
}

export function resetYoloSkips(): void {
  try { for (const k of Object.keys(localStorage)) if (k.startsWith('bob:yolo-skip:v1:')) localStorage.removeItem(k); } catch { /* nothing stored */ }
  window.dispatchEvent(new Event('bob-yolo-skip-changed'));
}
