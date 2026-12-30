package app.bob.companion

import app.bob.companion.look.*
import kotlinx.serialization.json.*

/**
 * Stands before everything else in a page that Bob keeps. Such a page has no storage of its own: this gives it one, filled
 * with what was typed before, and tells the app about each change. The page itself could also call `bobKeep`; it reaches
 * only its own typed text that way. The rules for the size are the same as on the server.
 */
private const val BRIDGE = """(() => {
  const given = GIVEN, tells = TELLS, ROOM = 512 * 1024, KEYS = 200;
  const bytes = text => new TextEncoder().encode(text).length;
  const whole = text => { text = String(text); return text.toWellFormed ? text.toWellFormed() : text; };
  const storage = (start, tell) => {
    const now = new Map(Object.entries(start)), kept = new Map(now), changed = new Set();
    let used = 0, soon = false;
    for (const [key, value] of now) used += bytes(key) + bytes(value);
    const send = () => {
      soon = false;
      const set = {}, remove = [];
      for (const key of changed) {
        if (now.get(key) === kept.get(key)) continue;
        if (now.has(key)) { set[key] = now.get(key); kept.set(key, set[key]); } else { remove.push(key); kept.delete(key); }
      }
      changed.clear();
      if (Object.keys(set).length || remove.length) tell(JSON.stringify({ set, remove }));
    };
    const touch = key => { if (!tell) return; changed.add(key); if (!soon) { soon = true; queueMicrotask(send); } };
    const api = {
      getItem: key => now.get(String(key)) ?? null,
      setItem(key, value) {
        key = whole(key); value = whole(value);
        const size = used + bytes(value) + (now.has(key) ? -bytes(now.get(key)) : bytes(key));
        if (size > ROOM || !now.has(key) && now.size >= KEYS) throw new DOMException('This app has no room left for more data.', 'QuotaExceededError');
        used = size; now.set(key, value); touch(key);
      },
      removeItem(key) {
        key = String(key);
        if (!now.has(key)) return;
        used -= bytes(key) + bytes(now.get(key)); now.delete(key); touch(key);
      },
      clear() { for (const key of [...now.keys()]) api.removeItem(key); },
      key: index => [...now.keys()][index] ?? null,
    };
    return new Proxy(api, {
      get: (_, key) => key === 'length' ? now.size : key in api ? api[key] : now.get(String(key)),
      set: (_, key, value) => (api.setItem(key, value), true),
      deleteProperty: (_, key) => (api.removeItem(key), true),
      has: (_, key) => key in api || now.has(String(key)),
      ownKeys: () => [...now.keys()],
      getOwnPropertyDescriptor: (_, key) => now.has(String(key)) ? { configurable: true, enumerable: true, writable: true, value: now.get(String(key)) } : undefined,
    });
  };
  const keep = window.bobKeep;
  for (const [name, value] of [['localStorage', storage(given, tells && keep ? text => keep.postMessage(text) : null)], ['sessionStorage', storage({}, null)]])
    Object.defineProperty(window, name, { configurable: true, value });
})()"""

internal fun pageBridge(typed: Map<String,String>, tells: Boolean) = BRIDGE.replace("TELLS",tells.toString())
    .replace("GIVEN",JsonObject(typed.mapValues { JsonPrimitive(it.value) }).toString())

/** One message of the page, or null when it is not one of ours. */
internal fun typedChange(message: String?): Pair<Map<String,String>,List<String>>? {
    if (message == null || message.length > 2 * ROOM) return null
    val row = runCatching { Json.parseToJsonElement(message) as? RowData }.getOrNull() ?: return null
    return (row.texts("set") to row.ids("remove")).takeIf { it.first.isNotEmpty() || it.second.isNotEmpty() }
}
