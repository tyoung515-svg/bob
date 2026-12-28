#!/usr/bin/env python3
"""Reference implementation of the look contract. Running it rewrites recommended.json, catalog.json and
fixtures.json next to it. The PC app, the server and the phone app must all reproduce fixtures.json exactly.
ref_v1.py is the first frozen version, unchanged. It is only used to write down what an older app makes of a newer look."""
import copy, json, pathlib, re, sys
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
def until(color, to, on, least, start=0):
    """`color` with `start` percent of `to`, then 5 more at a time until it reads well enough on every colour in `on`.
    If nothing does, only the first one counts. If even that fails, black or white, whichever reads better there."""
    for grounds in (on, on[:1]):
        for p in range(start, 105, 5):
            c = mix(color, to, min(p, 100))
            if all(contrast(c, g) >= least for g in grounds): return c
    return ink_for(on[0])

# marks sit on any picture, so ours are the same in light and dark
MARKS = dict(mark="#d92d20", markInk=W, markEdge=W, highlight="#ffd84d", highlightInk="#15191b", live="#0a7067", liveInk=W, fail="#a32018", failInk=W)
RECOMMENDED_COLORS = {
 "dark": dict(canvas="#121517", panel="#191d20", raised="#23282b", field="#0e1113", line="#2d3539", ink="#eef1f0",
  muted="#a9b4b8", action="#0c6c90", actionInk=W, link="#4fd3c7", attention="#ffa269", attentionFill="#c4540f",
  attentionInk=W, attentionTint="#2a201a", good="#4fd3c7", warning="#e9cf95", danger="#ffb4a8", dangerInk="#2a1512", **MARKS),
 "light": dict(canvas=W, panel="#f1f5f6", raised="#e4ecee", field=W, line="#d3dadd", ink="#15191b", muted="#4d575c",
  action="#0c6c90", actionInk=W, link="#0a7067", attention="#a8430d", attentionFill="#c4540f", attentionInk=W,
  attentionTint="#fdeee4", good="#0a7067", warning="#7a5a00", danger="#a32018", dangerInk=W, **MARKS)}
FILLS = {"action": "actionInk", "attentionFill": "attentionInk", "danger": "dangerInk", "mark": "markInk",
         "highlight": "highlightInk", "live": "liveInk", "fail": "failInk"}

def colors(look, patch, mode):
    """Resolved named colours for one mode. `patch` = everything the person set (person + device), to know what is explicit."""
    c = dict(look["colors"][mode]); mine = (patch.get("colors") or {}).get(mode) or {}
    mine = {k: v for k, v in mine.items() if c.get(k) == v.lower()} if mine else {}
    accent = look.get("accent"); moved = {"action"} if accent else set()
    if accent:
        if "action" not in mine: c["action"] = accent
        if "link" not in mine:   # accent moved towards the text colour until it is readable as text
            for p in range(0, 101, 5):
                c["link"] = mix(accent, c["ink"], p)
                if min(contrast(c["link"], c["canvas"]), contrast(c["link"], c["raised"])) >= 4.5: break
    dark = ink_for(c["canvas"]) == W; grounds = [c["canvas"], c["panel"], c["raised"]]   # how dark the page is, not which mode it is for
    for name in ("attention", "good", "warning", "danger", *(() if accent else ("link",))):   # our words on a page colour of theirs
        ours = c[name]
        if name not in mine: c[name] = until(ours, c["ink"], grounds, 4.5)
        if c[name] != ours: moved.add(name)
    if "attentionTint" not in mine and min(contrast(c[x], c["attentionTint"]) for x in ("ink", "attention")) < 4.5: c["attentionTint"] = mix(c["canvas"], c["attention"], 10)
    for fill, ink in FILLS.items():
        if ink not in mine and (fill in mine or fill in moved): c[ink] = ink_for(c[fill])
    if "markEdge" not in mine: c["markEdge"] = c["markInk"]
    tints = [mix(c["canvas"], c["action"], p) for p in (*range(35 if dark else 12, 0, -5), 0)]   # less of a bright button colour, until the words on it can be read
    tint = next((t for t in tints if min(contrast(c[x], t) for x in ("muted", "attention")) >= 4.5), tints[0])
    d = {  # derived names; an explicit value of the same name wins
     "userBubble": mix(c["raised"], c["action"], 42) if dark else c["action"],
     "agentBubble": c["raised"], "code": c["field"], "focus": c["link"], "working": c["link"], "handoff": c["attention"],
     "outline": until(mix(c["line"], c["muted"], 60 if dark else 70), c["ink"], grounds, 3),
     "faint": until(mix(c["muted"], c["canvas"], 18 if dark else 10), c["ink"], grounds, 4.5),
     "suggest": until(mix(c["muted"], c["ink"], 45), c["ink"], [c["panel"]], 4.5), "own": until(c["action"], c["ink"], [c["canvas"]], 5),
     "scrim": mix(c["canvas"], B, 75) if dark else c["ink"], "raisedLow": mix(c["canvas"], c["panel"], 50),
     "raisedHigh": mix(c["raised"], c["ink"], 8), "bright": mix(c["raised"], c["ink"], 6),
     "actionTint": tint, "selected": mix(c["raised"], c["action"], 25),
     "linkTint": mix(c["canvas"], c["link"], 25), "dangerTint": mix(c["canvas"], c["danger"], 22)}
    for k, v in d.items(): c.setdefault(k, v)
    c["userBubbleInk"] = c.get("userBubbleInk") or (c["actionInk"] if c["userBubble"] == c["action"] else ink_for(c["userBubble"]))
    return dict(sorted(c.items()))

def warnings(c):
    """What is hard to read: 4.5:1 for text, 3:1 for edges, dots and bars."""
    words = ["ink/canvas", "ink/raised", "muted/canvas", "link/canvas", "actionInk/action", "attentionInk/attentionFill", "dangerInk/danger",
             "ink/panel", "faint/canvas", "suggest/panel", "attention/canvas", "good/canvas", "warning/canvas", "danger/canvas", "ink/attentionTint", "muted/actionTint",
             "userBubbleInk/userBubble", "markInk/mark", "highlightInk/highlight", "liveInk/live", "failInk/fail"]
    return [x for least, pairs in ((4.5, words), (3, ["outline/canvas", "own/canvas"])) for x in pairs if contrast(*(c[n] for n in x.split("/"))) < least]
def hard_to_read(patch, device=None):
    """The same in words, for the agent that made the change."""
    look, mine, _ = resolve(patch, device); name = lambda n: CATALOG["colors"][n]["label"]
    return [f"{mode}: {name(a)} on {name(b)}" for mode in ("dark", "light") for a, b in (x.split("/") for x in warnings(colors(look, mine, mode)))]

# ---------------------------------------------------------------- agents
AGENT_COLORS = {"assistant": "#8fa0a8", "planner": "#9085e9", "builder": "#b8932f", "writer": "#cf6a9f", "scout": "#4c9a5b",
                "fixer": "#a9795b", "orchestrator": "#8a9a3a"}   # these two come with the server and would otherwise get the Planner's colour
AGENT_PICK = [AGENT_COLORS[a] for a in ("writer", "assistant", "scout", "builder", "planner")]
def agent_color(look, id):
    """The stored colour. An agent without one gets one of ours, the same on every device. A chat without an agent is the Assistant's."""
    mine = ((look.get("agents") or {}).get(id or "assistant") or {}).get("color")
    if mine: return mine
    n = 7
    for ch in id or "assistant": n = (n * 31 + ord(ch)) % 360
    return AGENT_PICK[n % len(AGENT_PICK)]
def agent_shades(color, c):
    """What is drawn from one agent colour. `c` = colors(...). The letters and bars can always be read."""
    dark = ink_for(c["canvas"]) == W; to = W if dark else B; disc = mix(color, c["canvas"], 55) if dark else mix(color, W, 66)
    return {"disc": disc, "letters": until(color, to, [disc], 4.5, 62 if dark else 58), "bar": until(color, to, [c["canvas"]], 4.5)}
def initials(name):
    words = "".join(ch if ch.isalnum() else " " for ch in name).split()
    if not words: return "?"
    return (words[0][:2] if len(words) == 1 else words[0][0] + words[1][0]).upper()
def agent_mark(look, id, name):
    """What stands on the disc: the icon the person chose if we have it, or their letters, or the first letters of the name."""
    a = (look.get("agents") or {}).get(id or "assistant") or {}
    if a.get("icon") in CATALOG["icons"]: return {"icon": a["icon"]}
    text = (a.get("letters") or "").strip() or initials(a.get("name") or name)
    return {"letters": text[:1] if look["shape"]["disc"] == "one" else text}

# ---------------------------------------------------------------- what a look may hold
RULES, SETTINGS, GROUPS = {}, {}, {}
def group(id, label): GROUPS[id] = label
def add(path, rule, label, help, choices="", **more):
    """One setting: its rule, its name and its help line. `rule` None means a "*" rule already covers it.
    more: unit; from = the catalog list its values come from; keys = the lists its "*" stand for; only = pc or phone;
    unset = the choice shown while the person has none. Choosing it writes null."""
    named = dict(x.split("=", 1) for x in choices.split("|")) if choices else {}
    if rule == "enum": rule = ["enum", *named]
    if rule: RULES[path] = rule if isinstance(rule, list) else [rule]
    SETTINGS[path] = {"group": list(GROUPS)[-1], "label": label, "help": help, **({"choices": named} if named else {}), **{k.rstrip("_"): v for k, v in more.items()}}
