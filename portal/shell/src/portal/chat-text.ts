export const MESSAGE_BYTES = 1024 * 1024;
export const REQUEST_BYTES = 4 * MESSAGE_BYTES;
export function messageProblem(text: string, args: object = {}, op = 'chat.send') {
  if (text.length <= Math.floor(MESSAGE_BYTES / 3)) return '';
  const bytes = new TextEncoder();
  if (bytes.encode(text).length > MESSAGE_BYTES)
    return 'Please shorten your message to 1 MB or less. Some letters take more space than others.';
  // Count JSON escaping too, allowing for the longest native request number.
  const frame = JSON.stringify({id:0, op, args:{...args,content:text}});
  return bytes.encode(frame).length + 19 > REQUEST_BYTES
    ? 'Please shorten your message. With special characters, it must fit in 4 MB.' : '';
}

const prefix = (owner:string) => 'bob-draft:'+owner+':';
export function readDraft(owner:string, id:string) {
  if (!owner || !id) return '';
  try { return localStorage.getItem(prefix(owner)+id) ?? ''; }
  catch { return ''; }
}
export function saveDraft(owner:string, id:string, text:string) {
  if (!owner || !id) return;
  const base = prefix(owner), key = base+id;
  try {
    localStorage.removeItem(key);
    if (!text) return;
    // Keep at most 20 chats and two million UTF-16 units in this profile.
    const keys = Object.keys(localStorage).filter(k=>k.startsWith(base));
    let size = text.length;
    for (const k of keys) size += localStorage.getItem(k)?.length ?? 0;
    while (keys.length && (keys.length >= 20 || size > 2 * MESSAGE_BYTES)) {
      const old = keys.shift()!;
      size -= localStorage.getItem(old)?.length ?? 0;
      localStorage.removeItem(old);
    }
    if (text.length <= 2 * MESSAGE_BYTES) localStorage.setItem(key,text);
  } catch { /* A full or private store must not interrupt typing. */ }
}
export function pruneDrafts(owner:string, chats:Set<string>) {
  const base = prefix(owner);
  try {
    for (const key of Object.keys(localStorage))
      if (key.startsWith(base) && !chats.has(key.slice(base.length))) localStorage.removeItem(key);
  } catch { /* Storage unavailable. */ }
}
