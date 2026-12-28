#!/usr/bin/env python3
"""Checks that the look contract holds together. Run: python3 -B test_ref.py"""
import copy, json, pathlib, random, re, sys, unittest
HERE = pathlib.Path(__file__).parent; sys.path.insert(0, str(HERE))
import ref as new, ref_v1 as old

CHANGED = {("narrow", "tabs", "order"), ("narrow", "tabs", "start"), ("home", "tiles"), ("tabs", "hidden")}          # our own values that are different now
NOT_SET = {"accent", "css", "wide.tabs.order", "wide.tabs.hidden", "wide.tabs.start", "narrow.tabs.hidden", "notify.quiet.from", "notify.quiet.to", "wide.type.size", "narrow.type.size"}
NO_SETTING = {"thread.show.*", "words.*.*", "narrow.words.*.*"}      # rules that only check what another setting already offers
added = {p: r for p, r in new.RULES.items() if p not in old.RULES and p != "words.*.*"}   # the first version drew those words already
rnd = random.Random(20261227)
known_old = lambda doc: new.known(doc, rule=old.rule_for)
def colour(): return "#%06x" % rnd.randrange(1 << 24)

def value(rule, good=True):
    k = rule[0]
    if not good: return rnd.choice([None, 5, "nonsense?", True, [], {}, [1], -3, 9999, "#12", {"a": 1}, 1.5])
    if k == "enum": return rnd.choice(rule[1:])
    if k == "bool": return rnd.random() < .5
    if k == "int": return rnd.randint(rule[1] - 5, rule[2] + 5)
    if k == "color": return colour()
    if k == "text": return rnd.choice(["bob", "agents", "Builder", ""])[:rule[1]]
    if k == "time": return "22:30"
    if k == "key": return rnd.choice(["Ctrl+J", "", "F9"])
    if k == "ids": return rnd.sample(["agents", "needs", "settings", "tasks", "running", "model", "page:kids", "action:day", "nope", "library", "home", "board"], rnd.randint(0, 6))
    return [{"id": "kids", "title": "Kids", "tiles": [], "label": "x", "kind": "note", "size": "m", **({"hidden": True} if rnd.random() < .3 else {})}]
def document(rules, bad=.0):
    doc = {}
    for path in rnd.sample(list(rules), rnd.randint(0, min(14, len(rules)))):
        keys = [rnd.choice({"colors": ["dark", "light"]}.get(path.split(".")[0], ["builder", "needs", "times"])) if k == "*" else k for k in path.split(".")]
        if path.endswith("words.*.*"): keys[-2:] = ["tab.tasks"]
        if path == "colors.*.*": keys[2] = rnd.choice(list(old.colors(old.RECOMMENDED, {}, "dark")))
        v = value(rules[path], rnd.random() >= bad)
        at = doc
        for k in keys[:-1]:
            if not isinstance(at.get(k), dict): at[k] = {}
            at = at[k]
        at[keys[-1]] = v
    return doc