OPEN = "auto=When there is room|open=Open|closed=Closed"
SIDES = "left=Left|right=Right"

group("look", "Look and feel")
add("detail", "enum", "Detail", "Simple hides technical information. Pro shows it.", "simple=Simple|pro=Pro")
add("theme", "enum", "Theme", "Light, dark, or the same as this device.", "system=Same as this device|light=Light|dark=Dark")
add("accent", "color", "Accent colour", "One colour for buttons, links and your messages. Text on it stays readable.")
add("shape.radius", ["int", 0, 28], "Rounded corners", "0 is square. The phone uses this too, unless it has its own.", unit="px")
add("narrow.shape.radius", ["int", 0, 28], "Rounded corners on the phone", "Only for phones and small windows.", unit="px")
add("shape.density", "enum", "Spacing", "How much room there is between things.", "compact=Compact|comfortable=Comfortable|roomy=Roomy")
add("shape.border", "enum", "Borders", "How strong the lines around cards and boxes are.", "none=None|thin=Thin|strong=Strong")
add("shape.disc", "enum", "Letters for each agent", "How many letters stand on an agent's disc.", "two=Two letters|one=One letter")
add("shape.scrimOpacity.dark", ["int", 0, 90], "Dimming in dark", "How much the page behind an open sheet darkens. 0 is not at all.", unit="percent")
add("shape.scrimOpacity.light", ["int", 0, 90], "Dimming in light", "How much the page behind an open sheet darkens. 0 is not at all.", unit="percent")
add("motion", "enum", "Motion", "How much things move on the screen.", "system=Same as this device|full=Full|reduced=Less|off=None")
add("mascot", "bool", "Show Bob's mascot", "The small robot at the top.")
add("wide.scale", ["int", 70, 160], "Interface size", "Makes everything larger or smaller in a wide window.", unit="percent")

group("colors", "Colours")
add("colors.*.*", "color", "Single colours", "Any named colour, for light and dark apart. Colours you leave alone follow the others.", keys=["modes", "colors"])

group("text", "Text")
add("type.size", ["int", 80, 160], "Text size", "On the phone this comes on top of the phone's own text size.", unit="percent")
add("wide.type.size", ["int", 80, 160], "Text size, PC", "Only for wide windows. It replaces the shared text size there.", unit="percent")
add("narrow.type.size", ["int", 80, 160], "Text size, phone", "Only for phones and small windows. It replaces the shared text size there.", unit="percent")
add("type.line", ["int", 120, 200], "Line spacing", "150 is recommended.", unit="percent")
add("type.weight", "enum", "Text weight", "How heavy normal text is.", "normal=Normal|medium=Medium|bold=Bold")
for path, label in (("family", "Text font"), ("title", "Title font"), ("mono", "Code font")):
    add("type." + path, ["text", 80], label, "One of ours, or the name of a font installed on this device.", from_="fonts")
STEPS = {"tiny": "Times and small labels", "small": "Second lines", "body": "Messages and names", "title": "Titles", "large": "Page titles", "huge": "The largest text"}
for step, label in STEPS.items():
    add("wide.type.steps." + step, ["int", 12, 48], label + ", PC", "Size in a wide window, before the text size setting.", unit="px")
    if step not in ("large", "huge"):
        add("narrow.type.steps." + step, ["int", 12, 48], label + ", phone", "Size on phones and in small windows, before the text size setting.", unit="px")

group("messages", "Messages")
add("shape.bubbles", "enum", "Message style", "For the whole chat. Agents' replies follow it, unless they have their own style below.", "bubble=Bubbles|plain=Plain text|lines=Plain text with lines between", unset="Yours in bubbles, replies plain")
add("thread.replies", "enum", "Agents' replies", "Bubbles, plain text across the page, or plain text packed closer together.", "bubble=Bubbles|plain=Plain text|compact=Compact", unset="Like the message style")
add("thread.names", "enum", "Names on messages", "Who wrote each message.", "auto=Only with several agents|always=Always|never=Never")
add("thread.width", "enum", "Message width", "How wide messages may get.", "narrow=Narrow|comfortable=Comfortable|full=Full")
add("thread.activity", "enum", "Where steps are shown", "The steps an agent takes while it works.", "inline=In the chat|panel=In the activity panel|both=In both|off=Not at all")
add("thread.steps.done", "enum", "Steps after a reply", "One line you can open, or every step.", "folded=One line|open=Every step")
add("thread.steps.working", ["int", 0, 20], "Steps while working", "How many of the newest steps show during a reply. 0 shows only the count.", unit="steps")
add("thread.steps.times", "bool", "How long each step took", "Shown at the end of the step.")
RULES["thread.show.*"] = ["bool"]
add("thread.show.times", None, "Show times", "When each message was sent.")
add("thread.show.model", None, "Show the model", "Which model wrote the reply.")
add("thread.show.sources", None, "Show where messages came from", "For example the phone or Telegram.")
add("thread.clock", "enum", "Clock", "How times are written.", "auto=Same as this device|12=12-hour|24=24-hour")

group("box", "Message box")
add("composer.layout.wide", "enum", "Message box, PC", "Where the buttons around your text are.", "inside=Buttons in the box|below=Buttons under the box|line=All on one line")
add("composer.layout.narrow", "enum", "Message box, phone", "Where the buttons around your text are.", "inside=Buttons in the box|below=Buttons under the box|line=All on one line")
add("composer.order", "ids", "Buttons by the message box", "In this order. Buttons you place here are on the phone too.", from_="composer")
add("composer.hidden", "ids", "Buttons kept behind More", "They leave the message box and stay under More.", from_="composer")
add("narrow.composer.order", "ids", "Buttons by the message box, phone", "Empty uses the shared order.", from_="composer")
add("narrow.composer.hidden", "ids", "Buttons kept behind the plus, phone", "They leave the message box and stay behind the plus, together with the ones hidden everywhere.", from_="composer")
add("composer.enter.wide", "enum", "Enter key, PC", "What Enter does while you type.", "send=Send the message|newline=Start a new line")
add("composer.enter.narrow", "enum", "Enter key, phone", "What Enter does while you type.", "send=Send the message|newline=Start a new line")
add("composer.suggest.show", "bool", "Suggested replies", "Bob offers one likely answer in the empty message box. Off also stops Bob from writing them.")
add("composer.accept.wide", "enum", "Sending a suggestion, PC", "How you send a suggested reply as it is.", "enter=Enter or Send|button=Only Send")
add("composer.accept.narrow", "enum", "Sending a suggestion, phone", "How you send a suggested reply as it is.", "enter=Enter on a keyboard, or Send|button=Only Send")

group("tabs", "Tabs")
TAB = dict(from_="tabs")
add("tabs.order", "ids", "Tab order", "Tabs you leave out follow in our order. The phone's tabs are sorted by it too, until it has its own.", **TAB)
add("tabs.hidden", "ids", "Tabs kept under More", "They leave the bar. Links and search still open them.", **TAB)
add("tabs.start", ["text", 80], "Bob opens on", "The first screen. The phone follows when that screen is on its bar.", **TAB)
add("wide.tabs.order", "ids", "Tab order, PC", "Only for wide windows.", **TAB)
add("wide.tabs.hidden", "ids", "Tabs kept under More, PC", "Only for wide windows.", **TAB)
add("wide.tabs.start", ["text", 80], "Bob opens on, PC", "Only for wide windows.", **TAB)
add("narrow.tabs.order", "ids", "Tabs on the phone", "Up to five, in this order. The rest is under the three dots.", **TAB)
add("narrow.tabs.hidden", "ids", "Tabs kept off the phone's bar", "They stay under the three dots.", **TAB)
add("narrow.tabs.start", ["text", 80], "Bob opens on, phone", "If that screen is not there yet, the next tab opens.", **TAB)
add("narrow.more.place", "enum", "Other screens on the phone", "Where the screens go that are not on the bar.", "menu=Under the three dots|tab=A More tab")
add("narrow.more.order", "ids", "Order of the other screens", "The first ones in that list. The rest follows.", **TAB)
add("narrow.bar", "enum", "Tab bar on the phone", "Where the tabs are.", "bottom=Bottom|top=Top")
add("narrow.dock.show", "bool", "Message bar above the tabs", "The bar on tab screens that starts a new chat.")
add("narrow.dock.agents.*", ["text", 60], "Who the message bar asks", "The agent for each tab. No agent means no bar on that tab.", keys=["tabs"], from_="agents")

