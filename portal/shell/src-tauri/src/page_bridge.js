// Stands before everything else in a page that runs in Bob's window. The page has no storage and no way
// out of its own: this gives it a storage that Bob keeps, and tells Bob about links and errors.
(() => {
  const given = window.__BOB__ || {}, ROOM = 512 * 1024, KEYS = 200;
  delete window.__BOB__;
  const up = message => { if (parent !== window) parent.postMessage({ bob: 1, ...message }, '*'); };

  // From one file of the page to the next the window's name carries what was typed since Bob gave it out.
  const token = location.pathname.split('/')[1];
  let kept = [given.store || {}, {}];
  try { const left = JSON.parse(window.name); if (left.token === token) { kept = left.kept; window.name = ''; } } catch {}
  const stores = kept.map(all => new Map(Object.entries(all)));
  addEventListener('pagehide', () => { window.name = JSON.stringify({ token, kept: stores.map(all => Object.fromEntries(all)) }); });

  const bytes = text => new TextEncoder().encode(text).length;
  // Half of an emoji, as a page can cut it, does not get through to the server.
  const whole = text => { text = String(text); return text.toWellFormed ? text.toWellFormed() : text; };
  const storage = (now, tell) => {
    const kept = new Map(now), changed = new Set();
    let timer = 0, used = 0;
    for (const [key, value] of now) used += bytes(key) + bytes(value);
    const send = () => {
      clearTimeout(timer); timer = 0;
      const set = {}, remove = [];
      for (const key of changed) {
        if (now.get(key) === kept.get(key)) continue;
        if (now.has(key)) { set[key] = now.get(key); kept.set(key, set[key]); } else { remove.push(key); kept.delete(key); }
      }
      changed.clear();
      if (Object.keys(set).length || remove.length) tell({ op: 'save', set, remove });
    };
    const touch = key => { if (!tell) return; changed.add(key); clearTimeout(timer); timer = setTimeout(send, 300); };
    if (tell) for (const event of ['pagehide', 'visibilitychange']) addEventListener(event, send);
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
  for (const [name, value] of [['localStorage', storage(stores[0], up)], ['sessionStorage', storage(stores[1])]])
    Object.defineProperty(window, name, { configurable: true, value });

  const text = a => { try { return typeof a === 'string' ? a : a instanceof Error ? a.name + ': ' + a.message : JSON.stringify(a); } catch { return String(a); } };
  // Bob keeps ten of them. A loop full of errors does not become a flood, and what was blocked does not hide an error.
  const left = { error: 50, blocked: 30 };
  const say = (level, words) => { if (left[level]-- > 0) up({ op: 'console', level, text: String(words).slice(0, 2000) }); };
  const real = console.error.bind(console);
  console.error = (...all) => { say('error', all.map(text).join(' ')); real(...all); };
  addEventListener('error', e => say('error', e.message ? e.message + ' at ' + (e.filename || '').split('/').pop() + ':' + e.lineno
    : 'could not load ' + String(e.target.src || e.target.href || e.target.tagName).split(token + '/').pop()), true);
  addEventListener('unhandledrejection', e => say('error', 'unhandled: ' + text(e.reason)));
  addEventListener('securitypolicyviolation', e => say('blocked', e.violatedDirective + ' ' + e.blockedURI));

  // A dialog of the engine would stop all of Bob and look like his own. What a page says stands in the page.
  let line;
  window.alert = (words = '') => {
    if (!line) {
      const host = document.createElement('div'), root = host.attachShadow({ mode: 'closed' }), close = document.createElement('button');
      host.style.cssText = 'all:initial;position:fixed;inset:auto 0 0;z-index:2147483647';
      root.innerHTML = '<style>div{display:flex;gap:12px;align-items:center;max-height:40vh;overflow:auto;padding:10px 14px;font:14px system-ui;color:CanvasText;background:Canvas;border-top:1px solid}span{flex:1;white-space:pre-wrap;overflow-wrap:anywhere}button{font:inherit}</style><div role="alert"><span></span></div>';
      close.textContent = 'OK'; close.onclick = () => host.remove();
      root.querySelector('div').append(close);
      line = { host, text: root.querySelector('span') };
    }
    line.text.textContent = String(words).slice(0, 2000);
    document.documentElement.append(line.host);
  };
  for (const [name, answer] of [['confirm', false], ['prompt', null], ['print', undefined]])
    window[name] = () => { say('error', name + '() does not work in Bob. Build the question or the view into the page itself.'); return answer; };

  // A page cannot leave Bob. A link to the internet becomes a question to the person.
  const link = address => {
    let to;
    try { to = new URL(address, document.baseURI); } catch { return false; }
    if (!/^https?:$/.test(to.protocol) || to.origin === location.origin || to.hostname === 'bobpage.localhost') return false;
    up({ op: 'link', href: to.href.slice(0, 2000) });
    return true;
  };
  addEventListener('click', e => {
    const a = e.target.closest?.('a[href]');
    if (a && !e.defaultPrevented && link(a.href)) e.preventDefault();
  });
  window.open = address => { link(address ?? ''); return null; };
  up({ op: 'ready', saves: true });
})();
