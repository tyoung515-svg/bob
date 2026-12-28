#!/usr/bin/env python3
"""Reference implementation of the look contract. Running it rewrites recommended.json, catalog.json and
fixtures.json next to it. The PC app, the server and the phone app must all reproduce fixtures.json exactly."""
import copy, json, pathlib, re
HERE = pathlib.Path(__file__).parent
W, B = "#ffffff", "#000000"

# ---------------------------------------------------------------- colour
def rgb(h): return [int(h[i:i + 2], 16) for i in (1, 3, 5)]
def mix(a, b, pct):  # pct is an integer 0-100; integer maths, round half up
    return "#" + "".join(f"{(x * (100 - pct) + y * pct + 50) // 100:02x}" for x, y in zip(rgb(a), rgb(b)))
def lum(h):
    c = [(v / 255) / 12.92 if v / 255 <= 0.04045 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in rgb(h)]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
def contrast(a, b):
    x, y = sorted((lum(a), lum(b)), reverse=True); return (x + 0.05) / (y + 0.05)
def ink_for(fill): return W if contrast(W, fill) >= contrast(B, fill) else B

RECOMMENDED_COLORS = {
 "dark": dict(canvas="#121517", panel="#191d20", raised="#23282b", field="#0e1113", line="#2d3539", ink="#eef1f0",
  muted="#a9b4b8", action="#0c6c90", actionInk=W, link="#4fd3c7", attention="#ffa269", attentionFill="#c4540f",
  attentionInk=W, attentionTint="#2a201a", good="#4fd3c7", warning="#e9cf95", danger="#ffb4a8", dangerInk="#2a1512"),
 "light": dict(canvas=W, panel="#f1f5f6", raised="#e4ecee", field=W, line="#d3dadd", ink="#15191b", muted="#4d575c",
  action="#0c6c90", actionInk=W, link="#0a7067", attention="#a8430d", attentionFill="#c4540f", attentionInk=W,
  attentionTint="#fdeee4", good="#0a7067", warning="#7a5a00", danger="#a32018", dangerInk=W)}
FILLS = {"action": "actionInk", "attentionFill": "attentionInk", "danger": "dangerInk"}

def colors(look, patch, mode):
    """Resolved named colours for one mode. `patch` = everything the person set (person + device), to know what is explicit."""
    c = dict(look["colors"][mode]); mine = (patch.get("colors") or {}).get(mode) or {}
    mine = {k: v for k, v in mine.items() if c.get(k) == v.lower()} if mine else {}
    accent = look.get("accent")
    if accent:
        if "action" not in mine: c["action"] = accent
        if "link" not in mine:   # accent moved towards the text colour until it is readable as text
            for p in range(0, 101, 5):
                c["link"] = mix(accent, c["ink"], p)
                if min(contrast(c["link"], c["canvas"]), contrast(c["link"], c["raised"])) >= 4.5: break
    for fill, ink in FILLS.items():
        if ink not in mine and (fill in mine or (fill == "action" and accent)): c[ink] = ink_for(c[fill])
    dark = mode == "dark"
    d = {  # derived names; an explicit value of the same name wins
     "userBubble": c["action"], "agentBubble": c["raised"], "code": c["field"], "focus": c["link"], "working": c["link"],
     "handoff": c["attention"], "outline": mix(c["line"], c["muted"], 60), "raisedLow": mix(c["canvas"], c["panel"], 50),
     "raisedHigh": mix(c["raised"], c["ink"], 8), "bright": mix(c["raised"], c["ink"], 6),
     "actionTint": mix(c["canvas"], c["action"], 35 if dark else 12), "selected": mix(c["raised"], c["action"], 25),
     "linkTint": mix(c["canvas"], c["link"], 25), "dangerTint": mix(c["canvas"], c["danger"], 22)}
    for k, v in d.items(): c.setdefault(k, v)
    c["userBubbleInk"] = c.get("userBubbleInk") or (c["actionInk"] if c["userBubble"] == c["action"] else ink_for(c["userBubble"]))
    return dict(sorted(c.items()))