group("panels", "PC layout")
add("wide.rail", "enum", "Navigation position", "Where the tabs are in a wide window.", "left=Left|right=Right|top=Top")
for id, name, low, high in (("list", "Agent list", 200, 480), ("inspector", "Activity panel", 220, 560), ("sideChat", "Side chat", 280, 720)):
    add(f"wide.{id}.side", "enum", name + " side", "Which side of the window it is on.", SIDES)
    add(f"wide.{id}.width", ["int", low, high], name + " width", "Dragging its edge changes only this device.", unit="px")
    add(f"wide.{id}.open", "enum", name + " when Bob opens", "You can always open or close it.", OPEN)
add("wide.inspector.order", "ids", "Activity panel sections", "In this order.", from_="inspector")
add("wide.inspector.hidden", "ids", "Hidden activity sections", "Left out of the panel.", from_="inspector")
add("wide.keys.*", "key", "Keyboard shortcuts", "For example Ctrl+K. Empty turns a shortcut off.", keys=["commands"], only="pc")

group("today", "Today and Board")
add("today.week", "bool", "Week strip", "The seven days at the top of Today.")
add("today.map", "bool", "Day map", "A small picture of who does what during the day.")
add("board.columns.order", "ids", "Stage order", "The stages on the Board, from first to last.", from_="board")
add("board.columns.hidden", "ids", "Hidden stages", "Their projects stay in Explore. Their names are under Words.", from_="board")

group("window", "Working window")
add("window.open", "enum", "Working window", "When the page an agent makes opens beside the chat.", "auto=When an agent changes it|open=Always|closed=Only when you open it")
add("window.versions", "bool", "List of versions", "The earlier versions of the page.")
add("narrow.window.side", "enum", "Page position, phone", "Above or below the chat.", "top=Above the chat|bottom=Below the chat")
add("narrow.window.split", ["int", 20, 80], "Page height, phone", "How much of the space the page gets.", unit="percent")
add("wide.window.side", "enum", "Page position, PC", "Which side of the chat it is on.", SIDES)
add("wide.window.chat", ["int", 360, 900], "Chat width beside the page", "The page gets the rest.", unit="px")
add("wide.window.list", ["int", 200, 400], "Width of versions and notes", "The column at the edge of the page.", unit="px")

group("marks", "Marks and clips")
add("markup.tools", "ids", "Drawing tools", "In this order. Tools you leave out are not shown.", from_="markup")
add("markup.color", "enum", "First colour for marks", "You can change it while drawing.", "mark=Your mark colour, red|blue=Blue|black=Black|white=White")
add("markup.snap", "bool", "Marks snap to parts of the page", "A circle around a button becomes the button.")
add("clip.seconds", ["int", 5, 30], "Longest screen clip", "Recording stops by itself.", unit="seconds")
add("clip.stills", ["int", 3, 12], "Pictures from a clip", "How many are sent.", unit="pictures")
add("clip.voice", "bool", "Record your voice", "How the voice switch starts. Other sound is never recorded.")

group("agents", "Agents")
add("agents.*.name", ["text", 60], "Name", "What you call this agent. Approval cards also show its own name.", keys=["agents"])
add("agents.*.color", "color", "Colour", "Its disc, letters and bars are made from this one colour.", keys=["agents"], from_="agent_colors")
add("agents.*.letters", ["text", 2], "Letters", "One or two letters for the disc. Empty uses the name.", keys=["agents"])
add("agents.*.icon", ["text", 80], "Icon", "Shown instead of the letters.", keys=["agents"], from_="icons")
add("agents.*.pinned", "bool", "Keep on top", "Stays at the top of the list.", keys=["agents"])
add("agents.*.hidden", "bool", "Hide", "It comes back while it needs you.", keys=["agents"])
add("agents.*.group", ["text", 60], "Group", "Agents with the same group stand together.", keys=["agents"])
add("agentOrder", "ids", "Agent order", "Agents you leave out follow in our order.", from_="agents")

group("pages", "Pages and buttons")
add("home.tiles", "tiles", "Home", "The tiles on Home, in this order.", from_="tiles")
add("pages", "pages", "Your pages", "Pages made of tiles. Any page can be a tab.", from_="tiles")
add("actions", "actions", "Your buttons", "A button writes a text for an agent, or opens something.")
add("narrow.quick", "ids", "Quick buttons on the phone", "Buttons and pages you can reach from anywhere.")

group("words", "Words")
add("words.*", ["text", 200], "Words", "Your own word for a tab, button or title. Empty uses ours.", keys=["words"])
add("narrow.words.*", ["text", 200], "Words on the phone", "Only for phones and small windows. Empty uses ours.", keys=["words"])
for path in ("words.*.*", "narrow.words.*.*"): RULES[path] = ["text", 200]   # most word names hold a dot, for example tab.tasks

group("notices", "Notifications")
add("notify.lock", "enum", "Lock screen", "What a notification shows before you unlock.", "count=Only how many|title=The title|full=Everything")
add("notify.quiet.from", "time", "Quiet from", "For example 22:00.")
add("notify.quiet.to", "time", "Quiet until", "For example 07:00.")
add("notify.kinds.*.sound", ["text", 80], "Sound", "default, silent, or a sound on this device.", keys=["notify"])
add("notify.kinds.*.vibrate", "bool", "Vibrate", "For this kind of notification.", keys=["notify"])

group("touch", "Phone")
add("narrow.hand", "enum", "Main hand", "Puts Send on that side.", "auto=Automatic|left=Left|right=Right")
add("narrow.swipe.left", ["text", 80], "Swipe left on a chat", "What it does.", from_="swipe", only="phone")
add("narrow.swipe.right", ["text", 80], "Swipe right on a chat", "What it does.", from_="swipe", only="phone")
add("narrow.haptics", "enum", "Touch feedback", "Small vibrations when you press.", "system=Same as this phone|off=Off", only="phone")
add("narrow.dynamic", "enum", "Colours from the wallpaper", "Only on this phone. Warnings keep their colours.", "off=Off|surfaces=Backgrounds only|all=Everything", only="phone")

group("expert", "For experts")
add("css", ["text", 32768], "Your own styles", "CSS for the PC app. Ctrl+Alt+0 always opens Bob without it.", only="pc")

KEY = re.compile(r"^((Ctrl|Alt|Shift|Meta)\+)*([A-Za-z0-9]|F[1-9]|F1[0-2]|Space|Enter|Escape|Tab|Up|Down|Left|Right|[,./;'\[\]\\`=-])$")
def key_ok(v):
    if v == "": return True
    mods = set(v.split("+")[:-1]); last = v.split("+")[-1]
    return bool(KEY.match(v)) and v != "Ctrl+Alt+0" and (bool(mods & {"Ctrl", "Alt", "Meta"}) or bool(re.match(r"F\d+$", last)))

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
def rule_for(path, rules=RULES):
    if path in rules: return rules[path]
    parts = path.split(".")
    for pat, rule in rules.items():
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

def known(patch, path="", rule=rule_for):
    """The part of a look that these rules know. The rest is kept when saving and never drawn."""
    if path and rule(path): return patch
    if not isinstance(patch, dict): return {}
    kept = {k: known(v, f"{path}.{k}" if path else k, rule) for k, v in patch.items()}
    return {k: v for k, v in kept.items() if v != {}}
def layers(patch, device=None):
    own = get(patch, ("devices", device or "", "look"))
    return clean(patch), clean(own if isinstance(own, dict) else {})
def resolve(patch, device=None):
    (p1, b1), (p2, b2) = layers(patch, device); mine = merge(p1, p2)
    return merge(RECOMMENDED, mine), mine, b1 + [f"devices.{device}.look.{x}" for x in b2]

# ---------------------------------------------------------------- what differs between phone and PC
def for_width(patch, width, device=None):
    """`type`, `shape` and `words` for one width. This device beats the person, the person beats us, and within each
    the value for this width beats the shared one. So corners the person chose for everything also reach the phone."""
    out = {}
    for layer in (RECOMMENDED, *(known(doc) for doc, _ in layers(patch, device))):
        for group in ("type", "shape", "words"):
            out[group] = merge(merge(out.get(group, {}), layer.get(group, {})), layer.get(width, {}).get(group, {}))
    return out
def word(patch, width, id, device=None):
    ours = [CATALOG["narrow_words"]] if width == "narrow" else []
    for words in [for_width(patch, width, device)["words"], *ours, CATALOG["words"]]:
        if isinstance(words.get(id), str) and words[id].strip(): return words[id]
    return word(patch, width, "composer.placeholder", device) if id.startswith("dock.") else ""
LINES = {"narrow": {"tiny": [16, 12], "small": [18, 13], "body": [21, 15], "title": [24, 19]}, "wide": {s: [3, 2] for s in STEPS}}  # line height as a fraction of the size
def ratio(n, d): return (n * 200 + d) // (2 * d) / 100   # n / d to two decimals, round half up
def text(patch, width, device=None, system=100):
    """`size` and `line` in sp or px, with the person's text size in them. `system` = the phone's own text size in percent (100 on a PC),
    which the phone adds by itself. `label` and `map` are for words that stop growing: dp or px, with both text sizes in them."""
    t = for_width(patch, width, device)["type"]; total = (t["size"] * system + 50) // 100
    steps = {s: {"size": ratio(px * t["size"], 100), "line": max(ratio(px * n * t["line"] * t["size"], d * 15000), ratio(px * t["size"] * 12, 1000)),   # never under 1.2 of the size
                 "label": ratio(px * min(total, 130), 100), "map": ratio(px * min(total, 150), 100)}
             for s, px in t["steps"].items() if s in LINES[width] for n, d in [LINES[width][s]]}
    return {"steps": steps, "large": total >= 130}

