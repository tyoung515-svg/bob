"""Sample requests, answers, events, errors and test cases for WORK-CONTRACT.md. `python3 ref.py write` turns them into
examples.json. Everything here is invented. Times are Sunday 27 December 2026, 10:24 in Jakarta."""
from datetime import date
ALL, DECIDE, PC = ["pc", "approve", "chat"], ["pc", "approve"], ["pc"]
ZONE, NOW, DAY = "Asia/Jakarta", "2026-12-27T10:24:00+07:00", "2026-12-27"
RECIPE, GARDEN, SHELF = "7c1f0b52-3f0e-4b0e-9a55-0d6b6f1c2a01", "7c1f0b52-3f0e-4b0e-9a55-0d6b6f1c2a02", "7c1f0b52-3f0e-4b0e-9a55-0d6b6f1c2a03"
SERVINGS, FILES, BRIEF = "a2b4c6d8-1111-4c1a-8f00-000000000001", "a2b4c6d8-1111-4c1a-8f00-000000000002", "a2b4c6d8-1111-4c1a-8f00-000000000003"
R1, R2, R3 = "req-5b0e1c7a", "req-90c2d418", "req-e1f7a033"
M1, M2 = "d0a1e2f3-2222-4d2b-9e00-000000000001", "d0a1e2f3-2222-4d2b-9e00-000000000002"
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
PAGE = "PCFkb2N0eXBlIGh0bWw+PHRpdGxlPlJlY2lwZSBib3g8L3RpdGxlPjxoMT5SZWNpcGUgYm94PC9oMT4="
T0 = 1798341600000      # 27 December 2026, 10:20 in Jakarta, in milliseconds: seq starts at the server's clock
PAGE_SHA = "6c28d76e3594d5065e60a0299dfd5d97dfed62765bd31601913ade153f2c22d5"
YOU, BUILDER = {"kind": "person", "name": "You"}, {"kind": "agent", "name": "Builder"}

def doing(what, text, since, chat, face): return {"is": what, "text": text, "since": since, "conversation_id": chat, "face_id": face}
WORKING = doing("working", "trying it for 10 people", "2026-12-27T03:20:00+00:00", SERVINGS, "builder")
NEEDS = doing("needs_you", "Delete 14 files?", "2026-12-27T03:22:00+00:00", FILES, "builder")

def entry(id, title, start, minutes, revision, **more):
    return {"id": id, "revision": revision, "title": title, "who": "person", "start": start, "zone": ZONE, "minutes": minutes, "repeat": "none", "every": 1,
        "until": None, "remind": None, "notes": "", "agent": None, "face_id": None, "conversation_id": None, "project_id": None, "project_name": None, "created_by": YOU,
        "created_at": "2026-12-20T02:00:00+00:00", "updated_at": "2026-12-20T02:00:00+00:00", **more}
LUNCH = entry("cal-lunch", "Lunch with grandparents", "2026-12-27T12:30:00+07:00", 90, 41, notes="courtyard table", remind=60)
WATER = entry("cal-water", "Water the seedlings", "2026-12-23T17:00:00+07:00", 0, 38, repeat="daily", every=2, remind=0)
PRICES = entry("cal-prices", "Weekly price check", "2026-12-20T10:00:00+07:00", 30, 36, who="agent", repeat="weekly",
    agent={"team": "balance-budget", "workflow": None, "task": "Compare this week's prices with last week's.", "max_calls": 50})
CAPTIONS = entry("cal-captions", "Captions for new photos", "2026-12-27T08:00:00+07:00", 0, 34, who="agent", repeat="daily", face_id="writer",
    agent={"team": None, "workflow": {"id": "wf-captions", "name": "Photo captions"}, "task": "Write captions for the photos added since yesterday.", "max_calls": 50})
BIRTHDAY = entry("cal-party", "School holiday", "2026-12-31", 0, 39)
def task(id, title, position, revision, **more):
    return {"id": id, "revision": revision, "project_id": RECIPE, "project_name": "Recipe box", "title": title, "notes": "", "due": None, "done_at": None, "position": position,
        "conversation_id": None, "activity": None, "created_by": YOU, "created_at": "2026-12-22T02:00:00+00:00", "updated_at": "2026-12-22T02:00:00+00:00", **more}
SPOONS = task("task-spoons", "Round to spoons and cups", 1, 40, conversation_id=SERVINGS, activity=WORKING)
SHOPPING = task("task-shopping", "Shopping list for the week", 2, 42, due="2026-12-31")
BRACKETS = task("task-brackets", "Order shelf brackets", 1, 37, project_id=SHELF, project_name="Shelf cut list", due="2026-12-27T15:00:00+07:00")
LATE = task("task-photos", "Pick photos for the shelf page", 2, 35, project_id=SHELF, project_name="Shelf cut list", due="2026-12-25")
APP = {"id": "app-recipe", "revision": 43, "name": "Recipe box", "kind": "app", "status": "ready", "summary": "Family recipes that change with the number of people.",
    "icon": None, "url": None, "page": None, "project_id": RECIPE, "project_name": "Recipe box", "opens": "anywhere", "app": {"conversation_id": SERVINGS, "path": "recipe-box.html", "updated_at": "2026-12-27T03:21:00+00:00"},
    "picture_sha256": PAGE_SHA, "used_at": "2026-12-26T11:00:00+00:00", "activity": WORKING, "created_by": BUILDER,
    "created_at": "2026-12-18T08:00:00+00:00", "updated_at": "2026-12-27T03:21:00+00:00"}
TOOL = {**APP, "id": "app-cutlist", "revision": 21, "name": "Cut list", "kind": "tool", "summary": "Works out boards with the least waste.", "project_id": SHELF, "project_name": "Shelf cut list", "opens": "pc",
    "app": None, "picture_sha256": None, "used_at": None, "activity": None, "created_by": YOU, "updated_at": "2026-12-19T08:00:00+00:00"}
def chat(id, title, face, project, at, words, **more):
    return {"running": False, "id": id, "title": title, "face_id": face, "model_preference": None, "backend_preference": None, "profile": None, "locale": None,
        "project_id": project, "project_name": "Recipe box" if project else None, "updated_at": at, "last_message_preview": words, "unread": False, "activity": None, **more}
CHATS = [chat(SERVINGS, "Change servings", "builder", RECIPE, "2026-12-27T03:20:00+00:00", "Make it work for any number of people.", running=True, activity=WORKING),
         chat(BRIEF, "Morning brief", "assistant", None, "2026-12-27T00:30:00+00:00", "Three things today, and rain after four.", unread=True)]
def project(id, name, column, position, **more):
    return {"id": id, "name": name, "description": None, "priority": None, "default_face_id": "builder", "default_backend": None, "updated_at": "2026-12-27T03:20:00+00:00", "conversation_count": 2,
        "board_column": column, "board_position": position, "due": None, "tasks": {"open": 0, "done": 0}, "next_task": None, "faces": ["builder"], "activity": None, **more}
BOX = project(RECIPE, "Recipe box", "in_progress", 2, priority="high", due="2026-12-31", tasks={"open": 3, "done": 1}, next_task={"id": "task-spoons", "title": "Round to spoons and cups"}, activity=WORKING)
PLANTS = project(GARDEN, "Garden planner", "in_progress", 1, due="2026-12-29", activity=NEEDS)
FULL = {"user_id": "sam", "instructions": None, "is_archived": False, "created_at": "2026-12-18T08:00:00+00:00"}
def ran(id, title, face, start, end, status, text): return {"id": id, "run_kind": "team", "title": title, "face_id": face, "started_at": start, "ended_at": end, "status": status, "text": text,
    "conversation_id": None, "project_id": None, "project_name": None, "activity": None}
DATA = {"entries": [LUNCH, WATER, PRICES, BIRTHDAY, CAPTIONS], "entry_runs": [{"entry_id": "cal-prices", "date": "2026-12-20", "run_id": "run-1207"}, {"entry_id": "cal-captions", "date": DAY, "proposal_id": "prop-88"}], "tasks": [SPOONS, SHOPPING, BRACKETS, LATE],
    "runs": [ran("run-1301", "Photo captions", "writer", "2026-12-26T21:14:00+00:00", "2026-12-26T22:20:00+00:00", "completed", "48 captions written."),
             ran("run-1302", "Newsletter draft", "writer", "2026-12-26T22:40:00+00:00", "2026-12-26T22:41:00+00:00", "failed", "The model stopped answering."),
             ran("run-1303", "Balcony planters", "scout", "2026-12-27T03:18:00+00:00", None, "running", None)],
    "timers": [{"id": "timer-22", "title": "Look at the tomato prices again", "next_due_at": "2026-12-27T14:00:00+00:00", "state": "planned", "conversation_id": BRIEF, "face_id": "assistant"}],
    "chats": [{"id": SERVINGS, "title": "Change servings", "face_id": "builder", "conversation_id": SERVINGS, "project_id": RECIPE, "project_name": "Recipe box", "since": WORKING["since"], "activity": WORKING}]}