def warnings(c):
    pairs = [("ink", "canvas"), ("ink", "raised"), ("muted", "canvas"), ("link", "canvas"), ("actionInk", "action"),
             ("attentionInk", "attentionFill"), ("dangerInk", "danger")]
    return [f"{a}/{b}" for a, b in pairs if contrast(c[a], c[b]) < 4.5]

# ---------------------------------------------------------------- document
def merge(base, patch):  # RFC 7396: null removes, arrays replace whole
    if not isinstance(patch, dict): return copy.deepcopy(patch)
    out = copy.deepcopy(base) if isinstance(base, dict) else {}
    for k, v in patch.items():
        if v is None: out.pop(k, None)
        else: out[k] = merge(out.get(k), v)
    return out
def tidy(doc):  # a stored document holds no nulls and no empty objects
    if not isinstance(doc, dict): return doc
    out = {k: tidy(v) for k, v in doc.items() if v is not None}
    return {k: v for k, v in out.items() if v != {}}

TILE = {"needs", "running", "agents", "threads", "tasks", "usage", "note", "action", "list"}
RULES = {  # path ("*" = any key) -> rule. int values are clamped; every other bad value falls back to recommended.
 "detail": ["enum", "simple", "pro"], "theme": ["enum", "system", "light", "dark"], "accent": ["color"],
 "colors.*.*": ["color"], "type.family": ["text", 80], "type.title": ["text", 80], "type.mono": ["text", 80],
 "type.size": ["int", 80, 160], "type.line": ["int", 120, 200], "type.weight": ["enum", "normal", "medium", "bold"],
 "shape.radius": ["int", 0, 28], "shape.density": ["enum", "compact", "comfortable", "roomy"],
 "shape.border": ["enum", "none", "thin", "strong"], "shape.bubbles": ["enum", "bubble", "plain", "lines"],
 "motion": ["enum", "system", "full", "reduced", "off"], "mascot": ["bool"],
 "agents.*.name": ["text", 60], "agents.*.color": ["color"], "agents.*.icon": ["text", 80], "agents.*.pinned": ["bool"],
 "agents.*.hidden": ["bool"], "agents.*.group": ["text", 60], "agentOrder": ["ids"], "words.*": ["text", 200],
 "home.tiles": ["tiles"], "pages": ["pages"], "actions": ["actions"],
 "tabs.order": ["ids"], "tabs.hidden": ["ids"], "tabs.start": ["text", 80],
 "thread.width": ["enum", "narrow", "comfortable", "full"], "thread.activity": ["enum", "inline", "panel", "both", "off"],
 "thread.show.*": ["bool"], "thread.clock": ["enum", "auto", "12", "24"],
 "composer.order": ["ids"], "composer.hidden": ["ids"], "composer.enter.wide": ["enum", "send", "newline"],
 "composer.enter.narrow": ["enum", "send", "newline"],
 "notify.lock": ["enum", "count", "title", "full"], "notify.kinds.*.sound": ["text", 80], "notify.kinds.*.vibrate": ["bool"],
 "notify.quiet.from": ["time"], "notify.quiet.to": ["time"],
 "wide.scale": ["int", 70, 160], "wide.rail": ["enum", "left", "right", "top"],
 "wide.tabs.order": ["ids"], "wide.tabs.hidden": ["ids"], "wide.tabs.start": ["text", 80],
 "wide.list.side": ["enum", "left", "right"], "wide.list.width": ["int", 200, 480], "wide.list.open": ["enum", "auto", "open", "closed"],
 "wide.inspector.side": ["enum", "left", "right"], "wide.inspector.width": ["int", 220, 560], "wide.inspector.open": ["enum", "auto", "open", "closed"],
 "wide.inspector.order": ["ids"], "wide.inspector.hidden": ["ids"],
 "wide.sideChat.side": ["enum", "left", "right"], "wide.sideChat.width": ["int", 280, 720], "wide.sideChat.open": ["enum", "auto", "open", "closed"],
 "wide.keys.*": ["key"], "narrow.tabs.order": ["ids"], "narrow.tabs.hidden": ["ids"], "narrow.tabs.start": ["text", 80],
 "narrow.bar": ["enum", "bottom", "top"], "narrow.hand": ["enum", "auto", "left", "right"],
 "narrow.swipe.left": ["text", 80], "narrow.swipe.right": ["text", 80], "narrow.quick": ["ids"],
 "narrow.haptics": ["enum", "system", "off"], "narrow.dynamic": ["enum", "off", "surfaces", "all"],
 "css": ["text", 32768]}