# ---------------------------------------------------------------- lists people arrange
def order(catalog_ids, setting):
    """The person's order first, then everything they never placed, in recommended order. Unknown ids are skipped when drawing."""
    hidden = set(setting.get("hidden", [])); placed = [i for i in setting.get("order", []) if i in catalog_ids or i.startswith(("action:", "page:"))]
    out = [i for n, i in enumerate(placed) if i not in placed[:n]]
    return [i for i in out + [i for i in catalog_ids if i not in out] if i not in hidden]
def shown(items): return [x for x in items if x.get("hidden") is not True]   # pages, buttons and tiles that are switched off stay in the look
def made(look): return {f"{kind}:{x['id']}" for kind, key in (("page", "pages"), ("action", "actions")) for x in shown(look[key])}
def tabs(look, patch, width, offers=None):
    """`offers`: what this app can fill right now, by operation name: what the server lists, plus what the app keeps itself.
    None means everything. A tab without its data is not there at all, and the start moves on to the next tab on the bar."""
    places = [t for t in CATALOG["tabs"] if width in t["scope"]]; ids = [t["id"] for t in places]; mine = made(look)
    here = [t["id"] for t in places if offers is None or all(x in offers for x in t.get("data", []))]
    show = lambda line: [i for i in line if i in here or i in mine]
    s = merge(look["tabs"], look.get(width, {}).get("tabs", {})); placed = get(patch, (width, "tabs")) or {}
    shared = {} if width == "wide" else patch.get("tabs") or {}; first = shared.get("order") or []   # what the person chose for everything beats ours for the phone
    if first and "order" not in placed: s["order"] = sorted(s["order"], key=lambda i: first.index(i) if i in first else len(first))
    if width == "wide":
        line = order(ids, {"order": s["order"]}); bar = show(order(ids, s)); more = [i for i in here if i not in bar]
        if more or not bar: bar = bar + ["more"]
    else:
        line = [i for i in order(ids, {"order": s["order"]}) if i in s["order"]]
        hidden = look["narrow"]["tabs"].get("hidden", [] if "order" in placed else look["tabs"]["hidden"])   # tabs the person placed on the phone stay
        bar = [i for i in show(line) if i not in hidden][:5]
        rest = show(order(ids, {"order": look["narrow"]["more"]["order"] + line + look["tabs"]["order"]})); more = [i for i in rest if i not in bar]
        if not bar or (more and look["narrow"]["more"]["place"] == "tab"): bar = bar[:4] + ["more"]; more = [i for i in rest if i not in bar]
    start, screens = s["start"], [i for i in bar if not i.startswith("action:")]
    if "start" not in placed and shared.get("start") in screens: start = shared["start"]
    if start not in bar + (more if width == "wide" or "start" in placed else []):   # our own start only counts while it is on the bar
        after = line[line.index(start):] + line if start in line else ["agents"] if width == "narrow" else []
        start = next((i for i in after + screens if i in screens), "needs")
    return {"bar": bar, "more": more, "start": start}
def box(look, patch, width):
    """Buttons by the message box, and those behind More (PC) or the plus (phone)."""
    c, n = look["composer"], look["narrow"]["composer"]; mine = made(look); s = c
    if width == "narrow":   # a button the person placed themselves is not put behind the plus by us
        kept = [] if get(patch, ("narrow", "composer", "hidden")) is not None else c["order"]
        s = {"order": n["order"] or c["order"], "hidden": c["hidden"] + [i for i in n["hidden"] if i not in kept]}
    every = [i for i in order(CATALOG["composer"], {"order": s["order"]}) if i in CATALOG["composer"] or i in mine]
    return {"shown": [i for i in every if i not in s["hidden"]], "behind": [i for i in every if i in s["hidden"]]}
def dock(look, tab, agents=None):
    """The agent the message bar on this tab starts with, or None for no bar. `agents`: the ids this server has; the Assistant stands in for others."""
    d = look["narrow"]["dock"]; id = d["show"] and d["agents"].get(tab, "").strip()
    return (id if agents is None or id in agents else "assistant") if id else None
def stages(look): return [i for i in order(CATALOG["board"], look["board"]["columns"]) if i in CATALOG["board"]] or CATALOG["board"]
def tools(look): return [i for i in dict.fromkeys(look["markup"]["tools"]) if i in CATALOG["markup"]] or CATALOG["markup"]
def messages(look, patch):
    """How messages are drawn. A person who chose one style for the whole chat gets it for the replies too, unless they chose those apart."""
    style, chose = look["shape"]["bubbles"], (patch.get("shape") or {}).get("bubbles")
    replies = (patch.get("thread") or {}).get("replies") or (chose and ("bubble" if chose == "bubble" else "plain")) or look["thread"]["replies"]
    return {"you": "bubble" if style == "bubble" else "plain", "agent": replies, "lines": style == "lines"}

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

# ---------------------------------------------------------------- what an agent reads and hears back
def setting(path):
    """The catalog's name for one stored value. `path` is a tuple, because word names hold a dot."""
    if path[:1] == ("devices",): path = path[3:]
    return next((p for p in SETTINGS if len(p.split(".")) == len(path) and all(a in ("*", b) for a, b in zip(p.split("."), path))), None)
def unknown(patch, look):
    """Settings, ids and keys in a change that no app knows, so mistakes are noticed. They are saved all the same.
    `look` = resolve(...) after the change. Half-made tiles, pages and buttons are the server's own check."""
    out, exist = [], {f"{kind}:{x['id']}" for kind, key in (("page", "pages"), ("action", "actions")) for x in look[key]}
    for path, v in leaves(patch):
        full = ".".join(path); p = path[3:] if path[:1] == ("devices",) else path; name = setting(p)
        if p in ((), ("v",)): continue
        if not name:
            if v not in (None, {}) or not is_group(".".join(p)): out.append(full)
            continue
        s = SETTINGS[name]
        def strange(i, of):   # agents and fonts depend on the server and the device
            if of == "words" and i.startswith("dock."): i, of = i[5:], "tabs"   # any tab or page may have words for its message bar
            ids = [t["id"] for t in CATALOG["tabs"] if p[0] not in ("wide", "narrow") or p[0] in t["scope"]] if of == "tabs" else CATALOG.get(of)
            return of not in ("agents", "fonts") and i not in ids and i not in exist
        if any(strange(k, of) for k, of in zip([k for k, star in zip(p, name.split(".")) if star == "*"], s.get("keys", []))): out.append(full)
        elif "from" in s and check(rule_for(name), v)[0]:   # a bad value is already a problem
            if rule_for(name)[0] == "ids": out += [f"{full}[{n}]" for n, i in enumerate(v) if strange(i, s["from"])]
            if rule_for(name)[0] == "text" and v and strange(v, s["from"]): out.append(full)
    return sorted(out)
def changed(before, after):
    """What a change touched, for "Builder changed your look: Accent colour, Tabs": groups by name, and single settings in the mixed first group."""
    names = {setting(p) for doc in (before, after) for p, _ in leaves(doc) if get(before, p) != get(after, p)}
    return list(dict.fromkeys(s["label"] if s["group"] == "look" else GROUPS[s["group"]] for n, s in SETTINGS.items() if n in names))
def overview(patch):
    """look_read() without a section. The server adds the revision, the devices, the examples and its fixed lines."""
    look = resolve(patch)[0]; look.pop("colors")
    return {"patch": patch, "current": look, "sections": GROUPS,
            "tabs": [{"id": t["id"], **{x: word(patch, x, f"tab.{t['id']}") for x in t["scope"]}, **({"data": t["data"]} if "data" in t else {})} for t in CATALOG["tabs"]],
            **{k: list(CATALOG[k]) for k in ("composer", "inspector", "board", "markup", "swipe", "tiles")}}
ALSO = {"pages": ["tile_sizes", "entry_fields", "icons"], "expert": ["hooks"]}
def section(id, patch):
    """look_read(id) for one id of GROUPS: its settings, wherever they are in the document, with the value now and the lists they use."""
    look, mine, _ = resolve(patch); look["colors"] = {m: colors(look, mine, m) for m in ("dark", "light")}
    def now(d, keys):
        if not keys or d is None: return d
        return {k: now(v, keys[1:]) for k, v in d.items()} if keys[0] == "*" else now(d.get(keys[0]), keys[1:])
    names = [n for n, s in SETTINGS.items() if s["group"] == id]; lists = dict.fromkeys(ALSO.get(id, []))
    for n in names: lists.update(dict.fromkeys([SETTINGS[n].get("from"), *SETTINGS[n].get("keys", [])]))
    return {"settings": {n: {**{k: v for k, v in SETTINGS[n].items() if k != "group"}, **({} if "choices" in SETTINGS[n] else {"takes": rule_for(n)}),
                             **({"not_yet": True} if rule_for(n, CATALOG["honours"]) is False else {}), "now": now(look, n.split("."))} for n in names},
            "lists": {k: CATALOG["labels"].get(k, CATALOG[k]) for k in lists if k not in (None, "agents")}}