class Look(unittest.TestCase):
    def test_files_are_what_ref_writes(self):
        for name, data in (("recommended", new.RECOMMENDED), ("catalog", new.CATALOG), ("fixtures", new.fixtures())):
            
            text = (HERE / f"{name}.json").read_text(encoding="utf-8"); self.assertEqual(text, json.dumps(data, indent=1, ensure_ascii=False) + "\n", name); self.assertEqual(json.loads(text), data)

    def test_first_version_still_holds(self):
        for path, rule in old.RULES.items(): self.assertEqual(new.RULES[path], rule, path)
        self.assertEqual({r[0] for r in new.RULES.values()}, {r[0] for r in old.RULES.values()})     # no new kinds: check() and clean() are unchanged
        for path, v in old.leaves(old.RECOMMENDED):
            if path not in CHANGED and path != ("agents",): self.assertEqual(new.get(new.RECOMMENDED, path), v, path)
        for key in ("tiles", "tile_sizes", "composer", "inspector", "commands", "fonts", "notify", "swipe"): self.assertEqual(new.CATALOG[key], old.CATALOG[key])
        for key in ("icons", "hooks"): self.assertEqual(new.CATALOG[key][:len(old.CATALOG[key])], old.CATALOG[key])
        self.assertLessEqual(old.CATALOG["words"].items(), new.CATALOG["words"].items())
        tabs = {t["id"]: t for t in new.CATALOG["tabs"]}
        for t in old.CATALOG["tabs"]:
            self.assertLessEqual(set(t["scope"]), set(tabs[t["id"]]["scope"]))
            self.assertEqual({k: v for k, v in t.items() if k != "scope"}, {k: tabs[t["id"]][k] for k in ("id", "word", "icon")})
        self.assertEqual((new.RECOMMENDED["v"], new.CATALOG["v"]), (1, 1))

    def test_old_looks_in_the_new_rules(self):
        patches = [f["patch"] for f in old.fixtures()["resolve"]] + [document(old.RULES, bad) for bad in (0, .3) for _ in range(2000)]
        for patch in patches:
            for device in (None, "laptop"):
                a, mine, bad = old.resolve(patch, device); b, mine2, bad2 = new.resolve(patch, device)
                self.assertEqual((mine, bad), (mine2, bad2), patch)
                for path, v in old.leaves(mine):
                    if path and v != {}: self.assertEqual(new.get(b, path), v, path)
                for mode in ("dark", "light"):
                    x, y = old.colors(a, mine, mode), new.colors(b, mine, mode)
                    may = {"outline", "userBubble", "userBubbleInk", "actionTint", "attention", "good", "warning", "danger", "link", "attentionTint", "dangerInk", "dangerTint", "linkTint", "focus", "working", "handoff"}
                    self.assertEqual({k: v for k, v in x.items() if k not in may}, {k: y[k] for k in x if k not in may}, patch)
                    for k in may & set(((mine.get("colors") or {}).get(mode) or {})): self.assertEqual(x[k], y[k])
                    for k in ("attention", "good", "warning", "danger", "link"):       # ours only move when they could not be read
                        if min(old.contrast(x[k], x[g]) for g in ("canvas", "panel", "raised")) >= 4.5: self.assertEqual(x[k], y[k])
                    if new.ink_for(x["canvas"]) == new.W and min(old.contrast(x["outline"], x[k]) for k in ("canvas", "panel", "raised")) >= 3: self.assertEqual(x["outline"], y["outline"])
                style = (mine.get("shape") or {}).get("bubbles")
                if style: self.assertEqual(new.messages(b, mine), {"you": "bubble" if style == "bubble" else "plain", "agent": "bubble" if style == "bubble" else "plain", "lines": style == "lines"})
                for width in ("wide", "narrow"):
                    view = new.for_width(patch, width, device)
                    if "radius" in (mine.get("shape") or {}): self.assertEqual(view["shape"]["radius"], a["shape"]["radius"])
                    for id, w in (mine.get("words") or {}).items():
                        if isinstance(w, str) and w.strip(): self.assertEqual(new.word(patch, width, id, device), w)
                if "order" in (new.get(mine, ("narrow", "tabs")) or {}):       # the tabs a person placed on the phone stay in place
                    was = [i for n, i in enumerate(old.tabs(a, mine, "narrow")["bar"]) if i != "more"]; now = new.tabs(b, mine, "narrow")["bar"]
                    hide = (new.get(mine, ("narrow", "tabs", "hidden")) or []) + [i for i in was if ":" in i and i not in new.made(b)]
                    self.assertEqual([i for n, i in enumerate(was) if i not in hide and i not in was[:n]], [i for i in now if i in was and i != "more"], patch)

    def test_new_looks_in_the_old_rules(self):
        cases = [new.NEW] + [document(new.RULES) for _ in range(3000)]
        for patch in cases:
            patch = {k: v for k, v in patch.items()}
            look, mine, bad = old.resolve(patch); part = known_old(patch); plain, only, _ = old.resolve(part)
            self.assertEqual(bad, [], patch)
            self.assertEqual(known_old(look), known_old(plain))
            for width in ("wide", "narrow"): self.assertEqual(old.tabs(look, mine, width), old.tabs(plain, only, width))
            for mode in ("dark", "light"): self.assertEqual(old.colors(look, mine, mode), old.colors(plain, only, mode))
            self.assertEqual(old.save(patch, patch, {"theme": "light"})["patch"], old.tidy(old.merge(patch, {"theme": "light"})))   # nothing is lost when an old app saves

    def test_every_setting_can_be_offered(self):
        c = new.CATALOG
        self.assertEqual(set(new.RULES) - set(new.SETTINGS), NO_SETTING)
        for path, s in new.SETTINGS.items():
            rule = new.rule_for(path); self.assertTrue(rule, path); self.assertIn(s["group"], c["groups"])
            for field, most in (("label", 40), ("help", 120)):
                self.assertTrue(0 < len(s[field]) <= most, (path, field, len(s[field]))); self.assertTrue(s[field].isascii(), path)
            self.assertTrue(s["help"].endswith("."), path); self.assertFalse(s["label"].endswith("."), path)
            self.assertEqual(rule[0] == "enum", "choices" in s, path)
            if "choices" in s: self.assertEqual(rule[1:], list(s["choices"]), path)
            self.assertEqual(path.count("*"), len(s.get("keys", [])), path); self.assertTrue(len(s.get("unset", "")) <= 40, path)
            if rule[0] == "int": self.assertIn("unit", s, path)
            for name in [s.get("from"), *s.get("keys", [])]: self.assertTrue(name in (None, "agents") or name in c, (path, name))
            if rule[0] == "ids" and path != "narrow.quick": self.assertIn("from", s, path)
        labels = [s["label"] for s in new.SETTINGS.values()]; self.assertEqual(len(labels), len(set(labels)))
        for key, names in c["labels"].items(): self.assertEqual(sorted(names), sorted(c[key]))
        for key in ("board", "markup"): self.assertTrue(all(f"{key}.{i}" in c["words"] for i in c[key]))
        self.assertEqual(set(c["colors"]), set(new.colors(new.RECOMMENDED, {}, "dark")))
        self.assertTrue(all(f"tab.{t['id']}" in c["words"] for t in c["tabs"])); self.assertLessEqual(set(c["narrow_words"]), set(c["words"]))
        self.assertTrue(all(i in c["icons"] for t in c["tabs"] for i in (t["icon"], t.get("narrow_icon", t["icon"]))))

    def test_recommended_follows_its_own_rules(self):
        self.assertEqual(new.clean(new.RECOMMENDED), ({k: v for k, v in new.RECOMMENDED.items()}, []))
        for path in new.RULES:
            if "*" not in path and path not in NOT_SET: self.assertIsNotNone(new.get(new.RECOMMENDED, path.split(".")), path)
        for mode in ("dark", "light"): self.assertEqual(new.warnings(new.colors(new.RECOMMENDED, {}, mode)), [])

    def test_the_example_with_everything_has_everything(self):
        used = [".".join(p) for p, _ in new.leaves(new.NEW)]
        for path in added: self.assertTrue(any(len(p.split(".")) == len(path.split(".")) and all(a in ("*", b) for a, b in zip(path.split("."), p.split("."))) for p in used), path)
        self.assertEqual(new.resolve(new.NEW)[2], [])

    def test_honours(self):
        h = new.CATALOG["honours"]; self.assertEqual(set(h.values()), {False})
        drawn = ("shape.disc", "shape.scrimOpacity.", "agents.*.letters", "thread.replies", "thread.names", "thread.steps.", "composer.layout.", "wide.type.", "narrow.type.",
                 "narrow.shape.radius", "narrow.words.", "narrow.more.", "narrow.composer.", "composer.suggest.", "composer.accept.", "narrow.dock.show", "today.", "board.columns.")  # what the PC or the phone draws
        for path in added:
            if path == "narrow.dock.agents.*": continue
            if ".suggest" in path and path.startswith("colors") or ".faint" in path or ".own" in path or ".scrim" in path: continue
            self.assertIs(new.rule_for(path, h), None if path.startswith(drawn) else False, path)
        for n in new.NEW_COLORS: self.assertIs(new.rule_for(f"colors.dark.{n}", h), None if n in ("faint", "own", "scrim", "suggest") else False, n)
        self.assertEqual([new.rule_for(f"narrow.dock.agents.{t}", h) for t in ("agents", "tasks", "board", "library")], [None] * 4)
        self.assertIsNone(new.rule_for("colors.dark.canvas", h))
        self.assertEqual({p for p in old.RULES if new.rule_for(p, h) is False}, {"narrow.quick", "narrow.haptics"})

    def test_the_numbers_of_the_design(self):
        d, l = (new.colors(new.RECOMMENDED, {}, m) for m in ("dark", "light"))
        for name, a, b in (("outline", "#778185", "#757e83"), ("faint", "#8e979b", "#5f686c"), ("suggest", "#c8cfd1", "#343b3f"), ("userBubble", "#194555", "#0c6c90"), ("own", "#5094ad", "#0c6c90"), ("actionTint", "#103341", "#e2edf2"),
                           ("mark", "#d92d20", "#d92d20"), ("markInk", "#ffffff", "#ffffff"), ("markEdge", "#ffffff", "#ffffff"), ("highlight", "#ffd84d", "#ffd84d"), ("highlightInk", "#15191b", "#15191b"),
                           ("live", "#0a7067", "#0a7067"), ("liveInk", "#ffffff", "#ffffff"), ("fail", "#a32018", "#a32018")): self.assertEqual((d[name], l[name]), (a, b), name)
        self.assertEqual(new.RECOMMENDED["shape"]["scrimOpacity"], {"dark": 66, "light": 45})
        self.assertEqual([new.agent_shades(c, l)["bar"] for c in list(new.AGENT_COLORS.values())[:5]], ["#6b787e", "#736aba", "#8a6e23", "#b05a87", "#41834d"])
        phone = new.text({}, "narrow"); self.assertEqual([(s["size"], s["line"]) for s in phone["steps"].values()], [(12, 16), (13, 18), (15, 21), (19, 24)])
        self.assertEqual(new.for_width({}, "narrow")["shape"]["radius"], 9)
        self.assertEqual(new.tabs(new.RECOMMENDED, {}, "narrow"), {"bar": ["tasks", "board", "agents", "needs", "library"], "more": ["settings", "memory", "running", "home", "projects"], "start": "tasks"})

    def test_whatever_people_pick_can_be_read(self):
        for _ in range(4000):
            patch = {"colors": {m: {k: colour() for k in rnd.sample(["canvas", "raised", "line", "ink", "muted", "action", "mark", "live", "highlight", "fail"], 3)} for m in ("dark", "light")}, **({"accent": colour()} if rnd.random() < .5 else {})}
            look, mine, _ = new.resolve(patch)
            for m in ("dark", "light"):
                c, a = new.colors(look, mine, m), new.agent_shades(colour(), new.colors(look, mine, m))
                self.assertGreaterEqual(new.contrast(a["letters"], a["disc"]), 4.5); self.assertGreaterEqual(new.contrast(a["bar"], c["canvas"]), 4.5)
                self.assertGreaterEqual(new.contrast(c["outline"], c["canvas"]), 3)
                for ink, ground in (("faint", "canvas"), ("suggest", "panel"), ("own", "canvas"), ("attention", "canvas"), ("good", "canvas"), ("warning", "canvas"), ("danger", "canvas")): self.assertGreaterEqual(new.contrast(c[ink], c[ground]), 4.5)
                for ink, fill in (("userBubbleInk", "userBubble"), ("markInk", "mark"), ("liveInk", "live"), ("highlightInk", "highlight"), ("failInk", "fail")): self.assertGreaterEqual(new.contrast(c[ink], c[fill]), 4.5)

    def test_any_accent_and_any_page_with_matching_text(self):
        for n in range(3000):
            page = colour(); ink = new.ink_for(page); own = {"canvas": page, "field": page, "ink": ink, "panel": new.mix(page, ink, 4), "raised": new.mix(page, ink, 8), "line": new.mix(page, ink, 20), "muted": new.mix(ink, page, 10)}
            for patch in ({"accent": colour()}, {"colors": {"dark": own, "light": own}}):
                look, mine, _ = new.resolve(patch)
                for m in ("dark", "light"):
                    c = new.colors(look, mine, m); low = new.warnings(c)
                    if new.contrast(ink, own["raised"]) < 5.5: continue           # grey pages leave no room
                    self.assertEqual(low, [], patch)
                    for a, b in (("faint", "raised"), ("faint", "panel"), ("attention", "raised"), ("danger", "panel"), ("attention", "actionTint")): self.assertGreaterEqual(new.contrast(c[a], c[b]), 4.5, (patch, m, a, b))
                    self.assertGreaterEqual(new.contrast(c["outline"], c["raised"]), 3)

    def test_no_document_breaks_drawing_or_the_answers_to_an_agent(self):
        junk = lambda: rnd.choice([None, 5, "x", True, [], {}, [1], {"a": 1}, {"steps": 5}, {"steps": {"body": 400}}, {"look": [1]}, {"p": {"look": {"type": 5, "tabs": [1]}}}])
        for _ in range(500):
            patch = {**document(new.RULES, .5), **{k: junk() for k in rnd.sample([*new.RECOMMENDED, "devices", "future"], rnd.randint(0, 4))}}
            look, mine, _ = new.resolve(patch, "p")
            for width in ("wide", "narrow"):
                self.assertTrue(all(9 <= s["size"] <= 77 for s in new.text(patch, width, "p")["steps"].values()), patch)
                self.assertTrue(0 <= new.for_width(patch, width, "p")["shape"]["radius"] <= 28); new.word(patch, width, "tab.tasks", "p"); new.tabs(look, mine, width); new.box(look, mine, width)
            new.stages(look); new.tools(look); new.dock(look, "tasks"); new.messages(look, mine); new.agent_mark(look, "builder", "Builder"); new.hard_to_read(patch, "p")
            new.unknown(patch, look); new.changed({}, patch); new.overview(patch)
            for id in new.GROUPS: new.section(id, patch)

    def test_what_an_agent_reads_is_short(self):
        try: import tiktoken
        except ImportError: self.skipTest("needs tiktoken, run it with the server's Python")
        size = lambda answer: len(tiktoken.get_encoding("cl100k_base").encode_ordinary(str(answer)))
        for patch in ({}, new.NEW, new.OLD):
            self.assertLess(size(new.overview(patch)), 2400)                       # the server adds about 400
            self.assertEqual([size(new.section(id, patch)) < 2600 for id in new.GROUPS], [True] * len(new.GROUPS))
        seen = [n for id in new.GROUPS for n in new.section(id, {})["settings"]]; self.assertEqual(seen, list(new.SETTINGS))
        for example in ({"window": {"open": "open"}}, {"narrow": {"window": {"split": 30}}}): self.assertIn(30 if "narrow" in example else "open", [s["now"] for s in new.section("window", example)["settings"].values()])

    def test_the_pc_keeps_its_tabs_with_an_older_server(self):
        look, mine, _ = new.resolve({}); self.assertEqual(new.tabs(look, mine, "wide", ["library.list", "projects.list", "today"]), new.tabs(look, mine, "wide"))

    def test_nothing_gets_lost(self):
        data = sorted({x for t in new.CATALOG["tabs"] for x in t.get("data", [])})
        for _ in range(6000):
            look, mine, _ = new.resolve(document({p: r for p, r in new.RULES.items() if "tabs." in p or "more." in p or p in ("pages", "actions")}))
            for width in ("wide", "narrow"):
                for offers in (None, [], rnd.sample(data, 2)):
                    t = new.tabs(look, mine, width, offers); every = t["bar"] + t["more"]
                    self.assertTrue({"needs", "settings"} <= set(every)); self.assertEqual(len(every), len(set(every))); self.assertIn(t["start"], every); self.assertFalse(t["start"].startswith("action:") and t["start"] != (new.get(mine, (width, "tabs", "start")) or new.get(mine, ("tabs", "start"))))
                    if width == "narrow": self.assertLessEqual(len(t["bar"]), 5)
                    if offers == []: self.assertFalse({"tasks", "board", "library", "projects"} & set(every))
        look, mine, _ = new.resolve({}); self.assertEqual(new.tabs(look, mine, "narrow", [])["start"], "agents")

if __name__ == "__main__": unittest.main()