KEY = re.compile(r"^((Ctrl|Alt|Shift|Meta)\+)*([A-Za-z0-9]|F[1-9]|F1[0-2]|Space|Enter|Escape|Tab|Up|Down|Left|Right|[,./;'\[\]\\`=-])$")
def key_ok(v):
    if v == "": return True
    mods = set(v.split("+")[:-1]); last = v.split("+")[-1]
    return bool(KEY.match(v)) and v != "Ctrl+Alt+0" and (bool(mods & {"Ctrl", "Alt", "Meta"}) or bool(re.match(r"F\d+$", last)))
def rule_for(path):
    if path in RULES: return RULES[path]
    parts = path.split(".")
    for pat, rule in RULES.items():
        p = pat.split(".")
        if len(p) == len(parts) and all(a in ("*", b) for a, b in zip(p, parts)): return rule
def is_group(path):  # a rule lives somewhere below this path; "*" in a rule matches any name
    parts = path.split(".")
    return any(len(p) > len(parts) and all(a in ("*", b) for a, b in zip(p, parts)) for p in (r.split(".") for r in RULES))

def check(rule, v):  # -> (ok, value)
    k = rule[0]
    if k == "enum": return v in rule[1:] and isinstance(v, str), v
    if k == "bool": return isinstance(v, bool), v
    if k == "int":
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v): return False, v
        return True, max(rule[1], min(rule[2], int(v)))
    if k == "color": return isinstance(v, str) and bool(re.fullmatch(r"#[0-9a-fA-F]{6}", v)), v.lower() if isinstance(v, str) else v
    if k == "text": return isinstance(v, str) and len(v) <= rule[1], v
    if k == "time": return isinstance(v, str) and bool(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v)), v
    if k == "key": return isinstance(v, str) and key_ok(v), v
    if k == "ids": return isinstance(v, list) and all(isinstance(x, str) and 0 < len(x) <= 80 for x in v), v
    if k in ("tiles", "actions", "pages"): return isinstance(v, list) and all(isinstance(x, dict) and isinstance(x.get("id"), str) and x["id"] for x in v), v
    raise ValueError(k)
def clean(patch, path=""):
    """Drop bad leaves, clamp numbers, keep unknown keys. Returns (clean patch, problem paths)."""
    if path and rule_for(path):
        ok, v = check(rule_for(path), patch); return (v, []) if ok else (None, [path])
    if not isinstance(patch, dict):
        return (None, [path]) if is_group(path) else (patch, [])
    out, bad = {}, []
    for k, v in patch.items():
        if k == "devices" and not path: continue
        c, b = clean(v, f"{path}.{k}" if path else k); bad += b
        if c is not None: out[k] = c
    return out, bad

def order(catalog_ids, setting):
    """The person's order first, then everything they never placed, in recommended order. Unknown ids are skipped when drawing."""
    hidden = set(setting.get("hidden", [])); placed = [i for i in setting.get("order", []) if i in catalog_ids or i.startswith(("action:", "page:"))]
    out = [i for n, i in enumerate(placed) if i not in placed[:n]]
    return [i for i in out + [i for i in catalog_ids if i not in out] if i not in hidden]