# ---------------------------------------------------------------- data
RECOMMENDED = {
 "v": 1, "detail": "simple", "theme": "system", "colors": RECOMMENDED_COLORS,
 "type": {"family": "bob", "title": "bob", "mono": "mono", "size": 100, "line": 150, "weight": "normal"},
 "shape": {"radius": 12, "density": "comfortable", "border": "thin", "bubbles": "bubble", "disc": "two", "scrimOpacity": {"dark": 66, "light": 45}},
 "motion": "system", "mascot": True,
 "agents": {id: {"color": c} for id, c in AGENT_COLORS.items()}, "agentOrder": [], "words": {},
 "home": {"tiles": [{"id": "needs", "kind": "needs", "size": "l"}, {"id": "tasks", "kind": "tasks", "size": "l"}, {"id": "running", "kind": "running", "size": "l"},
                     {"id": "threads", "kind": "threads", "size": "wide"}, {"id": "agents", "kind": "agents", "size": "wide"}]},
 "pages": [], "actions": [],
 "tabs": {"order": [], "hidden": ["running", "local"], "start": "home"},
 "thread": {"width": "comfortable", "replies": "plain", "names": "auto", "activity": "inline", "steps": {"done": "folded", "working": 3, "times": True},
            "show": {"times": True, "model": True, "sources": False}, "clock": "auto"},
 "composer": {"order": [], "hidden": [], "layout": {"wide": "below", "narrow": "inside"}, "enter": {"wide": "send", "narrow": "newline"},
              "suggest": {"show": True}, "accept": {"wide": "enter", "narrow": "enter"}},
 "today": {"week": True, "map": True}, "board": {"columns": {"order": [], "hidden": []}},
 "window": {"open": "auto", "versions": True},
 "markup": {"tools": ["pen", "highlight", "box", "arrow", "pin", "blur"], "color": "mark", "snap": True},
 "clip": {"seconds": 30, "stills": 12, "voice": True},
 "notify": {"lock": "count", "kinds": {k: {"sound": "default" if k in ("needs", "failed") else "silent", "vibrate": k == "needs"} for k in ("needs", "answer", "done", "failed", "digest")}},
 "wide": {"scale": 100, "type": {"steps": {"tiny": 12, "small": 13, "body": 14, "title": 16, "large": 20, "huge": 28}}, "rail": "left",
          "list": {"side": "left", "width": 280, "open": "auto"},
          "inspector": {"side": "right", "width": 320, "open": "auto", "order": [], "hidden": []},
          "sideChat": {"side": "right", "width": 420, "open": "auto"}, "window": {"side": "right", "chat": 448, "list": 240},
          "keys": {"palette": "Ctrl+K", "list": "Ctrl+B", "inspector": "Ctrl+Alt+B"}},
 "narrow": {"tabs": {"order": ["tasks", "board", "agents", "needs", "library"], "start": "tasks"}, "more": {"place": "menu", "order": ["settings", "memory", "running"]},
            "bar": "bottom", "dock": {"show": True, "agents": {"tasks": "planner", "board": "assistant", "agents": "assistant", "library": "builder"}},
            "shape": {"radius": 9}, "type": {"steps": {"tiny": 12, "small": 13, "body": 15, "title": 19}}, "words": {},
            "composer": {"order": [], "hidden": ["asks", "effort"]}, "window": {"side": "top", "split": 55}, "hand": "auto",
            "swipe": {"left": "archive", "right": "pin"}, "quick": [], "haptics": "system", "dynamic": "off"},
 "css": ""}
t = lambda i, word, scope, icon, **more: {"id": i, "word": word, "scope": scope, "icon": icon, **more}
BOTH, OWN_COLORS = ["wide", "narrow"], [  # name, label, help
 ("canvas", "Background", "The page itself."), ("panel", "Panels", "Bars, side panels and the message box."), ("raised", "Cards", "Cards and chosen rows."),
 ("field", "Text boxes", "Where you type."), ("line", "Dividers", "Thin lines between things. Not for edges you can press."), ("ink", "Text", "Normal text."),
 ("muted", "Second lines", "Less important text."), ("faint", "Times", "Times and buttons that are off."), ("suggest", "Suggested reply", "The grey answer in the empty message box."),
 ("action", "Main buttons", "The fill of the main button."), ("actionInk", "Main button text", "Text on the main button."), ("link", "Links", "Links and small text buttons."),
 ("focus", "Keyboard focus", "The ring around what the keyboard is on."), ("outline", "Edges you can press", "The edge of buttons, chips and boxes."),
 ("userBubble", "Your messages", "The bubble behind what you write."), ("userBubbleInk", "Your message text", "Text in your bubble."), ("agentBubble", "Agents' messages", "The bubble behind replies, when they have one."),
 ("own", "You, on Today", "Your dots and bars."), ("actionTint", "Your events", "The fill of your events on Today."), ("code", "Code background", "Behind code and commands."),
 ("working", "Working", "An agent that is working."), ("attention", "Needs you", "The words and marks that ask for you."), ("attentionFill", "Needs you count", "The fill of the number."),
 ("attentionInk", "Needs you number", "The number itself."), ("attentionTint", "Needs you background", "Behind something that waits for you."), ("handoff", "Hand-over", "One agent passing work to another."),
 ("good", "Success", "Something went well."), ("warning", "Warning", "Something to look at."), ("danger", "Danger", "Something failed or cannot be undone."),
 ("dangerInk", "Danger button text", "Text on a danger button."), ("dangerTint", "Danger background", "Behind a danger note."), ("selected", "Chosen", "The row or tab you are on."),
 ("raisedLow", "Quiet cards", "Cards that stay in the background."), ("raisedHigh", "Strong cards", "Cards that stand out."), ("bright", "Highlights", "A row under the pointer."),
 ("linkTint", "Link background", "Behind a chosen link."), ("scrim", "Behind sheets", "The colour that dims the page behind an open sheet."),
 ("mark", "Your marks", "What you draw on pages and pictures."), ("markInk", "Mark numbers", "The number in your mark."), ("markEdge", "Edge of your marks", "Keeps a mark visible on any picture."),
 ("highlight", "Highlighter", "The highlighter pen."), ("highlightInk", "Highlighter number", "The number on a highlight."), ("live", "Agents' marks", "What an agent draws, and the part it is changing."),
 ("liveInk", "Agents' mark text", "Text on an agent's mark."), ("fail", "Failed check", "A check of the page that failed. It always has a warning sign too."), ("failInk", "Failed check text", "Text on a failed check.")]