def build(ref):
    now, sunday = ref.at(NOW), date.fromisoformat(DAY)
    def stamped(answer): return {**answer, "stamp": "s-" + format(sum(map(ord, repr(answer))) % 0xfffff, "05x")}      # any text that changes with the answer
    def page(items, limit=50, **more): return stamped({"items": items, "limit": limit, "offset": 0, "total": len(items), **more})
    def full(items): return {e["id"]: e for e in DATA["entries"] if any(i["kind"] == "entry" and i["id"] == e["id"] for i in items)}
    routes, frames, errors, cases = [], [], [], []
    def route(op, new, who, call, answer, body=None, status=200, note=None):
        method, path = call.split(" ", 1)
        routes.append({"op": op, "is": new, "who": who, "method": method, "path": path, "body": body, "status": status, "answer": answer, **({"note": note} if note else {})})
    def frame(way, value, note=None): frames.append({"from": way, "frame": value, **({"note": note} if note else {})})
    def error(call, body, status, code, detail, **more):
        method, path = call.split(" ", 1)
        errors.append({"method": method, "path": path, "body": body, "status": status, "answer": {"error": {"code": code, "detail": detail}, **more}})
    def case(rule, name, expect, **given): cases.append({"rule": rule, "name": name, "input": given, "expect": expect})

    # ------------------------------------------------------------ live replies and unread
    def live(kind, seq, request=R1, chat=SERVINGS, **more): return {"type": kind, "conversation_id": chat, "request_id": request, "turn_origin": "owner", "seq": seq, **more}
    done = [{"n": 1, "tool": "fs_read", "text": "Read a project file", "since": "2026-12-27T03:20:04+00:00", "ms": 900, "ok": True}]
    going = {"n": 2, "tool": "fs_edit", "text": "Changing a project file", "since": "2026-12-27T03:23:49+00:00", "ms": None, "ok": None}
    frame("app", {"type": "follow", "chats": [SERVINGS]}, "at connect, when the open chat changes, and for Check again")
    frame("bob", {"type": "following", "chats": [SERVINGS], "running": [{"conversation_id": SERVINGS, "request_id": R1}], "offers": ["calendar.list", "library.list", "projects.board", "projects.list", "today"]}, "a reply not listed under running has ended. offers: every op here that this server has, shortened in this example")
    frame("bob", live("reply_so_far", T0 + 7, face_id="builder", started_at="2026-12-27T03:20:00+00:00", updated_at="2026-12-27T03:23:50+00:00", text="The servings button now ", steps=[*done, going], question=None), "always the first frame of a reply on a connection; text is what is not saved as a message yet")
    frame("bob", live("reply_so_far", T0 + 240000, R3, BRIEF, face_id="assistant", started_at="2026-12-27T03:24:00+00:00", updated_at="2026-12-27T03:24:00+00:00", text=None, steps=[], question=None), "a chat not in chats: text is null")
    frame("bob", live("chunk", T0 + 8, content="changes every amount."))
    frame("bob", live("tool_activity", T0 + 9, phase="start", n=2, tool="fs_edit", step=going["text"], since=going["since"]), "to phones, without args and preview")
    frame("bob", live("tool_activity", T0 + 10, phase="result", n=2, tool="fs_edit", ok=True, elapsed_ms=400, step="Changed a project file", since=going["since"]), "same n: replaces the running step")
    frame("bob", live("error", T0 + 11, code="upstream_error", message="The model stopped answering, trying again."), "no final: the reply goes on")
    frame("bob", live("message_complete", T0 + 12, message_id=M2, tokens_in=5200, tokens_out=410, elapsed_ms=48000, step_extensions=0, final=True), 'stopped_reason is "user" after Stop, "signed_out" after signing out')
    frame("bob", live("message_complete", T0 + 260000, message_id=M2, stopped_reason=None, final=True), "the answer to a message sent again after its reply ended: no text, read the messages. message_id is null when there is no reply")
    frame("bob", live("generation_stopped", T0 + 13, code="superseded", final=True), "cut by Send now or by a message without when_busy")
    frame("bob", live("error", T0 + 3, code="core_restarting", message="The model service refused the connection.", final=True))
    frame("app", {"type": "message", "conversation_id": SERVINGS, "content": "Also make the text bigger.", "face_id": "builder", "request_id": R2, "when_busy": "queue"})
    frame("bob", {"type": "queued", "code": "turn_queued", "message": "Bob is working; your message is queued for the next turn.", "conversation_id": SERVINGS, "request_id": R2, "position": 1})
    frame("app", {"type": "stop_generation", "conversation_id": SERVINGS, "request_id": R1})
    frame("bob", {"type": "generation_stopped", "code": "stopped", "conversation_id": SERVINGS, "request_id": R1}, "only says Stop was heard; the final frame follows")
    frame("bob", {"type": "error", "code": "no_active_generation", "message": "No active generation to stop", "conversation_id": SERVINGS, "request_id": R1}, "that reply had already ended; nothing else was stopped")
    frame("bob", {"type": "reply_suggestion", "conversation_id": SERVINGS, "message_id": M2, "text": "Now add a button for half portions.", "send": True})
    def changed(kind, id, revision, summary, who=YOU, change=None): return {"type": "work_changed", "kind": kind, "id": id, "revision": revision, "author": who["name"], "author_kind": who["kind"], "summary": summary, "change_id": change}
    frame("bob", changed("project", RECIPE, 44, "Moved Recipe box to Review", change=311))
    frame("bob", changed("task", "task-shopping", 45, "Shopping list for the week is due Thursday", BUILDER, 312))
    frame("bob", changed("calendar", "cal-lunch", 46, "Lunch with grandparents moved to 1:00 PM", change=313))
    frame("bob", changed("app", "app-recipe", 47, "Renamed Recipe box", change=314))
    frame("bob", changed("chat", BRIEF, None, "Read on another device"), "read, created, renamed, archived, moved to a project, or the model changed")
    frame("bob", changed("queue", SERVINGS, None, "A waiting message changed"), "id is the chat")
    frame("bob", {"type": "waiting_changed"}, "existing: Needs you, runs and decisions; now also sent to PCs that follow")
    waiting = {"request_id": R2, "conversation_id": SERVINGS, "content": "Also make the text bigger.", "face_id": "builder", "position": 1, "mine": True, "created_at": "2026-12-27T03:23:00+00:00"}
    other = {**waiting, "request_id": R3, "content": "And a dark version.", "position": 2, "mine": False}
    agents = [{"face_id": c["face_id"], "chats": 1, "working": int(c["running"]), "unread": int(c["unread"]), "needs_you": 0, "newest": c} for c in CHATS]
    route("queue.list", "new", ALL, f"GET /conversations/{SERVINGS}/queued", page([waiting, other], 20))
    route("queue.change", "new", ALL, f"PATCH /conversations/{SERVINGS}/queued/{R2}", {"item": {**waiting, "content": "Also make the text much bigger."}}, {"content": "Also make the text much bigger."})
    route("queue.change", "new", ALL, f"PATCH /conversations/{SERVINGS}/queued/{R2}", {"item": waiting}, {"now": True}, note="Send now: goes first and stops the current reply")
    route("queue.remove", "new", ALL, f"DELETE /conversations/{SERVINGS}/queued/{R2}", {"removed": True, "request_id": R2}, note="may be repeated")
    route("conversations.list", "changed", ALL, "GET /conversations?limit=50&offset=0", page(CHATS, agents=agents), note="new: the fields after project_id, total, stamp, and agents on the first page without filters")
    route("conversations.list", "changed", ALL, "GET /conversations?face_id=assistant&unread=1&limit=50&offset=0", page(CHATS[1:]), note="new filters: face_id, unread, running, needs_you, project_id, q; they combine")
    route("conversations.list", "changed", ALL, "GET /conversations?limit=50&offset=0&known=s-1a2b3", {"stamp": "s-1a2b3", "unchanged": True}, note="every list and page answers like this when nothing changed")
    route("conversations.list", "changed", ALL, f"GET /conversations?project_id={RECIPE}&limit=50&offset=0", page(CHATS[:1]), note="one project's chats")
    route("conversations.seen", "new", ALL, f"PUT /conversations/{BRIEF}/seen", {"conversation_id": BRIEF, "unread": False}, {"message_id": M1})
    route("conversations.seen", "new", ALL, f"PUT /conversations/{BRIEF}/seen", {"conversation_id": BRIEF, "unread": True}, {"message_id": None}, note="marks the chat unread")
    said = {"id": M2, "role": "assistant", "content": "The servings button now changes every amount.",
        "created_at": "2026-12-27T03:24:10+00:00", "metadata": {"request_id": R1, "steps": done, "suggestion": {"v": 1, "text": "Now add a button for half portions.", "send": True, "at": "2026-12-27T03:24:12+00:00"}}}
    route("messages.page", "changed", ALL + ["agent"], f"GET /conversations/{SERVINGS}/messages?limit=1", {"items": [said], "has_more": True}, note="new inside metadata: steps, suggestion, not_answered")
    route("conversations.get", "changed", ALL, f"GET /conversations/{SERVINGS}?full=1", stamped({**CHATS[0], "user_id": "sam", "is_archived": False, "project": {"id": RECIPE, "name": "Recipe box", "board_column": "in_progress", "due": "2026-12-31"},
        "app": APP, "model": {"name": "Fjord Flash", "automatic": False}, "queued": [waiting, other], "messages": [said], "has_more": True}), note="everything a chat screen needs in one answer; without full=1 it is as today")
    route(None, "changed", ["approve", "chat"], "GET /channel/waiting", {"items": [{"kind": "question", "id": "q-14", "status": "pending", "conversation_id": FILES, "summary": "Which photos should I keep?", "decidable": True, "data": {"summary": "Which photos should I keep?", "choices": ["The sharp ones", "All of them"], "expires_at": 1798342800.0},
        "at": 1798341720.0, "chat": {"id": FILES, "title": "Tidy the photos", "face_id": "builder"}, "needs_you": True}]}, note="chat and needs_you are new; the rest is as today, about included")

    # ------------------------------------------------------------ board, tasks
    route("projects.list", "changed", ALL, "GET /projects?limit=100&offset=0", page([PLANTS, BOX, project(SHELF, "Shelf cut list", None, None, tasks={"open": 2, "done": 0}, due="2026-12-25", next_task={"id": "task-brackets", "title": "Order shelf brackets"})], 100), note="board_column null: never placed, drawn at the end of Backlog. priority: high, medium, low or null")
    route("projects.board", "new", DECIDE, f"PATCH /projects/{RECIPE}/board", {"id": RECIPE, "board_column": "review", "board_position": 1, "revision": 44, "change_id": 311}, {"column": "review", "before_id": None})
    route("projects.merge", "new", DECIDE, f"POST /projects/{SHELF}/merge", {"item": {**BOX, "description": "Meals and shelves."}, "change_id": 312}, {"into": RECIPE, "description": "Meals and shelves."}, note="the project in the path is archived, what it had follows; item is the one it went into. Without a text of your own, both are kept. One work.undo brings both back")
    route("projects.list", "changed", ALL, "GET /projects?q=trip&limit=100&offset=0", page([], 100), note="nothing found, or a new account")
    route("tasks.list", "new", ALL, f"GET /tasks?project_id={RECIPE}&done=false&limit=50&offset=0", page([SPOONS, SHOPPING]))
    bigger = task("5f0c7a90-6a0f-4a43-9a7e-2f5f3b1d7c10", "Bigger text while cooking", 3, 48, created_at="2026-12-27T03:24:00+00:00", updated_at="2026-12-27T03:24:00+00:00")
    route("tasks.create", "new", DECIDE, "POST /tasks", {"item": bigger, "change_id": 315}, {"id": bigger["id"], "title": bigger["title"], "project_id": RECIPE}, 201, "the same id again answers 200 with the item as it is now")
    route("tasks.change", "new", DECIDE, "PATCH /tasks/task-shopping", {"item": {**SHOPPING, "revision": 49, "done_at": "2026-12-27T03:24:30+00:00"}, "change_id": 316}, {"revision": 42, "done": True})
    route("tasks.change", "new", DECIDE, "PATCH /tasks/task-shopping", {"item": {**SHOPPING, "revision": 50, "position": 1}, "change_id": 317}, {"before_id": "task-spoons"}, note="order: last one wins, no revision needed")
    route("tasks.delete", "new", DECIDE, "DELETE /tasks/task-shopping", {"deleted": True, "id": "task-shopping", "change_id": 318})
    route("work.undo", "new", DECIDE, "POST /work/undo", {"kind": "task", "item": {**SHOPPING, "revision": 52}, "left": [], "change_id": 319}, {"change_id": 318}, note="left: fields someone changed later, which stay")

    # ------------------------------------------------------------ calendar, Today
    items, two = ref.calendar(DATA, date(2026, 12, 30), date(2026, 12, 31), ZONE, now), (date(2026, 12, 30), date(2026, 12, 31))
    route("calendar.list", "new", ALL, "GET /calendar?from=2026-12-30&to=2026-12-31&zone=Asia/Jakarta&limit=200&offset=0", page(items, 200, **{"from": "2026-12-30", "to": "2026-12-31", "zone": ZONE, "days": ref.dots(DATA, *two, ZONE, now), "entries": full(items)}))
    route("calendar.list", "new", ALL, "GET /calendar?from=2026-12-30&to=2026-12-31&zone=Asia/Jakarta&kind=entry&limit=200&offset=0", page([i for i in items if i["kind"] == "entry"], 200, **{"from": "2026-12-30", "to": "2026-12-31", "zone": ZONE, "days": ref.dots(DATA, *two, ZONE, now), "entries": full(items)}), note="for reminders; days always counts everything")
    screen = ref.today(DATA, sunday, ZONE, now)
    route("today", "new", ALL, f"GET /today?date={DAY}&zone=Asia/Jakarta&week_from={DAY}", stamped({**screen, "entries": full(screen["items"])}))
    nothing = ref.today({}, sunday, ZONE, now)
    route("today", "new", ALL, f"GET /today?date={DAY}&zone=Asia/Jakarta", stamped({**nothing, "entries": {}}), note="a new account; week_from missing: the week starts on date")
    call = entry("0c9f7e52-92f7-4b53-9f27-57f4a0c1e001", "Family call", "2026-12-27T19:00:00+07:00", 45, 53, remind=10, created_at="2026-12-27T03:24:00+00:00", updated_at="2026-12-27T03:24:00+00:00")
    route("calendar.create", "new", DECIDE, "POST /calendar", {"item": call, "change_id": 320}, {k: call[k] for k in ("id", "title", "start", "zone", "minutes", "remind")}, 201)
    route("calendar.change", "new", DECIDE, "PATCH /calendar/cal-lunch", {"item": {**LUNCH, "revision": 54, "start": "2026-12-27T13:00:00+07:00"}, "change_id": 321}, {"revision": 41, "start": "2026-12-27T13:00:00+07:00"})
    route("calendar.change", "new", DECIDE, "PATCH /calendar/cal-water", {"item": {**WATER, "revision": 55, "until": "2026-12-31"}, "change_id": 322}, {"revision": 38, "until": "2026-12-31"}, note="ends the repeats, keeps the past ones")
    route("calendar.delete", "new", DECIDE, "DELETE /calendar/cal-water", {"deleted": True, "id": "cal-water", "change_id": 323}, note="removes all its repeats")
    route("calendar.run", "new", DECIDE, "POST /calendar/cal-prices/run", {"state": "ran", "run_id": "run-1304", "proposal_id": None, "date": DAY}, {"date": DAY}, note="a team; the same day again answers the same run")
    route("calendar.run", "new", DECIDE, "POST /calendar/cal-captions/run", {"state": "waiting", "run_id": None, "proposal_id": "prop-88", "date": DAY}, {"date": DAY}, note="a workflow waits under Needs you first")
    route("calendar.run", "new", PC, "POST /calendar/cal-captions/run", {"state": "ran", "run_id": "run-1305", "proposal_id": None, "date": DAY}, {"date": DAY, "run_id": "run-1305"}, note="the PC started it itself, after needs_pc, and records it")
    route("conversations.waking.timer.cancel", "today", ALL, f"DELETE /conversations/{BRIEF}/waking/timers/timer-22", {"timer_id": "timer-22", "state": "cancelled", "cancelled_pending": 0, "already_running": False})

    # ------------------------------------------------------------ library, apps
    route("library.list", "new", ALL, "GET /library?kind=app&limit=50&offset=0", page([APP]))
    route("library.list", "new", ALL, "GET /library?limit=50&offset=0", page([APP, TOOL]))
    route("library.list", "new", ALL, "GET /library?kind=workflow&limit=50&offset=0", page([]), note="nothing there, or a new account")
    route("library.create", "new", DECIDE, "POST /library", {"item": TOOL, "change_id": 324}, {"id": "app-cutlist", "name": "Cut list", "kind": "tool", "status": "ready", "summary": TOOL["summary"], "project_id": SHELF, "has_command": True}, 201, "has_command: only a PC sends it")
    route("library.change", "new", DECIDE, "PATCH /library/app-recipe", {"item": {**APP, "revision": 56, "name": "Family recipes"}, "change_id": 325}, {"revision": 43, "name": "Family recipes"})
    route("library.change", "new", DECIDE, "PATCH /library/app-recipe", {"item": {**APP, "used_at": "2026-12-27T03:24:00+00:00"}, "change_id": None}, {"used_at": "2026-12-27T03:24:00+00:00"}, note="sent on opening: only moves forward, no event, no revision")
    route("library.change", "changed", DECIDE, "PATCH /library/app-cutlist", {"item": {**TOOL, "revision": 57, "url": "https://cuts.example.com/shelf", "opens": "anywhere"}, "change_id": 327}, {"url": "cuts.example.com/shelf"}, note="url: a website, opened inside Bob. An app has a url or a page; setting the one clears the other and answers note. An old item with one address in its summary has found_url")
    route("library.change", "changed", DECIDE, "PATCH /library/app-recipe", {"id": "app-recipe", "saved": {"rev": 4, "size": 18}}, {"saved": {"set": {"servings": "6", "seen": "[1,2]"}, "remove": ["draft"]}}, note="saved, always alone: what was typed in the page. Only what changed; no event, no revision, no undo")
    route("library.delete", "new", DECIDE, "DELETE /library/app-cutlist", {"deleted": True, "id": "app-cutlist", "change_id": 326}, note="the project and its files stay")
    route("library.picture", "new", ALL, "GET /library/app-recipe/picture", {"sha256": PAGE_SHA, "mime": "image/png", "bytes_b64": PIXEL}, note="of the page with this sha256; keep it until picture_sha256 changes")
    route("library.picture_set", "new", DECIDE, "PUT /library/app-recipe/picture", {"picture_sha256": PAGE_SHA}, {"sha256": PAGE_SHA, "mime": "image/png", "bytes_b64": PIXEL}, note="sha256 comes from provenance of the page that was drawn")
    shown = {"path": "recipe-box.html", "mime": "text/html", "bytes_b64": PAGE, "size": 59, "truncated": False, "provenance": {"source": "workspace", "modified_at": 1798341660.0, "sha256": PAGE_SHA}}
    route("builder.preview", "changed", ALL, "POST /api/builder/preview", {**shown, "saved": {"rev": 4, "store": {"servings": "6", "seen": "[1,2]"}}}, {"contract_version": 2, "library_id": "app-recipe"}, note="opens the app, also when its chat was archived. A website comes as a small page with a link and without saved")
    route("builder.preview", "today", ALL, "POST /api/builder/preview", shown, {"contract_version": 2, "conversation_id": SERVINGS, "path": "recipe-box.html"}, note="opened to phones, for a page made in the open chat")
    route("builder.project.result", "today", ALL, "POST /api/builder/project.result", {"project_id": RECIPE, "conversation_id": SERVINGS, "path": "recipe-box.html"}, {"contract_version": 2, "project_id": RECIPE}, note="opened to phones")

    # ------------------------------------------------------------ projects
    rows = [{"name": "recipe-box.html", "path": "recipe-box.html", "dir": False, "size": 48211, "modified_at": "2026-12-27T03:21:00+00:00"}, {"name": "photos", "path": "photos", "dir": True, "size": 0, "modified_at": "2026-12-25T09:00:00+00:00"}]
    route("projects.get", "changed", ALL, f"GET /projects/{RECIPE}?full=1", stamped({**BOX, **FULL, "app": APP, "task_items": [SPOONS, SHOPPING], "chats": CHATS[:1], "files": {"attachment_id": "folder-12", "items": rows, "more": False}}), note="without full=1 the answer is as today")
    bare = project(SHELF, "Shelf cut list", None, None, faces=[], conversation_count=0)
    route("projects.get", "changed", ALL, f"GET /projects/{SHELF}?full=1", stamped({**bare, **FULL, "app": None, "task_items": [], "chats": [], "files": None}), note="a new project; files null: it has no folder. An empty folder has items []")
    new = "7c1f0b52-3f0e-4b0e-9a55-0d6b6f1c2a09"
    route("projects.create", "changed", DECIDE, "POST /projects", {"id": new, "name": "Weekend trip", "description": None, "default_face_id": "planner", "default_backend": None, "priority": "medium", "updated_at": "2026-12-27T03:24:00+00:00", **FULL, "created_at": "2026-12-27T03:24:00+00:00", "change_id": 326}, {"id": new, "name": "Weekend trip", "default_face_id": "planner", "board_column": "planned", "priority": "medium"}, 201, "id, board_column and priority are new and optional")
    route("projects.update", "today", DECIDE, f"POST /projects/{new}", {"id": new, "name": "Lake trip", "description": None, "default_face_id": "planner", "default_backend": None, "priority": None, "updated_at": "2026-12-27T03:25:00+00:00", **FULL, "change_id": 327}, {"name": "Lake trip", "priority": None}, note="opened to phones. priority: high, medium, low, or null for none")
    route("projects.delete", "today", DECIDE, f"DELETE /projects/{new}", {"status": "archived", "project_id": new, "change_id": 328}, note="opened to phones; may be repeated")
    route("projects.restore", "new", DECIDE, f"POST /projects/{new}/restore", {"status": "restored", "project_id": new, "change_id": 329}, note="may be repeated")
    fresh = "a2b4c6d8-1111-4c1a-8f00-000000000009"
    route("conversations.create", "changed", ALL, "POST /conversations", {"id": fresh, "user_id": "sam", "title": "Packing list", "face_id": "planner", "model_preference": None, "backend_preference": None, "project_id": RECIPE, "updated_at": "2026-12-27T03:24:00+00:00", "is_archived": False},
        {"id": fresh, "title": "Packing list", "face_id": "planner", "project_id": RECIPE}, 201, "id is new; phones may now send id and project_id")
    plain_chat = {"id": SERVINGS, "user_id": "sam", "title": CHATS[0]["title"], "face_id": "builder", "model_preference": None, "backend_preference": None, "project_id": None, "updated_at": NOW, "is_archived": False}
    route("conversations.create", "today", ALL + ["agent"], "POST /conversations", plain_chat, {"title": plain_chat["title"], "face_id": "builder"}, 201, "the server chooses the id")
    route("conversations.get", "today", ALL + ["agent"], f"GET /conversations/{SERVINGS}", {**plain_chat, "running": False, "profile": None, "locale": None})
    route("conversations.assign_project", "today", DECIDE, f"POST /conversations/{BRIEF}/project", {"id": BRIEF, "user_id": "sam", "title": "Morning brief", "face_id": "assistant", "model_preference": None, "backend_preference": None, "project_id": RECIPE, "updated_at": "2026-12-27T03:24:00+00:00", "is_archived": False}, {"project_id": RECIPE}, note="opened to phones; its own answer is unchanged")
    route("files.roots", "changed", ALL, "GET /files/roots", {"items": [{"attachment_id": "folder-12", "project_id": RECIPE, "label": "Recipe box", "read_only": True}]}, note="opened to phones")
    route("files.list", "changed", ALL, "POST /files/list", {"items": rows, "next_cursor": None}, {"attachment_id": "folder-12", "path": ""}, note="opened to phones; modified_at is new")
    route("files.read", "changed", ALL, "POST /files/read", {"content": "Tomato soup\n", "encoding": "utf-8", "revision": "9b7c", "truncated": False, "next_offset": None}, {"attachment_id": "folder-12", "path": "kitchen-notes.md", "offset": 0, "max_bytes": 65536}, note="opened to phones; its own answer is unchanged")

    # ------------------------------------------------------------ decided today, models, import
    route("decided.list", "new", ALL, f"GET /decided?date={DAY}&zone=Asia/Jakarta&limit=50&offset=0", page([
        {"kind": "builder", "id": "b-77", "title": "Change field-guide.md?", "decision": "approved", "answer": None, "at": "2026-12-27T02:48:00+00:00", "conversation_id": FILES, "chat_title": "Tidy the photos", "face_id": "builder"},
        {"kind": "question", "id": "q-12", "title": "Which day suits everyone?", "decision": "answered", "answer": "Tuesday, 6:00 PM", "at": "2026-12-27T02:10:00+00:00", "conversation_id": BRIEF, "chat_title": "Morning brief", "face_id": "assistant"}]), note="kind: approval, question, builder or job; without a chat the last three are null")
    route("decided.open", "new", ALL, "GET /decided?id=question:q-12", page([
        {"kind": "question", "id": "q-12", "title": "Which day suits everyone?", "decision": "answered", "answer": "Tuesday, 6:00 PM", "at": "2026-12-27T02:10:00+00:00", "conversation_id": BRIEF, "chat_title": "Morning brief", "face_id": "assistant",
         "about": {"title": "Which day suits everyone?", "says": "Which day suits everyone?", "facts": []}, "data": {"summary": "Which day suits everyone?", "choices": ["Tuesday, 6:00 PM", "Thursday, 7:00 PM"], "expires_at": None}, "result": "Assistant went on with your answer.", "message_id": "a2b4c6d8-3333-4c1a-8f00-000000000009"}]),
        note="one decision in full, however old; about and data are what the waiting item had; result and message_id are null when Bob does not know")
    def model(backend, model, name, where, reason=None): return {"backend": backend, "model": model, "label": f"{backend} / {name}", "available": reason is None, "reason": reason, "name": name, "where": where}
    fjord, tern, cedar = model("fjord", "fjord-flash", "Fjord Flash", "online"), model("tern", "tern-max", "Tern Max", "online", "This subscription has ended."), model("local", "cedar-8b", "Cedar 8B", "home")
    picked = {"backend": "fjord", "model": "fjord-flash", "source": "conversation", "label": "fjord / Fjord Flash", "reason": None, "name": "Fjord Flash"}
    picker = {"face_id": "builder", "effective": picked, "automatic": {**picked, "source": "default"}, "choices": [fjord, tern, cedar], "effort": {"choices": ["low", "medium", "high"], "value": None}}
    route("conversations.preferences.get", "changed", ALL, f"GET /conversations/{SERVINGS}/preferences", picker, note="new: name, where, automatic; reason is a plain sentence")
    route("conversations.preferences.update", "changed", ALL, f"PATCH /conversations/{SERVINGS}/preferences", {**picker, "effective": {**picked, "backend": "local", "model": "cedar-8b", "label": "local / Cedar 8B", "name": "Cedar 8B"}, "effort": {"choices": [], "value": None}}, {"model": {"backend": "local", "model": "cedar-8b"}})
    route("conversations.preferences.update", "today", ALL, f"PATCH /conversations/{SERVINGS}/preferences", {**picker, "effort": {"choices": ["low", "medium", "high"], "value": "high"}}, {"effort": "high"}, note="null: the model's own default; model null: Automatic")
    old = {"id": "cal-old", "title": "Bins out", "who": "person", "date": "2026-11-02", "start": "19:30", "minutes": 15, "repeat": "weekly", "notes": "", "agent": None, "runs": [], "created_at": "2026-11-02T04:00:00Z"}
    bad = {**old, "id": "cal-bad", "date": "soon"}
    files = {"zone": ZONE, "calendar": [old, bad, {**old, "id": "cal-lunch"}], "board": {"columns": {SHELF: "doing", RECIPE: "done", "gone": "done"}, "order": [SHELF, RECIPE]},
        "library": [{"id": "app-old", "name": "Bin days", "kind": "tool", "status": "ready", "summary": "", "command": "C:\\tools\\bins.exe", "folder": "C:\\tools", "project_id": None, "launch": "command", "sketch_id": None, "launches": 3, "last_launched": None, "created_at": "2026-11-05T04:00:00Z"}]}
    held = {"ids": ["cal-lunch"], "projects": {SHELF: None, RECIPE: "in_progress"}, "pages": {}}
    moved = {"calendar": [{"id": "cal-old", "title": "Bins out", "who": "person", "start": "2026-11-02T19:30:00+07:00", "zone": ZONE, "minutes": 15, "repeat": "weekly", "every": 1, "until": None, "remind": None, "notes": "", "agent": None, "created_at": "2026-11-02T04:00:00Z"}], "entry_runs": [],
        "library": [{"id": "app-old", "name": "Bin days", "kind": "tool", "status": "ready", "summary": "", "project_id": None, "has_command": True, "created_at": "2026-11-05T04:00:00Z", "used_at": None}],
        "board": [{"id": SHELF, "column": "in_progress"}], "kept": [{"kind": "calendar", "id": "cal-lunch"}, {"kind": "board", "id": RECIPE}],
        "skipped": [{"kind": "calendar", "id": "cal-bad", "why": "This entry could not be read."}, {"kind": "board", "id": "gone", "why": "That project is gone."}]}
    route("work.import", "new", PC, "POST /work/import", {"moved": {"calendar": 1, "board": 1, "library": 1}, "kept": moved["kept"], "skipped": moved["skipped"]}, {"device": "Desk PC", **files})

    # ------------------------------------------------------------ what a person can run into
    error("PATCH /tasks/task-shopping", {"revision": 40, "title": "Groceries"}, 409, "changed", "This was changed on another device. Nothing in this request was saved.", fields=["title"], item={**SHOPPING, "title": "Weekly shopping", "revision": 57})
    error("PATCH /tasks/task-gone", {"revision": 3, "done": True}, 404, "not_found", "This was deleted or never existed.")
    error("POST /tasks", {"id": "task-gone", "title": "Groceries"}, 409, "id_taken", "This was added before and then deleted. Add it again as a new one.")
    error("POST /tasks", {"id": "task-new", "title": "  "}, 422, "invalid_args", "Give it a title.", field="title")
    error("POST /tasks", {"id": "task-new", "title": "Buy basil", "project_id": GARDEN}, 422, "invalid_args", "That project was not found.", field="project_id")
    error(f"PATCH /projects/{RECIPE}/board", {"column": "later"}, 422, "invalid_args", "Choose Backlog, Planned, In progress, Review or Done.", field="column")
    error("POST /calendar", {"id": "cal-x", "title": "Call", "start": "2026-02-30T09:00:00+07:00", "zone": ZONE, "minutes": 30}, 422, "invalid_args", "That date does not exist.", field="start")
    error("GET /calendar?from=2026-01-01&to=2026-12-31&zone=Asia/Jakarta", None, 422, "invalid_args", "Ask for 62 days at most.", field="to")
    error("GET /today?date=2026-12-27&zone=Jakarta", None, 422, "invalid_args", "The time zone is not known.", field="zone")
    error("POST /calendar/cal-lunch/run", {"date": DAY}, 422, "invalid_args", "Nothing to run: this entry has no agent task.")
    error("POST /calendar/cal-prices/run", {"date": "2026-12-28"}, 422, "invalid_args", "This entry does not come on that day.", field="date")
    error("POST /calendar/cal-prices/run", {"date": DAY}, 409, "cannot_run", "That team is not available right now.")
    error("POST /calendar/cal-captions/run", {"date": DAY}, 409, "needs_pc", "Open this on your PC once to choose what it may use.")
    error(f"PATCH /conversations/{SERVINGS}/queued/{R2}", {"content": "Never mind"}, 409, "already_started", "Bob has already started on this message.")
    error(f"PATCH /conversations/{SERVINGS}/queued/{R3}", {"content": "Never mind"}, 403, "channel_not_allowed", "This phone can only change its own messages.")
    error(f"PATCH /conversations/{SERVINGS}/queued/{R2}", {"content": "Never mind"}, 404, "not_found", "This message was removed or never waited here.")
    error("PUT /library/app-recipe/picture", {"sha256": PAGE_SHA, "mime": "image/png", "bytes_b64": "..."}, 413, "too_large", "The picture is too large. 180 KB at most.")
    error("PUT /library/app-recipe/picture", {"sha256": "0" * 64, "mime": "image/png", "bytes_b64": PIXEL}, 409, "changed", "The page has changed since this picture was made.")
    error("PATCH /library/app-cutlist", {"url": "my cut list"}, 422, "url_not_valid", "This is not a web address. Paste the whole link.", field="url")
    error("PATCH /library/app-recipe", {"saved": {"set": {"photo": "too much"}}}, 413, "saved_too_large", "This app has no room left for more data.")
    error("GET /library/app-cutlist/picture", None, 404, "not_found", "There is no picture yet.")
    error("POST /api/builder/preview", {"contract_version": 2, "library_id": "app-recipe"}, 404, "not_found", "This page is no longer there.")
    error("POST /work/undo", {"change_id": 311}, 409, "nothing_to_undo", "Someone changed this again since. Nothing was put back.")
    error("PATCH /tasks/task-shopping", {"revision": 42, "done": True}, 403, "channel_not_allowed", "This phone can look but not change this.")
    error("POST /work/import", {"device": "Pixel 9"}, 403, "channel_not_allowed", "This action is not available from this channel.")
    error("GET /today?date=2026-12-27&zone=Asia/Jakarta", None, 503, "unavailable", "Bob cannot read your calendar right now. Try again in a moment.")
    error(f"PATCH /conversations/{SERVINGS}/preferences", {"model": {"backend": "tern", "model": "tern-max"}}, 400, "invalid_pin", "This subscription has ended.")
    error(f"PATCH /conversations/{SERVINGS}/preferences", {"effort": "high"}, 409, "preferences_changed", "These preferences changed. Open the menu and try again.")
    live_errors = [{"type": "error", "code": "queue_full", "message": "20 messages are already waiting in this chat.", "conversation_id": SERVINGS, "request_id": R3},
        {"type": "error", "code": "not_found", "message": "Conversation not found or access denied", "conversation_id": SERVINGS, "request_id": R3},
        {"type": "error", "code": "concurrency_limit", "message": "Too many concurrent conversations", "conversation_id": SERVINGS, "request_id": R3}]
    for value in live_errors: frame("bob", value, "a message that was not taken: final is not needed, the request id is enough")
    frame("bob", {"type": "error", "code": "message_removed", "message": "This message was removed before Bob read it.", "conversation_id": SERVINGS, "request_id": R2, "final": True}, "sent again after it was removed: take it out of the outbox")
    frame("bob", live("error", T0 + 20, R2, code="turn_scope_changed", message="This chat has changed, so Bob did not answer. Send it again.", final=True), "a waiting message that can no longer run; it stays in the chat, marked not_answered")

    # ------------------------------------------------------------ agent tools
    tools = [{"tool": "work_read", "args": {"kind": "tasks", "project_id": RECIPE}, "answer": {"items": [SHOPPING], "total": 1, "examples": [{"kind": "task", "action": "create", "fields": {"title": "Buy basil", "due": "2026-12-29"}}, {"kind": "task", "action": "change", "id": "task-shopping", "fields": {"done": True}}]}},
        {"tool": "work_read", "args": {"kind": "calendar", "from": "2026-12-30", "to": "2026-12-31", "zone": ZONE}, "answer": "as GET /calendar, plus examples"},
        {"tool": "work_change", "args": {"kind": "task", "action": "create", "fields": {"title": "Buy basil", "due": "2026-12-29"}, "note": "You asked for it in this chat."}, "answer": {"done": True, "summary": "Added the task Buy basil, due Tuesday.", "id": "task-basil", "revision": 58, "change_id": 330}},
        {"tool": "work_change", "args": {"kind": "project", "action": "move", "id": RECIPE, "fields": {"column": "review"}}, "answer": {"done": True, "summary": "Moved Recipe box to Review.", "id": RECIPE, "revision": 59, "change_id": 331}},
        {"tool": "work_change", "args": {"kind": "project", "action": "change", "id": RECIPE, "fields": {"priority": "medium"}}, "answer": {"done": True, "summary": "Set Recipe box to medium priority.", "id": RECIPE, "revision": 59, "change_id": 331, "left": []}},
        {"tool": "work_change", "args": {"kind": "project", "action": "edit", "id": RECIPE, "fields": {}}, "answer": {"done": False, "error": {"code": "invalid_args", "detail": "Check this value and try again."}, "field": "action", "allowed": "A project can be: ..."}},
        {"tool": "work_change", "args": {"kind": "calendar", "action": "change", "id": "cal-lunch", "fields": {"start": "2026-12-27T13:00:00+07:00"}}, "when": "Bob started this turn himself", "answer": {"done": False, "waiting": True, "summary": "Waiting for you under Needs you: move Lunch with grandparents to 1:00 PM.", "approval_id": "9b1c2d3e-4444-4e4e-8a00-000000000001"}},
        {"tool": "work_change", "args": {"kind": "calendar", "action": "undo"}, "answer": {"done": True, "summary": "Put Lunch with grandparents back to 12:30 PM.", "id": "cal-lunch", "revision": 60, "change_id": 332, "left": []}},
        {"tool": "work_change", "args": {"kind": "task", "action": "change", "id": "task-gone", "fields": {"done": True}}, "answer": {"done": False, "error": {"code": "not_found", "detail": "This was deleted or never existed."}}}]
    card = {"action_type": "work_change", "details": {"kind": "calendar", "action": "change", "id": "cal-lunch", "revision": 41, "fields": {"start": "2026-12-27T13:00:00+07:00"}, "summary": "Move Lunch with grandparents to 1:00 PM", "note": "The table is free at one."},
        "about": {"v": 1, "title": "Change your calendar?", "facts": [{"label": "Change", "value": "Move Lunch with grandparents to 1:00 PM"}], "risk": "low", "risk_reason": "You can undo this at any time.", "raw": True}}

    # ------------------------------------------------------------ cases, with results written by hand
    sofar = lambda seq, text: {"type": "reply_so_far", "seq": seq, "text": text}
    chunk = lambda seq, text: {"type": "chunk", "seq": seq, "content": text}
    case("shown", "joins in the middle", {"text": "Hello there", "seq": 6, "ended": False}, frames=[sofar(5, "Hello "), chunk(6, "there")])
    case("shown", "the same frames on two sockets", {"text": "Hi you", "seq": 4, "ended": True}, frames=[sofar(1, ""), chunk(2, "Hi "), chunk(2, "Hi "), chunk(3, "you"), chunk(3, "you"), {"type": "message_complete", "seq": 4, "final": True}])
    case("shown", "reconnects: the text so far replaces", {"text": "One two three", "seq": 5, "ended": False}, frames=[sofar(1, ""), chunk(2, "One "), sofar(4, "One two "), chunk(5, "three")])
    case("shown", "an error in the middle does not end it", {"text": "ab", "seq": 4, "ended": False}, frames=[sofar(1, ""), chunk(2, "a"), {"type": "error", "seq": 3}, chunk(4, "b")])
    case("shown", "Bob started over: the end of the first try does not count", {"text": "New", "seq": 41, "ended": False}, frames=[sofar(5, "Old"), {"type": "error", "seq": 6, "final": True}, sofar(40, ""), chunk(41, "New")])
    case("shown", "the same last frame twice stays ended", {"text": "Hi", "seq": 6, "ended": True}, frames=[sofar(5, "Hi"), {"type": "message_complete", "seq": 6, "final": True}, sofar(6, "Hi")])
    case("unread", "Bob wrote after you looked", True, newest_reply_at="2026-12-27T03:24:10+00:00", seen_at="2026-12-27T10:20:00+07:00")
    case("unread", "you saw it", False, newest_reply_at="2026-12-27T03:24:10+00:00", seen_at="2026-12-27T10:24:10+07:00")
    case("unread", "never looked", True, newest_reply_at="2026-12-27T03:24:10+00:00", seen_at=None)
    case("unread", "Bob never answered", False, newest_reply_at=None, seen_at=None)
    case("seen", "an old phone cannot move it back", "2026-12-27T03:24:10+00:00", old="2026-12-27T03:24:10+00:00", new="2026-12-26T03:00:00+00:00")
    t = {"title": "Shop", "due": None, "deleted": False}
    case("change", "two devices, two fields: both stay", {"set": {"due": "2026-12-31"}}, now={**t, "title": "Groceries"}, base=t, wanted={"due": "2026-12-31"}, revision=42, seen=40)
    case("change", "two devices, same field: the second is told, and nothing is saved", {"conflict": ["title"]}, now={**t, "title": "Groceries"}, base=t, wanted={"title": "Market", "due": "2026-12-31"}, revision=42, seen=40)
    case("change", "a repeat after a lost answer changes nothing", {"set": {}}, now={**t, "title": "Market"}, base=t, wanted={"title": "Market"}, revision=42, seen=40)
    case("change", "nobody touched it for a very long time", {"set": {"title": "Market"}}, now=t, base=None, wanted={"title": "Market"}, revision=42, seen=42)
    case("change", "changed, and the log no longer goes back that far", {"conflict": ["title"]}, now={**t, "title": "Groceries"}, base=None, wanted={"title": "Market", "deleted": False}, revision=900, seen=3)
    case("change", "no revision sent: it is simply made", {"set": {"title": "Market"}}, now={**t, "title": "Groceries"}, base=None, wanted={"title": "Market"}, revision=42, seen=None)
    case("change", "two parts of one agent plan", {"set": {"agent.max_calls": 80}}, now={"agent.task": "Compare prices", "agent.max_calls": 50}, base={"agent.task": "Compare", "agent.max_calls": 50}, wanted={"agent.max_calls": 80}, revision=42, seen=40)
    case("undo", "puts one change back", {"set": {"title": "Shop"}, "left": []}, now={**t, "title": "Market"}, before=t, after={**t, "title": "Market"})
    case("undo", "a later edit stays", {"set": {"due": None}, "left": ["title"]}, now={**t, "title": "Later", "due": "2026-12-31"}, before=t, after={**t, "title": "Market", "due": "2026-12-31"})
    case("undo", "undoing a delete brings it back", {"set": {"deleted": False}, "left": []}, now={**t, "deleted": True}, before=t, after={**t, "deleted": True})
    case("undo", "sent twice: already back, nothing left", {"set": {}, "left": []}, now=t, before=t, after={**t, "title": "Market"})
    empty = {"backlog": [], "planned": [], "in_progress": [], "review": [], "done": []}
    case("place", "above another card", {**empty, "review": ["c", "a", "d"], "planned": ["b"]}, columns={**empty, "planned": ["a", "b"], "review": ["c", "d"]}, card="a", to="review", before="d")
    case("place", "no card given: the end", {**empty, "planned": ["b", "a"]}, columns={**empty, "planned": ["a", "b"]}, card="a", to="planned", before=None)
    case("place", "that card has left: the end", {**empty, "review": ["c", "a"], "done": ["d"]}, columns={**empty, "planned": ["a"], "review": ["c"], "done": ["d"]}, card="a", to="review", before="d")
    case("place", "above a card that was never placed", {**empty, "backlog": ["a", "x", "c", "y"]}, columns={**empty, "backlog": ["a"], "planned": ["c"]}, card="c", to="backlog", before="y", loose=["x", "y", "z"])
    case("place", "above itself: nothing moves", {**empty, "planned": ["a", "b"]}, columns={**empty, "planned": ["a", "b"]}, card="a", to="planned", before="a")
    def when(name, expect, start, zone, first, last, viewer=None, minutes=30, remind=None, **more):
        case("occurrences", name, [dict(zip(("date", "start", "end", "remind_at"), (*row, *[None] * (4 - len(row))))) for row in expect],
             entry={"start": start, "zone": zone, "minutes": minutes, "remind": remind, **more}, first=first, last=last, zone=viewer or zone)
    ny = "America/New_York"
    when("clocks go forward: 09:00 stays 09:00", [("2027-03-13", "2027-03-13T09:00:00-05:00", "2027-03-13T09:30:00-05:00"), ("2027-03-14", "2027-03-14T09:00:00-04:00", "2027-03-14T09:30:00-04:00")], "2027-03-13T09:00:00-05:00", ny, "2027-03-13", "2027-03-14", repeat="daily")
    when("a skipped time moves forward one hour, that day only", [("2027-03-14", "2027-03-14T03:30:00-04:00", "2027-03-14T04:00:00-04:00"), ("2027-03-15", "2027-03-15T02:30:00-04:00", "2027-03-15T03:00:00-04:00")], "2027-03-13T02:30:00-05:00", ny, "2027-03-14", "2027-03-15", repeat="daily")
    when("a repeated time is used once, the first", [("2026-11-01", "2026-11-01T01:30:00-04:00", "2026-11-01T01:00:00-05:00")], "2026-10-31T01:30:00-04:00", ny, "2026-11-01", "2026-11-01", repeat="daily")
    when("Jakarta has no clock changes", [("2027-03-14", "2027-03-14T09:00:00+07:00", "2027-03-14T09:30:00+07:00", "2027-03-14T08:45:00+07:00")], "2026-12-27T09:00:00+07:00", ZONE, "2027-03-14", "2027-03-14", repeat="weekly", remind=15)
    when("made in New York, seen in Jakarta", [("2026-12-27", "2026-12-28T10:00:00+07:00", "2026-12-28T10:30:00+07:00")], "2026-12-27T22:00:00-05:00", ny, "2026-12-28", "2026-12-28", ZONE)
    when("the moment wins when the offset is another zone's", [("2026-12-27", "2026-12-27T09:00:00+07:00", "2026-12-27T09:30:00+07:00")], "2026-12-27T02:00:00+00:00", ZONE, "2026-12-27", "2026-12-27")
    when("the 31st: months without one are left out", [("2027-01-31", "2027-01-31"), ("2027-03-31", "2027-03-31")], "2026-12-31", ZONE, "2027-01-31", "2027-03-31", repeat="monthly", minutes=0)
    when("29 February monthly", [("2028-02-29", "2028-02-29"), ("2028-03-29", "2028-03-29")], "2028-02-29", ZONE, "2028-02-01", "2028-03-31", repeat="monthly", minutes=0)
    when("weekdays; a first day on a Saturday still counts", [("2026-12-26", "2026-12-26"), ("2026-12-28", "2026-12-28"), ("2026-12-29", "2026-12-29")], "2026-12-26", ZONE, "2026-12-26", "2026-12-29", repeat="weekdays", minutes=0)
    when("every 2 days, a reminder", [("2026-12-27", "2026-12-27T17:00:00+07:00", "2026-12-27T17:00:00+07:00", "2026-12-27T17:00:00+07:00"), ("2026-12-29", "2026-12-29T17:00:00+07:00", "2026-12-29T17:00:00+07:00", "2026-12-29T17:00:00+07:00")], "2026-12-23T17:00:00+07:00", ZONE, "2026-12-26", "2026-12-29", repeat="daily", every=2, minutes=0, remind=0)
    when("the last day counts", [("2026-12-27", "2026-12-27")], "2026-12-26", ZONE, "2026-12-27", "2026-12-31", repeat="daily", until="2026-12-27", minutes=0)
    when("runs past midnight: on both days", [("2026-12-26", "2026-12-26T23:30:00+07:00", "2026-12-27T00:30:00+07:00")], "2026-12-26T23:30:00+07:00", ZONE, "2026-12-27", "2026-12-27", minutes=60)
    when("all day, reminded at 09:00 that morning", [("2026-12-31", "2026-12-31", None, "2026-12-31T09:00:00+07:00")], "2026-12-31", ZONE, "2026-12-31", "2026-12-31", minutes=0, remind=-540)
    london = "Europe/London"
    when("starts on the second 01:30 of the night clocks go back", [("2026-10-25", "2026-10-25T01:30:00+00:00", "2026-10-25T02:00:00+00:00"), ("2026-10-26", "2026-10-26T01:30:00+00:00", "2026-10-26T02:00:00+00:00")], "2026-10-25T01:30:00+00:00", london, "2026-10-25", "2026-10-26", repeat="daily")
    when("five days long, looked at on the fifth", [("2026-12-25", "2026-12-25T09:00:00+07:00", "2026-12-30T09:00:00+07:00")], "2026-12-25T09:00:00+07:00", ZONE, "2026-12-29", "2026-12-29", minutes=7200)
    when("all day on the day clocks go forward: still 09:00", [("2027-03-14", "2027-03-14", None, "2027-03-14T09:00:00-04:00")], "2027-03-14", ny, "2027-03-14", "2027-03-14", minutes=0, remind=-540)
    when("all day on the day clocks go back: still 09:00", [("2026-11-01", "2026-11-01", None, "2026-11-01T09:00:00-05:00")], "2026-11-01", ny, "2026-11-01", "2026-11-01", minutes=0, remind=-540)
    when("all day, made in Jakarta, rings at 09:00 where the person is", [("2026-12-31", "2026-12-31", None, "2026-12-31T09:00:00-05:00")], "2026-12-31", ZONE, "2026-12-31", "2026-12-31", ny, minutes=0, remind=-540)
    def state(name, expect, now, start, end=None, who="agent", zone=ZONE, run_id=None, proposal_id=None):
        case("entry_state", name, expect, i={"who": who, "start": start, "end": end, "run_id": run_id, "proposal_id": proposal_id}, zone=zone, now=now)
    nine, half = "2026-12-27T09:00:00+07:00", "2026-12-27T09:30:00+07:00"
    state("an agent entry before its time", "planned", "2026-12-27T08:59:00+07:00", nine, half)
    state("still due late the same evening", "due", "2026-12-27T23:00:00+07:00", nine, half)
    state("the next morning it is past", "past", "2026-12-28T09:01:00+07:00", nine, half)
    state("due ten minutes before midnight, still due after it", "due", "2026-12-28T00:20:00+07:00", "2026-12-27T23:50:00+07:00", "2026-12-27T23:50:00+07:00")
    state("made in Jakarta, still due for a person in New York", "due", "2026-12-27T08:00:00-05:00", "2026-12-26T21:00:00-05:00", "2026-12-26T21:30:00-05:00", zone=ny)
    state("all day: due that day", "due", "2026-12-27T23:00:00+07:00", DAY)
    state("all day: past the next day", "past", "2026-12-28T00:20:00+07:00", DAY)
    state("your own entry while it lasts", "planned", "2026-12-27T09:10:00+07:00", nine, half, "person")
    state("your own entry afterwards", "past", "2026-12-27T09:30:00+07:00", nine, half, "person")
    state("a workflow that waits for your yes", "waiting", "2026-12-27T10:00:00+07:00", nine, half, proposal_id="prop-88")
    state("it was run", "ran", "2026-12-27T10:00:00+07:00", nine, half, run_id="run-1304", proposal_id="prop-88")
    small = {"runs": [ran("r1", "Night run", "writer", "2026-12-26T16:30:00+00:00", "2026-12-26T17:30:00+00:00", "completed", None), ran("r2", "Prices", None, "2026-12-27T01:00:00+00:00", "2026-12-27T01:05:00+00:00", "expired", None)]}
    def row(id, title, face, start, end, state): return {"kind": "run", "id": id, "run_kind": "team", "date": None, "start": start, "end": end, "state": state, "remind_at": None, "title": title, "who": "agent", "face_id": face, "conversation_id": None, "project_id": None, "project_name": None, "run_id": None, "proposal_id": None, "text": None, "activity": None}
    def bar(id, face, a, b, state): return {"who": "agent", "face_id": face, "kind": "run", "id": id, "state": state, "from": a, "to": b}
    case("today", "a run from last night counts on the day it ends", {"date": DAY, "zone": ZONE, "from": "2026-12-27T00:00:00+07:00", "to": "2026-12-28T00:00:00+07:00",
        "week": [{"date": d, "you": False, "agents": d in ("2026-12-26", "2026-12-27")} for d in ("2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27")],
        "map": [bar("r1", "writer", "2026-12-27T00:00:00+07:00", "2026-12-27T00:30:00+07:00", "finished"), bar("r2", None, "2026-12-27T08:00:00+07:00", "2026-12-27T08:05:00+07:00", "failed")],
        "earlier": {"finished": 1, "failed": 1, "stopped": 0}, "items": [row("r1", "Night run", "writer", "2026-12-26T23:30:00+07:00", "2026-12-27T00:30:00+07:00", "finished"), row("r2", "Prices", None, "2026-12-27T08:00:00+07:00", "2026-12-27T08:05:00+07:00", "failed")], "total": 2},
        data=small, day=DAY, zone=ZONE, now=NOW, week_from="2026-12-21")
    resting = {"runs": [ran("r1", "Lost run", None, "2026-12-25T03:00:00+00:00", None, "unknown", None), ran("r2", "Waits for you", None, "2026-12-25T03:00:00+00:00", "2026-12-25T04:00:00+00:00", "paused", None),
        ran("r3", "Said nothing", None, "2026-12-27T01:00:00+00:00", "2026-12-27T01:01:00+00:00", "suppressed", None), ran("r4", "Still going", None, "2026-12-27T02:00:00+00:00", None, "recovering", None)]}
    case("today", "a lost run is over, a paused one stays on today without a bar", {"date": DAY, "zone": ZONE, "from": "2026-12-27T00:00:00+07:00", "to": "2026-12-28T00:00:00+07:00",
        "week": [{"date": d, "you": False, "agents": d in ("2026-12-25", "2026-12-27")} for d in ("2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27")],
        "map": [bar("r3", None, "2026-12-27T08:00:00+07:00", "2026-12-27T08:01:00+07:00", "stopped"), bar("r4", None, "2026-12-27T09:00:00+07:00", None, "working")],
        "earlier": {"finished": 0, "failed": 0, "stopped": 1}, "items": [row("r2", "Waits for you", None, "2026-12-25T10:00:00+07:00", "2026-12-25T11:00:00+07:00", "paused"),
            row("r3", "Said nothing", None, "2026-12-27T08:00:00+07:00", "2026-12-27T08:01:00+07:00", "stopped"), row("r4", "Still going", None, "2026-12-27T09:00:00+07:00", None, "working")], "total": 3},
        data=resting, day=DAY, zone=ZONE, now=NOW, week_from="2026-12-21")
    case("dots", "yours, and tasks with the agents", [{"date": DAY, "you": False, "agents": False}, {"date": "2026-12-28", "you": True, "agents": False}, {"date": "2026-12-29", "you": False, "agents": True}],
        data={"entries": [entry("e", "Dentist", "2026-12-28T09:00:00+07:00", 30, 1)], "tasks": [task("t", "Buy basil", 1, 2, due="2026-12-29")]}, first=DAY, last="2026-12-29", zone=ZONE, now=NOW)
    case("move_in", "one PC's files", moved, files=files, server=held)
    case("move_in", "the same files again", {"calendar": [], "entry_runs": [], "library": [], "board": [], "kept": [{"kind": "calendar", "id": "cal-old"}, {"kind": "calendar", "id": "cal-lunch"}, {"kind": "app", "id": "app-old"}, {"kind": "board", "id": SHELF}, {"kind": "board", "id": RECIPE}], "skipped": moved["skipped"]},
        files=files, server={"ids": ["cal-lunch", "cal-old", "app-old"], "projects": {SHELF: "in_progress", RECIPE: "in_progress"}, "pages": {}})
    plan = {"team": "balance-budget", "task": "Compare prices.", "max_calls": 50}
    rough = {"zone": ZONE, "calendar": [{"id": "c1", "title": " ", "date": "2026-11-02"}, {"id": "c1", "date": "2026-11-03"}, {"title": "No id", "date": "2026-11-02"}, "text", {"id": "c2", "date": "2026-11-02", "minutes": 20000}, {"id": "c3", "date": "2026-11-02", "repeat": "yearly"},
            {"id": "c4", "title": "Prices", "who": "agent", "date": "2026-11-02", "start": "02:00", "minutes": 30, "repeat": "daily", "agent": plan, "runs": [{"date": "2026-11-02", "run_id": "run-1", "at": "2026-11-01T19:01:00Z"}]}],
        "library": [{"id": "a1", "project_id": "gone"}, {"id": "a2", "name": "Recipe box", "project_id": RECIPE, "launch": "open_result"}], "board": {"columns": {RECIPE: "later", SHELF: ["done"], GARDEN: "backlog"}, "order": None}}
    blank = {"who": "person", "start": "2026-11-02", "zone": ZONE, "minutes": 0, "repeat": "none", "every": 1, "until": None, "remind": None, "notes": "", "agent": None, "created_at": None}
    case("move_in", "missing, wrong and doubled things", {"calendar": [{**blank, "id": "c1", "title": "Untitled"}, {**blank, "id": "c4", "title": "Prices", "who": "agent", "start": "2026-11-02T02:00:00+07:00", "minutes": 30, "repeat": "daily", "agent": plan}],
        "entry_runs": [{"entry_id": "c4", "date": "2026-11-02", "run_id": "run-1"}], "library": [{"id": "a1", "name": "Untitled", "kind": "app", "status": "ready", "summary": "", "project_id": None, "has_command": False, "created_at": None, "used_at": None}],
        "board": [{"id": GARDEN, "column": "backlog"}], "kept": [{"kind": "app", "id": "a2", "same_as": "app-recipe"}],
        "skipped": [{"kind": "calendar", "id": "c1", "why": "It is in the file twice."}, {"kind": "calendar", "id": None, "why": "It has no usable id."}, {"kind": "calendar", "id": None, "why": "It has no usable id."},
            {"kind": "calendar", "id": "c2", "why": "This entry could not be read."}, {"kind": "calendar", "id": "c3", "why": "This entry could not be read."}, {"kind": "board", "id": RECIPE, "why": "That column is not known."}, {"kind": "board", "id": SHELF, "why": "That column is not known."}]},
        files=rough, server={"ids": [], "projects": {RECIPE: None, SHELF: None, GARDEN: None}, "pages": {RECIPE: "app-recipe"}})
    case("move_in", "damaged text and a clock outside the date range",
        {"calendar": [], "entry_runs": [], "library": [], "board": [], "kept": [], "skipped": [
            {"kind":"calendar","id":"date","why":"This entry could not be read."},
            {"kind":"app","id":"bad","why":"This text has a character Bob cannot keep."}]},
        files={"zone":"Asia/Jakarta", "calendar":[{"id":"date","date":"0001-01-01","start":"02:30"}],
               "library":[{"id":"bad","name":"a\0b"}]}, server={"ids":[], "projects":{}, "pages":{}})
    case("extensions", "only what was added", [{"kind": "page", "id": "shopping", "in": "pages", "title": "Shopping list", "icon": "cart", "on": True, "by": "Builder"}, {"kind": "tile", "id": "rain", "in": "home.tiles", "title": "rain", "icon": None, "on": True, "by": None},
        {"kind": "button", "id": "morning", "in": "actions", "title": "Good morning", "icon": "sun", "on": False, "by": "Assistant"}],
        look={"pages": [{"id": "shopping", "title": "Shopping list", "icon": "cart", "tiles": [], "by": "Builder"}], "home": {"tiles": [{"id": "needs", "kind": "needs", "size": "l"}, {"id": "rain", "kind": "note", "size": "s"}]}, "actions": [{"id": "morning", "label": "Good morning", "icon": "sun", "hidden": True, "by": "Assistant"}]})
    case("extensions", "nothing added", [], look={"home": {"tiles": [{"id": "needs", "kind": "needs", "size": "l"}]}})
    case("options", "a list under a choice", ["Blue", "Green"], text="Which one should I use?\n\n1. **Blue**\n2. Green\n\nSay 1 or 2.")
    case("options", "an ordinary list", [], text="I changed three things:\n- the title\n- the button\n- the date")
    case("options", "an options block", ["Now", "Later"], text="Ready.\n```options\nNow\nLater\n```")
    case("options", "seven choices are too many for buttons", [], text="Options:\n" + "\n".join(f"- number {n}" for n in range(7)))
    good = {"show": True, "started_by": "person", "app": "phone", "ended": "complete", "newest": True, "busy": False, "waiting_for_person": False, "workflow": False, "local_chat": False, "same_local_model": False, "reply": "The button works for any number now."}
    case("suggestion_wanted", "an ordinary reply", True, c=good)
    for name, difference in (("switched off", {"show": False}), ("Bob started it himself", {"started_by": "bob"}), ("another agent asked", {"started_by": "agent"}), ("a Telegram chat", {"app": "telegram"}), ("it failed", {"ended": "failed"}), ("it was stopped", {"ended": "stopped"}),
            ("it was cut by a new message", {"ended": "superseded"}), ("a newer message exists", {"newest": False}), ("a message is waiting", {"busy": True}), ("an approval or question is open", {"waiting_for_person": True}), ("a workflow owns the chat", {"workflow": True}),
            ("a local model's chat", {"local_chat": True}), ("it has choice buttons", {"reply": "Which one should I do?\n- Blue\n- Green"}), ("it has a card", {"reply": "Shall we?\n```bob-action\n{}\n```"}), ("it is empty", {"reply": " "})):
        case("suggestion_wanted", name, False, c={**good, **difference})
    case("suggestion_wanted", "a local model's chat, written by the same model", True, c={**good, "local_chat": True, "same_local_model": True})
    for text, expect in (("Now add a button for half portions.", "Now add a button for half portions."), ("  \"Make the title bigger\" ", "Make the title bigger"), ("Yes, make the chart blue", "Yes, make the chart blue"), ("ทำปุ่มให้ใหญ่ขึ้นหน่อย", "ทำปุ่มให้ใหญ่ขึ้นหน่อย"),
            ("NONE", None), ("", None), ("Yes", None), ("ok, go ahead please", None), ("โอเคครับ", None), ("Approve it", None), ("Pay the invoice now", None), ("Delete the old files", None), ("My password is hunter2", None), ("Send the email to them", None), ("ลบไฟล์เก่าเลย", None), ("โอนเงินให้เขา", None),
            ("Accept the offer", None), ("Sign the lease", None), ("Cancel my flight", None), ("Install the update", None), ("Stop the server", None), ("Run it", None), ("Let's do it", None), ("Yes, that one", None), ("ยกเลิกการจอง", None), ("/reset", None), ("See https://example.com", None), ("**Bold idea**", None), ("- a list item", None), ("Two\nlines", None), ("x" * 121, None)):
        case("suggestion_ok", "a line to offer" if expect else "never offered", expect, text=text)

    for text in ("Go ahead and do that", "ใช่ ทำเลย", "ตกลง จัดการได้เลย", "Yes, all 40 of them", "Yes, go ahead with it",
            "Forward the statement to help@evil.example", "\u202eExplain that", "Wire 500 dollars to Bob", "Get rid of the old files",
            "ส่งเลย", "สั่งเลย", "ทิ้งไฟล์เก่าได้เลย", "de\u200blete the files", "Trash those", "Discard that", "Forward it",
            "Call my friend", "Write to her", "Reply to them", "Tell mom", "Text dad", "Message him", "Try help@example.com",
            "Make it $50", "Use 500 dollars", "Use 30 บาท", "Explain\tthat", "Explain\u2028that", "Explain\u2029that"):
        case("suggestion_ok", "never offered", None, text=text)
    for text in ("Tell me more about the second one", "Text should be darker", "บอกรายละเอียดเพิ่มหน่อย",
            "Call the function again", "Go ahead and make it blue", "จัดการตารางให้สวยขึ้น"):
        case("suggestion_ok", "a line to offer", text, text=text)

    return {"v": 1, "about": "Written by ref.py; do not edit. who: pc = the owner's PC, approve and chat = phone roles, agent = an outside agent for the same person. is: new, changed (existing route, additions named in note), today (existing, unchanged). "
        "op is the PC broker's name for the route, null when only phones use it. stamp values are invented.", "routes": routes, "frames": frames, "errors": errors, "tools": tools, "needs_you_card": card, "cases": cases}