def tabs(look, patch, width):
    ids = [t["id"] for t in CATALOG["tabs"] if width in t["scope"]]
    s = merge(look["tabs"], look.get(width, {}).get("tabs", {}))
    if width == "wide":
        shown = order(ids, s); hidden = [i for i in ids if i not in shown]
        return {"bar": shown + (["more"] if hidden else []), "more": hidden, "start": s["start"] if s["start"] in shown + hidden else shown[0]}
    rest = order(ids, {"order": look["tabs"]["order"], "hidden": []})
    bar = [i for i in s["order"] if i in ids or i.startswith(("action:", "page:"))][:5]
    more = [i for i in rest if i not in bar]
    if more: bar = bar[:4] + ["more"]; more = [i for i in rest if i not in bar]
    return {"bar": bar, "more": more, "start": s["start"] if s["start"] in bar + more else bar[0]}

def resolve(patch, device=None):
    own = (patch.get("devices") or {}).get(device or "", {}).get("look") or {}
    p1, b1 = clean(patch); p2, b2 = clean(own); mine = merge(p1, p2)
    return merge(RECOMMENDED, mine), mine, b1 + [f"devices.{device}.look.{x}" for x in b2]

# ---------------------------------------------------------------- server rules
def leaves(p, at=()):
    if isinstance(p, dict) and p:
        for k, v in p.items(): yield from leaves(v, at + (k,))
    else: yield at, p
def get(d, path):
    for k in path:
        if not isinstance(d, dict) or k not in d: return None
        d = d[k]
    return d
def save(current, at_base, patch):
    """A write conflicts only if a value it touches changed since base and is not already what it wants."""
    for path, v in leaves(patch):
        if not path: continue
        now, was = get(current, path), get(at_base, path)
        if now != was and now != v: return {"conflict": ".".join(path)}
    return {"patch": tidy(merge(current, patch))}
def undo(current, before, after):
    """Put back what one revision changed, where it still holds what that revision wrote. Later edits stay."""
    paths = {p for d in (before, after) for p, _ in leaves(d)} - {()}
    out = copy.deepcopy(current)
    for path in sorted(paths):
        b, a = get(before, path), get(after, path)
        if a == b or isinstance(a, dict) or isinstance(b, dict) or get(current, path) != a: continue
        d = b
        for k in reversed(path): d = {k: d}
        out = merge(out, d)
    return tidy(out)

# ---------------------------------------------------------------- data
RECOMMENDED = {
 "v": 1, "detail": "simple", "theme": "system", "colors": RECOMMENDED_COLORS,
 "type": {"family": "bob", "title": "bob", "mono": "mono", "size": 100, "line": 150, "weight": "normal"},
 "shape": {"radius": 12, "density": "comfortable", "border": "thin", "bubbles": "bubble"}, "motion": "system", "mascot": True,
 "agents": {}, "agentOrder": [], "words": {},
 "home": {"tiles": [{"id": "needs", "kind": "needs", "size": "l"}, {"id": "running", "kind": "running", "size": "l"},
                     {"id": "agents", "kind": "agents", "size": "wide"}, {"id": "threads", "kind": "threads", "size": "l"}, {"id": "tasks", "kind": "tasks", "size": "l"}]},
 "pages": [], "actions": [],
 "tabs": {"order": [], "hidden": [], "start": "home"},
 "thread": {"width": "comfortable", "activity": "inline", "show": {"times": True, "model": True, "sources": False}, "clock": "auto"},
 "composer": {"order": [], "hidden": [], "enter": {"wide": "send", "narrow": "newline"}},
 "notify": {"lock": "count", "kinds": {k: {"sound": "default" if k in ("needs", "failed") else "silent", "vibrate": k == "needs"} for k in ("needs", "answer", "done", "failed", "digest")}},
 "wide": {"scale": 100, "rail": "left", "list": {"side": "left", "width": 280, "open": "auto"},
          "inspector": {"side": "right", "width": 320, "open": "auto", "order": [], "hidden": []},
          "sideChat": {"side": "right", "width": 420, "open": "auto"},
          "keys": {"palette": "Ctrl+K", "list": "Ctrl+B", "inspector": "Ctrl+Alt+B"}},
 "narrow": {"tabs": {"order": ["agents", "needs", "running"], "start": "agents"}, "bar": "bottom", "hand": "auto",
            "swipe": {"left": "archive", "right": "pin"}, "quick": [], "haptics": "system", "dynamic": "off"},
 "css": ""}