NEW_COLORS = ["faint", "suggest", "own", "scrim", *MARKS]
CATALOG = {
 "v": 1, "rules": RULES, "groups": GROUPS, "settings": SETTINGS, "modes": {"dark": "Dark", "light": "Light"}, "colors": {n: {"label": l, "help": h} for n, l, h in OWN_COLORS}, "agent_colors": AGENT_PICK,
 "tabs": [t("home", "Home", BOTH, "home"), t("agents", "Agents", BOTH, "chat"), t("needs", "Needs you", BOTH, "bell"),
          t("running", "Running", BOTH, "play"), t("workspace", "Workspace", ["wide"], "window"), t("tasks", "Tasks", BOTH, "check", narrow_icon="calendar", data=["today"]),
          t("board", "Board", ["narrow"], "board", data=["projects.board"]), t("projects", "Projects", BOTH, "folder", data=["projects.list"]), t("memory", "Memory", BOTH, "memory"),
          t("library", "Library", BOTH, "books", narrow_icon="explore", data=["library.list"]), t("local", "Local", ["wide"], "server"), t("settings", "Settings", BOTH, "gear")],
 "tiles": {k: {"word": w, "size": s} for k, w, s in [("needs", "Needs you", "l"), ("running", "Running", "l"), ("agents", "Agents", "wide"), ("threads", "Recent", "l"),
          ("tasks", "Today", "l"), ("usage", "Usage", "m"), ("note", "Note", "m"), ("action", "Button", "s"), ("list", "List", "l")]},
 "tile_sizes": {"columns": {"narrow": 2, "mid": 4, "wide": 6}, "s": [1, 1], "m": [2, 1], "l": [2, 2], "wide": ["full", 2]},
 "entry_fields": {"hidden": "true switches the page, tile or button off. It stays in the list.", "by": "Who made it. Written by the server when an agent adds one."},
 "composer": ["add", "model", "asks", "effort"], "inspector": ["activity", "timers", "sessions", "pc", "routing", "audit"],
 "board": ["backlog", "planned", "in_progress", "review", "done"], "markup": ["pen", "highlight", "box", "arrow", "pin", "blur"],
 "mark_colors": {"blue": {"mark": "#1f5fbf", "markInk": W, "markEdge": W}, "black": {"mark": "#15191b", "markInk": W, "markEdge": W}, "white": {"mark": W, "markInk": "#15191b", "markEdge": "#15191b"}},
 "text_lines": LINES,
 "commands": ["palette", "list", "inspector", "needs", "settings", "newSession", "stop", "focusComposer"],
 "icons": ["home", "chat", "bell", "play", "window", "check", "folder", "memory", "books", "server", "gear", "bot", "tool", "search", "map", "shield", "star", "sun", "moon", "heart", "bolt", "book", "code", "cart", "calendar", "camera", "music", "plane", "leaf", "mascot", "board", "explore"],
 "fonts": {"bob": "Barlow, titles in Barlow Semi Condensed", "system": "This device's own font", "serif": "Serif", "mono": "Monospace"},
 "notify": ["needs", "answer", "done", "failed", "digest"], "swipe": ["none", "archive", "pin", "unread"],
 "labels": {"composer": {"add": "Add a file or picture", "model": "Model", "asks": "What the agent may do alone", "effort": "Effort"},
            "inspector": {"activity": "Activity", "timers": "Timers", "sessions": "Conversations", "pc": "PC access", "routing": "Model choices", "audit": "Conversation details"},
            "commands": {"palette": "Search and commands", "list": "Agent list", "inspector": "Activity panel", "needs": "Needs you", "settings": "Settings", "newSession": "New chat", "stop": "Stop the reply", "focusComposer": "Go to the message box"},
            "notify": {"needs": "Something needs you", "answer": "An agent answered", "done": "Work finished", "failed": "Work failed", "digest": "Daily summary"},
            "swipe": {"none": "Nothing", "archive": "Archive", "pin": "Pin", "unread": "Mark as unread"}},
 "hooks": ["rail", "tab", "list", "agent", "thread", "message", "composer", "inspector", "side-chat", "tile", "page", "window", "markup", "board", "day-map", "dock"],
 "words": {"composer.placeholder": "Message {agent}", "composer.send": "Send", "composer.queue": "Queue a message for {agent}", "composer.suggested": "Suggested, tap to edit",
           "thread.new": "New session", "inspector.title": "Activity", "agents.title": "Agents",
           "agents.search": "Search agents and sessions", "agents.empty": "No agents yet", "needs.empty": "Nothing needs you", "running.empty": "Nothing is running",
           "home.greeting": "", **{f"tab.{i}": w for i, w in [("home", "Home"), ("agents", "Agents"), ("needs", "Needs you"), ("running", "Running"), ("workspace", "Workspace"),
           ("tasks", "Tasks"), ("board", "Board"), ("projects", "Projects"), ("memory", "Memory"), ("library", "Library"), ("local", "Local"), ("settings", "Settings"), ("more", "More")]},
           **{f"board.{i}": w for i, w in [("backlog", "Backlog"), ("planned", "Planned"), ("in_progress", "In progress"), ("review", "Review"), ("done", "Done")]},
           **{f"markup.{i}": w for i, w in [("pen", "Pen"), ("highlight", "Highlight"), ("box", "Box"), ("arrow", "Arrow"), ("pin", "Pin"), ("blur", "Blur")]},
           "dock.tasks": "Add something, or ask {agent}", "dock.board": "Ask about the board", "dock.agents": "New chat with {agent}", "dock.library": "Ask {agent} to make something",
           "library.apps": "Apps", "library.extensions": "Extensions to Bob", "library.projects": "Projects", "library.workflows": "Workflows"},
 "narrow_words": {"tab.tasks": "Today", "tab.agents": "Chats", "tab.library": "Explore", "agents.title": "Chats", "agents.search": "Search chats", "thread.new": "New chat"}}
# false: no app draws it yet. The step that draws it removes the line.
CATALOG["honours"] = {p: False for p in [f"colors.*.{n}" for n in MARKS] + [
 "window.*", "markup.*", "clip.*", "wide.window.*",
 "narrow.window.*", "narrow.quick", "narrow.haptics"]}

# ---------------------------------------------------------------- examples every app must reproduce
OLD = {"accent": "#7b3fe4", "shape": {"radius": 20, "bubbles": "bubble"}, "type": {"size": 110}, "words": {"tab.agents": "Crew"}, "tabs": {"order": ["tasks", "agents"], "hidden": ["library"]},
       "narrow": {"tabs": {"order": ["agents", "needs", "running"], "start": "agents"}}, "composer": {"hidden": ["effort"], "enter": {"narrow": "send"}}, "agents": {"builder": {"name": "Max"}}}
NEW = {  # every setting this version added, with a value we do not recommend
 "colors": {"dark": {"faint": "#a0aaae", "suggest": "#d0d8da", "own": "#7fb6cc", "scrim": "#101010", "mark": "#ffe04a", "markInk": "#101010", "markEdge": "#101010", "highlight": "#b7f34d",
                     "highlightInk": "#101010", "live": "#5b3fa8", "liveInk": "#ffffff", "fail": "#7a1712", "failInk": "#ffffff"}},
 "shape": {"disc": "one", "scrimOpacity": {"dark": 40, "light": 30}}, "agents": {"builder": {"letters": "Bx"}},
 "thread": {"replies": "compact", "names": "always", "steps": {"done": "open", "working": 0, "times": False}},
 "composer": {"layout": {"wide": "line", "narrow": "line"}, "suggest": {"show": False}, "accept": {"wide": "button", "narrow": "button"}},
 "today": {"week": False, "map": False}, "board": {"columns": {"order": ["in_progress", "review"], "hidden": ["backlog"]}}, "window": {"open": "closed", "versions": False},
 "markup": {"tools": ["pin", "box"], "color": "blue", "snap": False}, "clip": {"seconds": 10, "stills": 6, "voice": False},
 "wide": {"type": {"size": 110, "steps": {"tiny": 13, "small": 14, "body": 16, "title": 18, "large": 22, "huge": 30}}, "window": {"side": "left", "chat": 520, "list": 280}},
 "narrow": {"shape": {"radius": 4}, "type": {"size": 120, "steps": {"tiny": 13, "small": 14, "body": 17, "title": 22}}, "words": {"tab.board": "Plan", "tab": "x"},
            "tabs": {"order": ["board", "projects", "agents", "library", "needs"], "hidden": ["library"], "start": "board"}, "more": {"place": "tab", "order": ["running"]},
            "dock": {"show": True, "agents": {"board": "scout", "agents": ""}}, "composer": {"order": ["model", "add"], "hidden": []}, "window": {"side": "bottom", "split": 70}}}