t = lambda i, word, scope, icon: {"id": i, "word": word, "scope": scope, "icon": icon}
CATALOG = {
 "v": 1, "rules": RULES,
 "tabs": [t("home", "Home", ["wide", "narrow"], "home"), t("agents", "Agents", ["wide", "narrow"], "chat"), t("needs", "Needs you", ["wide", "narrow"], "bell"),
          t("running", "Running", ["wide", "narrow"], "play"), t("workspace", "Workspace", ["wide"], "window"), t("tasks", "Tasks", ["wide", "narrow"], "check"),
          t("projects", "Projects", ["wide"], "folder"), t("memory", "Memory", ["wide", "narrow"], "memory"), t("library", "Library", ["wide"], "books"),
          t("local", "Local", ["wide"], "server"), t("settings", "Settings", ["wide", "narrow"], "gear")],
 "tiles": {k: {"word": w, "size": s} for k, w, s in [("needs", "Needs you", "l"), ("running", "Running", "l"), ("agents", "Agents", "wide"), ("threads", "Recent", "l"),
          ("tasks", "Today", "l"), ("usage", "Usage", "m"), ("note", "Note", "m"), ("action", "Button", "s"), ("list", "List", "l")]},
 "tile_sizes": {"columns": {"narrow": 2, "mid": 4, "wide": 6}, "s": [1, 1], "m": [2, 1], "l": [2, 2], "wide": ["full", 2]},
 "composer": ["add", "model", "asks", "effort"], "inspector": ["activity", "timers", "sessions", "pc", "routing", "audit"],
 "commands": ["palette", "list", "inspector", "needs", "settings", "newSession", "stop", "focusComposer"],
 "icons": ["home", "chat", "bell", "play", "window", "check", "folder", "memory", "books", "server", "gear", "bot", "tool", "search", "map", "shield", "star", "sun", "moon", "heart", "bolt", "book", "code", "cart", "calendar", "camera", "music", "plane", "leaf", "mascot"],
 "fonts": {"bob": "Barlow, titles in Barlow Semi Condensed", "system": "This device's own font", "serif": "Serif", "mono": "Monospace"},
 "notify": ["needs", "answer", "done", "failed", "digest"], "swipe": ["none", "archive", "pin", "unread"],
 "hooks": ["rail", "tab", "list", "agent", "thread", "message", "composer", "inspector", "side-chat", "tile", "page"],
 "words": {"composer.placeholder": "Message {agent}", "composer.send": "Send", "thread.new": "New session", "inspector.title": "Activity", "agents.title": "Agents",
           "agents.search": "Search agents and sessions", "agents.empty": "No agents yet", "needs.empty": "Nothing needs you", "running.empty": "Nothing is running",
           "home.greeting": "", **{f"tab.{i}": w for i, w in [("home", "Home"), ("agents", "Agents"), ("needs", "Needs you"), ("running", "Running"), ("workspace", "Workspace"),
           ("tasks", "Tasks"), ("projects", "Projects"), ("memory", "Memory"), ("library", "Library"), ("local", "Local"), ("settings", "Settings"), ("more", "More")]}},
 "honours": {}}