def fixtures():
    sys.path.insert(0, str(HERE)); import ref_v1
    dev = lambda device: {"device": device} if device else {}
    def r(name, patch, device=None):
        look, mine, bad = resolve(patch, device)
        c = {m: colors(look, mine, m) for m in ("dark", "light")}
        return {"name": name, "patch": patch, **dev(device), "look": look, "problems": sorted(bad), "colors": c,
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
     r("keys", {"wide": {"keys": {"palette": "Ctrl+Alt+0", "list": "b", "inspector": "", "needs": "F8", "tab.agents": "Ctrl+1"}}}),
     # new in this version
     r("a look saved by the first version", OLD), r("every new setting", NEW),
     r("every new setting, wrong", {"shape": {"disc": "three", "scrimOpacity": {"dark": 200, "light": "half"}}, "agents": {"builder": {"letters": "BUI"}}, "thread": {"replies": "tiny", "names": True, "steps": {"done": 1, "working": 99, "times": "no"}},
        "composer": {"layout": {"wide": "left", "narrow": 1}, "suggest": True, "accept": {"wide": "tab", "narrow": None}}, "today": {"week": "yes", "map": 0}, "board": {"columns": {"order": "done", "hidden": [""]}},
        "window": {"open": True, "versions": "all"}, "markup": {"tools": "pen", "color": "#d92d20", "snap": 1}, "clip": {"seconds": 120, "stills": 0, "voice": "on"}, "colors": {"dark": {"mark": "red", "faint": 5}},
        "wide": {"type": {"size": "big", "steps": {"body": 4, "title": "big"}}, "window": {"side": "top", "chat": 100, "list": 9000}},
        "narrow": {"shape": {"radius": 99}, "type": {"size": 900, "steps": [12, 13, 15, 19]}, "words": {"tab.tasks": 7}, "more": {"place": "side", "order": [3]}, "dock": {"show": 1, "agents": {"tasks": 5}}, "composer": {"order": {}, "hidden": "model"}, "window": {"side": "left", "split": 5}}}),
     r("my own mark colour gets a readable number and edge", {"colors": {"dark": {"mark": "#ffee00", "live": "#d0f0ff"}, "light": {"mark": "#ffee00", "highlight": "#1a1a7a"}}}),
     r("a grey page keeps times and edges readable", {"colors": {"dark": {"canvas": "#4a5054", "muted": "#c0c8cc"}, "light": {"canvas": "#b9c2c6", "panel": "#c4ccd0", "line": "#a8b2b6"}}}),
     r("a black page in the light mode", {"colors": {"light": {"canvas": "#000000", "panel": "#0a0a0a", "raised": "#161616", "field": "#000000", "line": "#333333", "ink": "#f2f2f2", "muted": "#a8a8a8"}}}),
     r("a cream page in the dark mode", {"colors": {"dark": {"canvas": "#faf3e0", "panel": "#f3ead2", "raised": "#ebdfc0", "field": "#fffaf0", "line": "#dccfae", "ink": "#2b2416", "muted": "#5f5540"}}}),
     r("a purple look", {"accent": "#8b5cf6", "colors": {"dark": {"canvas": "#1a1026", "panel": "#22162f", "raised": "#2f1f42", "field": "#150c20", "line": "#46305f"}, "light": {"canvas": "#f4effc", "panel": "#ebe2f9", "raised": "#ddd0f3", "line": "#c9b8e6"}}}),
     r("a bright accent keeps my events readable", {"accent": "#ffd400"}),
     r("an attention colour I chose stays, readable or not", {"colors": {"light": {"canvas": "#ffc0dc", "attention": "#ff8800", "attentionTint": "#ffffff"}}}),
     r("words that are not words", {"words": {"tab.agents": 5, "tab": {"tasks": "Plan"}}, "narrow": {"words": {"tab.needs": "x" * 201}}}),
     r("devices that are not devices", {"theme": "dark", "devices": {"p": 5, "q": {"look": [1]}}}, "q"),
     r("hard to read on purpose is only reported", {"colors": {"light": {"faint": "#d8dee0", "outline": "#eef1f2", "suggest": "#e0e4e6", "userBubble": "#ffee00", "userBubbleInk": "#ffffff"}}})]

    ALL = sorted({x for tab in CATALOG["tabs"] for x in tab.get("data", [])})
    def bars(name, patch, offers=None):
        look, mine, _ = resolve(patch)
        return {"name": name, "patch": patch, **({"offers": offers} if offers is not None else {}), "wide": tabs(look, mine, "wide", offers), "narrow": tabs(look, mine, "narrow", offers)}
    order5 = ["tasks", "board", "agents", "needs", "library"]
    bar = [bars("the server offers everything", {}, ALL), bars("the server has no calendar, board or library yet: the phone opens on Chats", {}, []),
     bars("only the calendar is there", {}, ["today"]), bars("only the calendar is missing", {}, [x for x in ALL if x != "today"]),
     bars("the start falls to the next tab, not to the first", {"narrow": {"tabs": {"order": ["needs", "board", "agents", "tasks"], "start": "board"}}}, ["today"]),
     bars("the start wraps round to the front", {"narrow": {"tabs": {"order": ["agents", "needs", "library"], "start": "library"}}}, []),
     bars("the start never falls on a button", {"narrow": {"tabs": {"order": ["tasks", "action:day", "agents"]}}, "actions": [{"id": "day", "label": "My day"}]}, []),
     bars("hidden for every width", {"tabs": {"hidden": ["library", "tasks"]}}), bars("hidden on the phone only", {"narrow": {"tabs": {"hidden": ["library", "tasks"]}}}),
     bars("tabs I placed on the phone stay when I hide them on the PC", {"tabs": {"hidden": ["running"]}, "narrow": {"tabs": {"order": ["agents", "running"]}}}),
     bars("tabs I placed, no start chosen: opens on Chats when it is on the bar", {"narrow": {"tabs": {"order": ["needs", "agents", "running"]}}}),
     bars("a start I chose may be off the bar", {"narrow": {"tabs": {"order": ["needs", "agents"], "start": "memory"}}}), bars("a start nobody knows", {"tabs": {"start": "nope"}, "narrow": {"tabs": {"start": "nope"}}}),
     bars("Needs you off the bar is still reachable", {"narrow": {"tabs": {"hidden": ["needs"]}}}),
     bars("a More tab instead of the three dots", {"narrow": {"more": {"place": "tab"}}}), bars("nothing left on the bar", {"narrow": {"tabs": {"order": []}}}, []),
     bars("a sixth tab goes to the three dots", {"narrow": {"tabs": {"order": [*order5, "page:kids"]}}, "pages": [{"id": "kids", "title": "Kids", "tiles": []}]}),
     bars("switched off in Explore", {"tabs": {"order": ["page:kids"]}, "narrow": {"tabs": {"order": ["page:kids", "action:day", *order5]}}, "pages": [{"id": "kids", "title": "Kids", "tiles": [], "hidden": True, "by": "Builder"}],
                                      "actions": [{"id": "day", "label": "My day", "hidden": False}]}),
     bars("an older server, on the PC, which keeps its own calendar, projects and library", {}, ["library.list", "projects.list", "today"]),
     bars("my order for everything sorts the phone's tabs too", {"tabs": {"order": ["board"], "hidden": ["library"]}}), bars("not when the phone has its own order", {"tabs": {"order": ["needs", "agents"]}, "narrow": {"tabs": {"order": order5}}}),
     bars("my start for everything opens on the phone too", {"tabs": {"start": "agents"}}), bars("not when that screen is not on its bar", {"tabs": {"start": "workspace"}}),
     bars("a deleted page or button is no tab", {"pages": [], "tabs": {"order": ["page:kids"]}, "narrow": {"tabs": {"order": ["page:kids", "action:day", *order5]}}}),
     bars("the same tab twice", {"narrow": {"tabs": {"order": ["agents", "agents", "needs"]}}})]

    def sizes(name, patch, width, system=100, device=None):
        return {"name": name, "patch": patch, **dev(device), "width": width, "system": system, "radius": for_width(patch, width, device)["shape"]["radius"], **text(patch, width, device, system)}
    scaled = [sizes(f"phone at {n / 100}", {}, "narrow", n) for n in (100, 115, 129, 130, 150, 200)] + [sizes("PC", {}, "wide"),
     sizes("the person's text size comes on top of the phone's", {"type": {"size": 120}}, "narrow", 115), sizes("text size and line spacing on the PC", {"type": {"size": 115, "line": 160}}, "wide"),
     sizes("own steps keep their line height", {"narrow": {"type": {"steps": {"body": 17, "title": 26}}}}, "narrow"), sizes("the smallest", {"type": {"size": 80, "line": 120}}, "narrow"),
     sizes("larger on the phone only", {"narrow": {"type": {"size": 120}}}, "narrow", 115), sizes("and the PC as it was", {"narrow": {"type": {"size": 120}}}, "wide"),
     sizes("a size that is not a size", {"type": {"steps": 5}, "narrow": {"type": {"size": "big", "steps": {"body": 900}}}}, "narrow"), sizes("keys nobody knows are not drawn", {"type": {"steps": {"body": 400}}}, "narrow"),
     sizes("corners for everything reach the phone", {"shape": {"radius": 20}}, "narrow"), sizes("corners for the phone only", {"shape": {"radius": 20}, "narrow": {"shape": {"radius": 2}}}, "narrow"),
     sizes("and leave the PC alone", {"shape": {"radius": 20}, "narrow": {"shape": {"radius": 2}}}, "wide"),
     sizes("this device beats the phone's own", {"narrow": {"shape": {"radius": 2}}, "devices": {"p": {"look": {"shape": {"radius": 28}, "type": {"size": 140}}}}}, "narrow", 100, "p")]

    def disc(name, patch, id, called):
        look, mine, _ = resolve(patch); color = agent_color(look, id)
        return {"name": name, "patch": patch, "id": id, "called": called, "mark": agent_mark(look, id, called), "color": color, **{m: agent_shades(color, colors(look, mine, m)) for m in ("dark", "light")}}
    mine = lambda **x: {"agents": {"builder": x}}
    discs = [disc(n, {}, n.lower(), n) for n in ("Assistant", "Planner", "Builder", "Writer", "Scout", "Fixer", "Orchestrator", "Reviewer")] + [
     disc("an agent without a colour gets one of ours", {}, "researcher", "Researcher"), disc("two words", {}, "home-lab", "Home lab"), disc("a chat without an agent", {}, "", "Bob"),
     disc("a name without letters", {}, "x", "!!"), disc("one letter", {"shape": {"disc": "one"}}, "builder", "Builder"), disc("renamed", mine(name="Max"), "builder", "Builder"),
     disc("own letters", mine(letters="B2", name="Max"), "builder", "Builder"), disc("own icon", mine(icon="star", letters="B2"), "builder", "Builder"),
     disc("an icon we do not have", mine(icon="hammer"), "builder", "Builder"),
     disc("nearly black would vanish in dark", mine(color="#0a0a0a"), "builder", "Builder"), disc("nearly white would vanish in light", mine(color="#fdfdf0"), "builder", "Builder"),
     disc("bright yellow", mine(color="#ffee00"), "builder", "Builder"), disc("deep blue", mine(color="#0000ff"), "builder", "Builder"),
     disc("a light page in the dark mode", {"colors": {"dark": {"canvas": "#d8dcdd"}}}, "planner", "Planner"), disc("a dark page in the light mode", {"colors": {"light": {"canvas": "#202428"}}}, "planner", "Planner")]

    w = lambda name, patch, ids, device=None: {"name": name, "patch": patch, **dev(device), "ids": ids, **{x: [word(patch, x, i, device) for i in ids] for x in ("wide", "narrow")}}
    main = ["tab.tasks", "tab.board", "tab.agents", "tab.needs", "tab.library"]
    words = [w("ours", {}, main), w("my word is used everywhere", {"words": {"tab.agents": "Crew"}}, main), w("another word on the phone", {"words": {"tab.agents": "Crew"}, "narrow": {"words": {"tab.agents": "Talk"}}}, main),
     w("empty or not a word goes back to ours", {"words": {"tab.agents": " ", "tab.needs": 5}, "narrow": {"words": {"tab.tasks": ""}}}, main), w("stages and tools", {"words": {"board.review": "Check"}, "narrow": {"words": {"markup.pen": "Draw"}}}, ["board.in_progress", "board.review", "markup.pen"]),
     w("a message bar without its own words", {"words": {"dock.page:kids": "Ask about the kids"}}, ["dock.tasks", "dock.projects", "dock.page:kids"]),
     w("this device beats the phone's own", {"narrow": {"words": {"tab.agents": "Talk"}}, "devices": {"p": {"look": {"words": {"tab.agents": "Us"}}}}}, ["tab.agents"], "p")]

    def screen(name, patch, agents=None):
        look, mine, _ = resolve(patch)
        return {"name": name, "patch": patch, **({"agents": agents} if agents else {}), "messages": messages(look, mine), "box": {x: box(look, mine, x) for x in ("wide", "narrow")},
                "dock": {i: dock(look, i, agents) for i in (*order5, "settings", "page:kids")}, "stages": stages(look), "tools": tools(look),
                "tiles": {"home": [x["id"] for x in shown(look["home"]["tiles"])], **{f"page:{p['id']}": [x["id"] for x in shown(p.get("tiles") or [])] for p in shown(look["pages"])}}}
    screens = [screen("ours", {}), screen("every new setting", NEW), screen("a look saved by the first version", OLD), screen("the whole chat in plain text", {"shape": {"bubbles": "plain"}}), screen("lines", {"shape": {"bubbles": "lines"}}),
     screen("bubbles for the replies only", {"shape": {"bubbles": "plain"}, "thread": {"replies": "bubble"}}), screen("compact replies", {"thread": {"replies": "compact"}}),
     screen("a hidden button is hidden on the phone too", {"composer": {"hidden": ["model"]}}), screen("effort in the phone's box", {"narrow": {"composer": {"hidden": [], "order": ["effort", "action:day"]}}, "actions": [{"id": "day", "label": "My day"}]}),
     screen("buttons I placed in the box stay in the phone's box", {"composer": {"order": ["effort", "model"]}}), screen("unless I hid them there", {"composer": {"order": ["effort", "model"]}, "narrow": {"composer": {"hidden": ["effort"]}}}),
     screen("a deleted button leaves the box", {"composer": {"order": ["action:gone", "add"]}}), screen("an agent this server does not have", {}, ["assistant", "builder"]),
     screen("switched off tiles", {"home": {"tiles": [{"id": "a", "kind": "note", "size": "m", "hidden": True}, {"id": "b", "kind": "note", "size": "m"}]},
                                   "pages": [{"id": "kids", "title": "Kids", "tiles": [{"id": "c", "kind": "list", "size": "l", "hidden": True}, {"id": "d", "kind": "list", "size": "l"}]}, {"id": "old", "title": "Old", "tiles": [], "hidden": True}]}),
     screen("no message bar", {"narrow": {"dock": {"show": False}}}), screen("a message bar on my page, none on Board", {"narrow": {"dock": {"agents": {"page:kids": "scout", "board": ""}}}}),
     screen("nothing left shows everything", {"board": {"columns": {"hidden": ["backlog", "planned", "in_progress", "review", "done"]}}, "markup": {"tools": ["laser"]}}),
     screen("unknown stages and tools are skipped", {"board": {"columns": {"order": ["done", "someday", "page:kids"]}}, "markup": {"tools": ["blur", "laser", "pen", "blur", "page:kids"]}})]

    def older(name, patch):   # an app with the first version of these rules reads a look made with this one
        look, mine, bad = ref_v1.resolve(patch)
        return {"name": name, "patch": patch, "reads_as": known(patch, rule=ref_v1.rule_for), "problems": sorted(bad), "tabs": {x: ref_v1.tabs(look, mine, x) for x in ("wide", "narrow")}}
    mixed = {"theme": "dark", "shape": {"radius": 6, "disc": "one"}, "thread": {"width": "full", "replies": "compact"}, "tabs": {"order": ["board", "agents"]}, "narrow": {"tabs": {"order": order5, "start": "board"}}}
    old_app = [older("every new setting", NEW), older("old and new settings together", mixed)]

    def hears(name, patch, before={}):   # what look_change answers besides problems and not_yet
        after = tidy(merge(before, patch))
        return {"name": name, "before": before, "patch": patch, "unknown": unknown(patch, resolve(after)[0]), "changed": changed(before, after), "hard_to_read": hard_to_read(after)}
    told = [hears("nothing wrong", {"accent": "#7b3fe4", "words": {"tab.tasks": "Plan", "dock.projects": "Ask"}, "type": {"family": "Comic Neue"}, "narrow": {"dock": {"agents": {"page:kids": "sam"}}}, "pages": [{"id": "kids", "title": "Kids", "tiles": []}], "tabs": {"order": ["page:kids"]}}), hears("every new setting", NEW),
     hears("misspelled", {"board": {"columns": {"order": ["review", "nope"]}}, "markup": {"tools": ["pen", "circle"]}, "narrow": {"more": {"order": ["nope"]}, "composer": {"hidden": ["modle"]}, "dock": {"agents": {"nope": "builder"}}, "swipe": {"left": "delete"}, "tabs": {"order": ["workspace", "tasks"]}, "type": {"sise": 5}},
                           "colors": {"dark": {"backround": "#000000"}}, "words": {"tab.today": "Now"}, "tabs": {"order": ["page:gone"], "start": "chats"}, "composer.suggest": True, "agents": {"builder": {"icon": "hammer"}}}),
     hears("a name for a tab in the wrong form", {"words": {"tab": {"tasks": "Plan"}}}), hears("back to ours", {"tabs": None, "agents": {"builder": None}, "words": {"tab.tasks": None}}, {"tabs": {"order": ["board"]}, "agents": {"builder": {"name": "Max"}}, "words": {"tab.tasks": "Plan"}}),
     hears("only on one device", {"devices": {"p": {"label": "Phone", "look": {"today": {"map": False}, "narrow": {"bar": "side"}}}}}), hears("a page nobody can read", {"colors": {"light": {"ink": "#eeeeee"}}})]

    base = {"accent": "#7b3fe4", "home": {"tiles": [{"id": "needs", "kind": "needs", "size": "l"}]}}
    now = merge(base, {"theme": "dark", "home": {"tiles": [{"id": "agents", "kind": "agents", "size": "wide"}]}})
    s = lambda n, c, b, p: {"name": n, "current": c, "at_base": b, "patch": p, "result": save(c, b, p)}
    steps = lambda **x: {"narrow": {"type": {"steps": x}}}
    saves = [s("different settings never conflict", now, base, {"accent": "#0c6c90"}), s("same setting conflicts", now, base, {"home": {"tiles": []}}),
     s("repeating a save succeeds", now, base, {"theme": "dark"}), s("null goes back to recommended", now, now, {"accent": None, "home": None}),
     s("two text sizes changed on two devices", steps(body=17), {}, steps(title=22)), s("the same text size on two devices", steps(body=17), {}, steps(body=16)),
     s("an older app keeps what it does not know", NEW, NEW, {"theme": "light"})]
    before, after = {"theme": "dark"}, {"theme": "light", "accent": "#7b3fe4"}
    u = lambda n, c: {"name": n, "current": c, "before": before, "after": after, "result": undo(c, before, after)}
    undos = [u("plain undo", after), u("later edits stay", {"theme": "light", "accent": "#0c6c90", "shape": {"radius": 2}})]
    return {"mix": [[a, b, p, mix(a, b, p)] for a, b, p in [("#000000", "#ffffff", 50), ("#121517", "#0c6c90", 35), ("#2d3539", "#a9b4b8", 60)]],
            "ink_for": [[c, ink_for(c)] for c in ("#0c6c90", "#c8dccd", "#777777", "#c4540f")],
            "until": [[*x, until(*x)] for x in [("#0c6c90", "#eef1f0", ["#121517"], 5, 0), ("#0c6c90", "#15191b", [W], 5, 0), ("#b8932f", W, ["#5d4e22"], 4.5, 62), ("#777777", W, ["#d8dcdd"], 4.5, 62),
                                                  ("#677073", "#2b2416", ["#faf3e0", "#f3ead2", "#ebdfc0"], 4.5, 0), ("#888888", W, ["#202020", "#e0e0e0"], 4.5, 0)]],
            "resolve": res, "bars": bar, "text": scaled, "agents": discs, "words": words, "screens": screens, "agent_hears": told, "older_app": old_app, "save": saves, "undo": undos}

if __name__ == "__main__":
    for n, d in (("recommended", RECOMMENDED), ("catalog", CATALOG), ("fixtures", fixtures())):
        (HERE / f"{n}.json").write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