def fixtures():
    def r(name, patch, device=None):
        look, mine, bad = resolve(patch, device)
        c = {m: colors(look, mine, m) for m in ("dark", "light")}
        return {"name": name, "patch": patch, **({"device": device} if device else {}), "look": look, "problems": sorted(bad), "colors": c,
                "low_contrast": {m: warnings(c[m]) for m in c}, "tabs": {w: tabs(look, mine, w) for w in ("wide", "narrow")}}
    res = [r("nothing set", {}), r("make it purple", {"accent": "#7b3fe4"}), r("pale accent gets dark text", {"accent": "#C8DCCD"}),
     r("explicit colour beats accent", {"accent": "#7b3fe4", "colors": {"dark": {"action": "#222222"}}}),
     r("own fill picks a readable ink", {"colors": {"light": {"attentionFill": "#ffe08a"}}}),
     r("one bad value does not break the rest", {"theme": "sepia", "accent": "red", "type": {"size": 999, "line": "wide"}, "shape": {"radius": 4}}),
     r("wrong type for a group", {"type": 5, "motion": "off"}),
     r("one value where a colour group belongs", {"colors": {"dark": "#000000", "light": 5}, "theme": "light"}),
     r("one value where an agent belongs", {"agents": {"builder": "Max", "scout": {"name": "Sam"}}}),
     r("unknown keys survive", {"future": {"a": [1, None]}, "wide": {"rail": "top", "glow": 3}}),
     r("moved one tab, new tabs still appear", {"tabs": {"order": ["tasks", "agents"]}}),
     r("hidden tabs go under More", {"tabs": {"hidden": ["library", "local"]}}),
     r("phone bar without More still reaches everything", {"narrow": {"tabs": {"order": ["agents", "tasks", "memory", "running", "home", "settings"]}}}),
     r("everything hidden", {"tabs": {"hidden": ["needs", "settings"]}, "narrow": {"tabs": {"order": ["agents"]}}}),
     r("buttons and pages as tabs", {"tabs": {"order": ["page:kids", "home", "action:day"]}, "pages": [{"id": "kids", "title": "Kids", "tiles": []}], "actions": [{"id": "day", "label": "My day", "agent": "assistant", "text": "Summarise my day"}]}),
     r("this device only", {"theme": "dark", "devices": {"laptop": {"label": "Laptop", "look": {"wide": {"scale": 90}, "shape": {"density": "compact"}}}}}, "laptop"),
     r("keys", {"wide": {"keys": {"palette": "Ctrl+Alt+0", "list": "b", "inspector": "", "needs": "F8", "tab.agents": "Ctrl+1"}}})]
    base = {"accent": "#7b3fe4", "home": {"tiles": [{"id": "needs", "kind": "needs", "size": "l"}]}}
    now = merge(base, {"theme": "dark", "home": {"tiles": [{"id": "agents", "kind": "agents", "size": "wide"}]}})
    s = lambda n, c, b, p: {"name": n, "current": c, "at_base": b, "patch": p, "result": save(c, b, p)}
    saves = [s("different settings never conflict", now, base, {"accent": "#0c6c90"}), s("same setting conflicts", now, base, {"home": {"tiles": []}}),
     s("repeating a save succeeds", now, base, {"theme": "dark"}), s("null goes back to recommended", now, now, {"accent": None, "home": None})]
    before, after = {"theme": "dark"}, {"theme": "light", "accent": "#7b3fe4"}
    u = lambda n, c: {"name": n, "current": c, "before": before, "after": after, "result": undo(c, before, after)}
    undos = [u("plain undo", after), u("later edits stay", {"theme": "light", "accent": "#0c6c90", "shape": {"radius": 2}})]
    return {"mix": [[a, b, p, mix(a, b, p)] for a, b, p in [("#000000", "#ffffff", 50), ("#121517", "#0c6c90", 35), ("#2d3539", "#a9b4b8", 60)]],
            "ink_for": [[c, ink_for(c)] for c in ("#0c6c90", "#c8dccd", "#777777", "#c4540f")], "resolve": res, "save": saves, "undo": undos}

if __name__ == "__main__":
    for n, d in (("recommended", RECOMMENDED), ("catalog", CATALOG), ("fixtures", fixtures())):
        (HERE / f"{n}.json").write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n")
