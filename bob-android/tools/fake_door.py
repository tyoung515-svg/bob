"""Local iroh 2.0.0 fixture. Run interactively with the debug APK installed.

'make' opens a synthetic link on emulator-5580 via adb 5038. Type 'allow'
or 'refuse', then try 'drop', 'drop-send', 'slow', 'off', 'normal', 'look',
'remove' or 'quit'. With qrencode installed, 'qr' writes a local test image. No account, provider, external relay or real invitation.
"""
import asyncio
import base64
from contextlib import suppress
from datetime import datetime, timezone, timedelta
import hashlib
import json
import shlex
import sys
import subprocess
import tempfile
import time
from urllib.parse import parse_qs, urlsplit, urlencode
import uuid

import iroh
from pathlib import Path
from copy import deepcopy

EXAMPLES = json.loads((Path(__file__).resolve().parents[1] / "app/src/test/resources/examples.json").read_text())


def example(op):
    return deepcopy(next(r["answer"] for r in EXAMPLES["routes"] if r["op"] == op))


def stamp(answer, query):
    token = hashlib.sha256(json.dumps(answer, sort_keys=True).encode()).hexdigest()[:16]
    if query.get("known") == [token]:
        return 200, dict(stamp=token, unchanged=True)
    return 200, dict(answer, stamp=token)


ALPN = b"bob/phone/1"
TEST_BYTES = bytes(range(16))
TEST_S = base64.urlsafe_b64encode(TEST_BYTES).decode().rstrip("=")
DEVICE = dict(id=4821, name="Test phone", role="approve")
CHAT, OTHER = str(uuid.uuid4()), str(uuid.uuid4())


async def read(recv):
    size = int.from_bytes(await recv.read_exact(4), "big")
    if not 0 < size <= 8 * 1024 * 1024:
        raise ValueError()
    return json.loads(await recv.read_exact(size))


async def write(send, data):
    body = json.dumps(data, ensure_ascii=False).encode()
    await send.write_all(len(body).to_bytes(4, "big") + body)


def now():
    return datetime.now(timezone.utc).isoformat()


def message(role, content, request_id=None):
    return dict(id=str(uuid.uuid4()), role=role, content=content, created_at=now(),
                conversation_id=CHAT, metadata=json.dumps(dict(request_id=request_id)))


def merge(base, patch):
    result = dict(base) if isinstance(base, dict) else {}
    for k, v in patch.items():
        if v is None:
            result.pop(k, None)
        else:
            result[k] = merge(result.get(k), v) if isinstance(v, dict) else v
    return result


def waiting():
    return [
        dict(id="notes", kind="approval", conversation_id=OTHER, status="pending", decidable=True,
             data=dict(summary="cc_read", details=dict(path="guide.md")),
             about=dict(v=1, title="Read the field guide?", risk="low", risk_reason="This only reads information.",
                        facts=[dict(label="File", value="guide.md")], raw=False, says="I’ll check the chapter titles.")),
        dict(id="day", kind="question", status="pending", conversation_id=CHAT, decidable=True,
             data=dict(summary="When should we review the notes?", choices=[dict(label="Friday", value="fri"), "Sunday"]),
             about=dict(v=1, title="Bob has a question for you.", risk="low", risk_reason="This asks for your answer.",
                        facts=[], says="When should we review the notes?")),
        dict(id="preview", kind="gate", status="pending", data=dict(revision=7, run_id="previews"),
             about=dict(v=1, title="Let the workflow continue?", risk="risky", risk_reason="This can replace existing work.",
                        facts=[dict(label="Folder", value="Previews")], says="The draft is ready to export.")),
        dict(id="guide", kind="run", status="running", conversation_id=OTHER, at=time.time(),
             data=dict(status="running", name="Organise the field guide", revision=3, needs_you=[]),
             about=dict(title="Checking the chapters", risk="low"))]


FAILURES = {
    "retry": "The connection broke before Bob finished.",
    "later": "Bob needs a short break before trying again.",
    "continue": "The plan was saved, but Bob could not finish.",
    "model": "This model is unavailable. Choose another model.",
    "new_chat": "This chat is too long to continue.",
    "settings": "Bob needs you to sign in again.",
    "none": "Bob could not read that file."
}


def failure(mode):
    if mode == "restarted":
        return dict(stopped_reason="restarted")
    action = mode.removeprefix("fail-")
    detail = dict(text=FAILURES[action], action=action, partial=True, code="test")
    if action == "later":
        detail["retry_at"] = (datetime.now(timezone.utc)+timedelta(minutes=15)).isoformat()
    return dict(failure=detail)


class Door:
    def __init__(self):
        self.connections = set()
        self.sockets = set()
        self.tasks = set()
        self.allowed = None
        self.decision = None
        self.mode = "normal"
        self.offers = ["projects.list", "decided.list", "decided.open", "replies.failure"]
        self.details = {}
        self.read_delay = 0
        self.decision_delay = 0
        self.posts = []
        self.items = waiting()
        self.history = [dict(revision=0, patch={}, author="You", author_kind="owner", note="", created_at=None)]
        self.messages = [message("assistant", f"Field note {i + 1}") for i in range(50)]
        for i, row in enumerate(self.messages):
            row["created_at"] = (datetime.now(timezone.utc) - timedelta(minutes=50 - i)).isoformat()
        self.messages.append(message("assistant", "The guide is ready. Here’s how to list the chapters.\n```sh\nls chapters\n```"))
        self.chats = [dict(id=CHAT, title="Field notes", face_id="assistant", running=False,
                           last_message_preview="The guide is ready."), dict(id=OTHER, title="Check the guide",
                           face_id="builder", running=False, last_message_preview="Checking the chapters")]
        self.requests = {}
        self.turns = {}
        self.queued = {}
        self.writes = []
        self.pause_response = None
        self.calls = []
        self.peers = set()
        self.legacy = self.replaced = False
        self.fail = set()
        self.live = {}
        self.followed = {}
        self.follows = []
        self.preferences = {}
        self.actions = []
        self.faces = [dict(id="assistant", name="Assistant"), dict(id="builder", name="Builder")]
        self.decided = example("decided.list")["items"]
        self.sequence = int(time.time()*1000)
        self.lock = asyncio.Lock()
        for chat in self.chats:
            chat["updated_at"] = now()

    def design(self, large=False):
        base = example("conversations.list")["items"]
        self.chats = []
        self.items = []
        self.messages = []
        for face, desc in [("assistant","Everyday questions, and the morning brief"),("planner","Dates, lists and reminders"),
                           ("builder","Makes apps, pages and buttons"),("writer","Letters, guides and captions"),
                           ("scout","Looks things up and compares them")]:
            self.faces = [f for f in self.faces if f["id"] != face] + [dict(id=face,name=face.title(),description=desc)]
        def chat(face, title, minutes, preview, cid=None, activity=None):
            row = dict(base[1], id=cid or str(uuid.uuid4()), face_id=face, title=title, project_name=title,
                       last_message_preview=preview, unread=face=="assistant",
                       updated_at=(datetime.now(timezone.utc)-timedelta(minutes=minutes)).isoformat(),
                       activity=dict(text=preview, **{"is":activity}) if activity else None)
            self.chats.append(row)
            return row
        garden = chat("builder","Garden planner",2,"Delete old exports?",OTHER,"needs_you")
        recipe = chat("builder","Recipe box",4,"Trying it for 10")
        chat("builder","Shelf cut list",4000,"Four boards, no waste")
        plan = chat("planner","Family call",19,"Which day suits everyone?",activity="needs_you")
        guide = chat("writer","Field guide",36,"Change field-guide.md?",activity="needs_you")
        scout = chat("scout","Balcony planters",6,"Which planter should we get?",CHAT)
        chat("assistant","Morning brief",174,base[1]["last_message_preview"])
        def add(c, role, text, steps=(), suggest=False):
            row = message(role,text) | dict(conversation_id=c["id"],metadata=dict(steps=[
                dict(n=i+1,text=word,tool=tool,ms=ms*1000,since=now(),ok=True)
                for i,(word,tool,ms) in enumerate(steps)]))
            if suggest:
                row["metadata"]["suggestion"] = dict(v=1,text="Put the planter build on Tuesday.",send=True)
            row["created_at"] = (datetime.now(timezone.utc)-timedelta(seconds=1200-len(self.messages))).isoformat()
            self.messages.append(row)
        add(scout,"user","Which planter should we get for the balcony? It has to survive the wind.")
        add(scout,"assistant","How deep is the ledge, and is it sunny?",[("Checked the climate","web_search",3),("Read the guide","fs_read",3)])
        add(scout,"user","30 cm deep, full sun from noon.")
        add(scout,"assistant","**Get the cedar trough.** It stays put in wind and is deep enough for herbs.\n"
            "| Planter | Full weight | Depth | Wind |\n|---|---|---|---|\n"
            "| **Cedar trough** | **31 kg** | **28 cm** | **Stays put** |\n| Steel box | 24 kg | 20 cm | Needs straps |\n"
            "| Resin pair | 17 kg | 24 cm | Tips over |\nTwo would still be 40 kg under your saved limit. I can add the build to your calendar when you pick a day.",
            [("Found 11 planters that fit 30 cm","web_search",9),("Read the size and weight of each","fs_read",21),
             ("Checked weight against your limit","check",4),("Saved the comparison to the project","fs_write",2),("Wrote the answer","finish",12)],True)
        add(recipe,"user","Add a way to change how many people a recipe feeds.")
        add(recipe,"assistant","I will add a **Change servings** button next to Surprise me. Every amount follows the number you pick.",
            [("Checked the recipe","fs_read",5),("Read the project","fs_read",6),("Wrote the plan","finish",3)])
        req = dict(request_id="fixture-running",conversation_id=recipe["id"],content="Good. Round to amounts we can measure.")
        add(recipe,"user",req["content"])
        recipe["running"] = True
        partial = self.snapshot(req)
        partial["text"] = "Spoons and litres round to the nearest quarter. Eggs stay whole, and I say when that changes a recipe."
        partial["steps"] = deepcopy(next(f["frame"]["steps"] for f in EXAMPLES["frames"] if f["frame"]["type"]=="reply_so_far"))
        partial["steps"] = [partial["steps"][0]] + [
            dict(n=n,text=text,tool=tool,since=now(),ms=ms,ok=True if ms else None)
            for n,text,tool,ms in (
                (2,"Read the recipes","fs_read",15000),
                (3,"Added the button and the sums","fs_write",120000),
                (4,"Ran 14 checks, fixed 2","check",58000),
                (5,"Trying it for 4, 10 and 12 people","check",None),
            )
        ]
        self.live[recipe["id"]] = partial
        self.queued[recipe["id"]] = [dict(req,request_id="fixture-queue",content="Always start at 4 people.",mine=True,created_at=now())]
        def card(c, key, about, data, kind="approval"):
            self.items.append(dict(id=key,conversation_id=c["id"],kind=kind,status="pending",needs_you=True,decidable=True,
                                   chat={k:c[k] for k in ("id","title","face_id")},about=about,data=data))
        card(garden,"exports",dict(title="Delete files or folders?",risk="risky",risk_reason="This can permanently delete files.",
            facts=[dict(label="Folder",value="garden-planner")],raw=True,says="The new sheet replaces these old exports."),
            dict(details=dict(command="rm exports/watering-202[56]-0*.csv")))
        card(guide,"guide",dict(title="Change field-guide.md?",risk="low",risk_reason="The old version is kept.",
             says="“Getting started” becomes “Before you go”."),{})
        card(plan,"day",dict(title="Which day suits everyone?",risk="low"),dict(choices=["Today, 7:00 PM","Tuesday, 6:00 PM"]),"question")
        if large:
            for i in range(300-len(self.chats)):
                chat("assistant","Travel notes %03d"%i,i+300,"Field notes")
            for i in range(996):
                add(scout,"assistant" if i%2 else "user","Trial message %04d"%i)

    def snapshot(self, req):
        self.sequence += 1
        return dict(type="reply_so_far",conversation_id=req["conversation_id"],request_id=req["request_id"],
                    seq=self.sequence,turn_origin="owner",text="",steps=[],started_at=now(),updated_at=now())

    def task(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def change(self, patch, note, agent=False):
        row = dict(revision=len(self.history), patch=patch, note=note, author="Builder" if agent else "You",
                   author_kind="agent" if agent else "owner", created_at=now())
        self.history.append(row)
        return row

    def route(self, request):
        target = urlsplit(request["path"])
        path, query = target.path, parse_qs(target.query)
        method, body = request["method"], request.get("body")
        self.calls.append(request["path"])
        if path in self.fail:
            return 502, {"error": {"code": "unavailable"}}
        print(method, path, "older" if "before" in query else "", flush=True)
        if self.mode == "off":
            return 0, {"error": {"code": "offline_server", "detail": "Server off"}}
        if path == "/faces":
            return 200, {"faces":self.faces}
        if path == "/projects":
            return stamp(dict(items=[example("conversations.get")["project"]],total=1),query)
        if path == "/decided":
            if "decided.list" not in self.offers:
                return 403, {}
            if "id" in query:
                detail = self.details.get(query["id"][0])
                if not detail or "decided.open" not in self.offers:
                    return 404, {}
                return stamp(dict(items=[detail],total=1), query)
            return stamp(dict(items=self.decided,total=len(self.decided)),query)
        if path == "/conversations":
            if method == "POST":
                chat = dict(id=str(uuid.uuid4()), running=False,updated_at=now(),unread=False) | body
                if body.get("project_id"):
                    chat.update(project_name="Recipe box")
                self.chats.insert(0, chat)
                return 201, chat
            offset = int(query.get("offset", [0])[0])
            return stamp(dict(items=self.chats[offset:offset + 100], offset=offset, limit=100,total=len(self.chats)),query)
        if path.startswith("/conversations/") and not path.endswith("/messages"):
            chat = next((c for c in self.chats if c["id"] == path.split("/")[2]), None)
            if not chat:
                return 404, {}
            cid = chat["id"]
            if method != "GET":
                self.actions.append((path,body))
            if path.endswith("/preferences"):
                prefs = self.preferences.setdefault(cid,example("conversations.preferences.get"))
                if method=="PATCH":
                    if "model" in body:
                        choice = body["model"]
                        prefs["effective"] = next((dict(m,source="conversation") for m in prefs["choices"]
                            if choice and choice["model"]==m["model"]),prefs["automatic"])
                        prefs["effort"] = (dict(choices=[],value=None) if prefs["effective"].get("where")=="home"
                                           else example("conversations.preferences.get")["effort"])
                    if "effort" in body:
                        prefs["effort"]["value"] = body["effort"]
                return 200,prefs
            if path.endswith("/seen"):
                chat["unread"] = not body.get("message_id")
                return 200,dict(unread=chat["unread"])
            if "/queued" in path:
                rows = self.queued.setdefault(cid,[])
                if method=="GET":
                    return stamp(dict(items=rows,total=len(rows)),query)
                key=path.split("/")[-1]
                row=next((r for r in rows if r["request_id"]==key),None)
                if not row:
                    return 409,dict(error=dict(code="already_started"))
                if method=="DELETE":
                    rows.remove(row)
                    self.requests[key] = dict(type="error",code="message_removed",final=True,conversation_id=cid,request_id=key)
                elif body.get("now"):
                    rows.remove(row)
                    rows.insert(0,row)
                    if cid in self.turns:
                        self.turns[cid].cancel()
                    else:
                        self.task(self.finish_fixture(chat))
                else:
                    row["content"]=body["content"]
                return 200,dict(item=row)
            if "full" in query:
                rows = [m for m in self.messages[::-1] if m["conversation_id"] == cid]
                return stamp(dict(chat,messages=rows[:50],has_more=len(rows)>50,project=example("conversations.get")["project"]
                             if chat.get("project_name") else None,queued=self.queued.get(cid,[])),query)
            if method=="DELETE":
                self.chats.remove(chat)
                return 200,dict(status="archived")
            if path.endswith("/rename") and method == "POST":
                chat.update(title=body["title"], updated_at=now())
            return 200, chat
        if path.endswith("/messages"):
            rows = [m for m in self.messages[::-1] if m["conversation_id"] == path.split("/")[2]]
            if "before" in query:
                rows = rows[next(i for i, row in enumerate(rows) if row["id"] == query["before"][0]) + 1:]
            return 200, dict(items=rows[:50], has_more=len(rows) > 50)
        if path == "/channel/waiting":
            return 200, dict(items=self.items)
        if path == "/look/history":
            return 200, dict(items=[{k: v for k, v in row.items() if k != "patch"} for row in self.history[:0:-1]])
        if path == "/look":
            current = self.history[-1]
            if method == "PATCH":
                if body["base_revision"] != current["revision"]:
                    return 409, dict(error=dict(code="look_conflict", revision=current["revision"]))
                current = self.change(merge(current["patch"], body["patch"]), body["note"])
            return 200, current
        if path == "/look/undo":
            return 200, self.change(self.history[body["revision"] - 1]["patch"], "Undid a change")
        if path == "/look/reset":
            return 200, self.change({}, "Back to recommended")
        if path.endswith("/stop"):
            self.items = [i for i in self.items if i["kind"] != "run"]
            return 200, dict(status="stopped")
        if path.endswith(("/answer", "/decide", "/gates/preview", "/builder/approve", "/proposal/decision")):
            self.posts.append((path,body))
            if self.mode == "expired":
                return 200, dict(state="expired")
            if self.mode == "cannot-start":
                self.items = []
                return 200, dict(state="allowed",execution_state="failed",result=dict(detail="The command could not start. Nothing ran."))
            if self.mode == "result":
                self.items = []
                return 200, dict(status="approved",agent_resume="ok")
            if self.mode == "resume-failed":
                self.items = []
                return 200, dict(status="approved",agent_resume="failed")
            if self.decision_delay:
                return 200, dict(state="allowed",execution_state="completed")
            if path.endswith("preview") and body.get("expected_revision") != 7:
                return 409, {}
            if path.endswith("answer") and not body.get("answer"):
                return 400, {}
            self.items = [i for i in self.items if i["id"] not in path.split("/")]
            return 200, dict(status="decided")
        return 404, {}

    async def emit(self, **event):
        for send in list(self.sockets):
            with suppress(iroh.IrohError):
                await write(send, event)

    async def finish_fixture(self,chat):
        cid=chat["id"]
        partial=self.live.get(cid)
        if not partial:
            return
        chat["running"]=False
        self.append(chat,"assistant",partial["text"],partial["request_id"])
        await self.frame(partial,"generation_stopped",stopped_reason="user")
        if self.queued.get(cid):
            await self.begin(self.queued[cid].pop(0),chat)

    async def frame(self, req, kind, **payload):
        ids = {} if self.legacy else {k: req[k] for k in ("conversation_id", "request_id")}
        cid=req["conversation_id"]
        snapshot=self.live.get(cid)
        if not self.legacy and snapshot and snapshot["request_id"] == req["request_id"]:
            self.sequence += 1
            payload.update(seq=self.sequence,turn_origin="owner")
            snapshot.update(seq=self.sequence,updated_at=now())
            if kind=="chunk":
                snapshot["text"]+=payload["content"]
            if kind=="tool_activity":
                start=payload["phase"]=="start"
                n=len(snapshot["steps"])+int(start)
                word=("Searching the web" if start else "Searched the web") if n==1 else ("Reading a page" if start else "Read a page")
                if start:
                    snapshot["steps"].append(dict(n=n,since=now(),tool=payload["tool"],text=word,ms=None,ok=None))
                else:
                    snapshot["steps"][-1].update(ok=True,ms=300,text=word)
                payload.update(n=n,since=snapshot["steps"][-1]["since"],step=word)
                payload.pop("args",None)
                payload.pop("preview",None)
            if kind in ("message_complete","generation_stopped","error"):
                payload["final"]=True
                self.live.pop(cid,None)
                self.requests[req["request_id"]] = dict(type=kind,**ids,**payload)
        for send in list(self.sockets):
            if kind=="chunk" and not self.legacy and cid not in self.followed.get(send,[]):
                continue
            with suppress(iroh.IrohError):
                await write(send,dict(type=kind,**ids,**payload))

    def append(self, chat, role, text, key):
        row = message(role, text, key) | dict(conversation_id=chat["id"])
        self.messages.append(row)
        chat.update(updated_at=now(), last_message_preview=text[:120])
        self.chats.remove(chat)
        self.chats.insert(0, chat)
        return row

    async def begin(self, req, chat):
        key = req["request_id"]
        self.append(chat, "user", req["content"], key)
        chat["running"] = True
        self.requests[key] = dict(type="turn_state", state="running", running=True, request_id=key,
                                  conversation_id=chat["id"])
        if not self.legacy:
            snapshot=self.snapshot(req)
            self.live[chat["id"]] = self.requests[key] = snapshot
            await self.emit(**snapshot)
        print("distinct turns", len(self.requests), flush=True)
        self.turns[chat["id"]] = self.task(self.stream(req, chat, self.mode))

    async def finish_answer(self,chat,req,text):
        chat["running"] = False
        row = self.append(chat,"assistant",text,req["request_id"])
        await self.frame(req,"message_complete",message_id=row["id"])
        await self.emit(type="waiting_changed")

    async def stream(self, req, chat, mode):
        key, cid = req["request_id"], chat["id"]
        text = ""
        try:
            if mode.startswith("fail-") or mode == "restarted":
                text = "The north bed needs more water."
                await self.frame(req, "chunk", content=text)
                await asyncio.sleep(.4)
                meta = failure(mode)
                row = self.append(chat,"assistant",text,key)
                row["metadata"] = dict(request_id=key, **meta)
                chat["running"] = False
                await self.frame(req, "generation_stopped" if mode=="restarted" else "error",
                                 message_id=row["id"], **meta)
                return
            if mode == "question":
                item = dict(waiting()[1], conversation_id=cid)
                self.items.append(item)
                self.live[cid]["question"] = dict(question_id="day",question=item["data"]["summary"],choices=item["data"]["choices"])
                await self.emit(**self.live[cid])
                await self.emit(type="waiting_changed")
                while item in self.items:
                    await asyncio.sleep(.1)
                text = "Thank you. I will use " + self.posts[-1][1]["answer"] + "."
                await self.frame(req, "chunk", content=text)
                return await self.finish_answer(chat,req,text)
            if mode == "core-down":
                chat["running"] = False
                await self.frame(req, "error", code="model_unavailable")
                return
            if mode in ("slow-reply", "silent"):
                await asyncio.sleep(75 if mode == "silent" else 20)
            for tool in ("web_search", "web_fetch"):
                await self.frame(req, "tool_activity", phase="start", tool=tool, args="{}")
                await asyncio.sleep(.3)
                await self.frame(req, "tool_activity", phase="result", tool=tool, preview="OK", elapsed_ms=300)
            for part in ["I found ", "three chapters. ", "The first covers ", "the woodland trail, ",
                         "the second covers the coast, ", "and the third is about birds."]:
                await asyncio.sleep(1.1)
                if mode == "hold" and text:
                    await asyncio.sleep(75)
                text += part
                await self.frame(req, "chunk", content=part)
                if mode=="reconnect" and text=="I found ":
                    for conn in list(self.connections):
                        conn.close(1,b"mid reply")
        except asyncio.CancelledError:
            kind = "generation_stopped"
        else:
            kind = "message_complete"
        chat["running"] = False
        row = self.append(chat, "assistant", text or "Stopped.", key)
        self.requests[key] = dict(type=kind, message_id=row["id"], request_id=key, conversation_id=cid)
        if cid in self.live:
            row["metadata"]=dict(request_id=key,steps=self.live[cid]["steps"])
        await self.frame(req, kind, message_id=row["id"])
        if not self.legacy and not self.queued.get(cid) and kind=="message_complete":
            await asyncio.sleep(.25)
            suggestion=dict(text="Show me the first chapter.",send=True)
            row["metadata"]["suggestion"]=suggestion
            await self.emit(type="reply_suggestion",conversation_id=cid,message_id=row["id"],**suggestion)
        if self.queued.get(cid):
            await self.begin(self.queued[cid].pop(0), chat)

    async def socket(self, conn, send, recv):
        self.sockets.add(send)
        try:
            while True:
                req = await read(recv)
                if req["type"]=="follow":
                    self.follows.append(req)
                    if getattr(self,"follow_delay",0):
                        await asyncio.sleep(self.follow_delay)
                        self.follow_delay=0
                    if self.legacy:
                        continue
                    self.followed[send]=req["chats"]
                    running=[dict(conversation_id=k,request_id=v["request_id"]) for k,v in self.live.items()]
                    await write(send,dict(type="following",running=running,chats=req["chats"],offers=self.offers))
                    for k,v in list(self.live.items()):
                        await write(send,dict(v,text=v["text"] if k in req["chats"] else None))
                    continue
                cid = req["conversation_id"]
                if req["type"] == "stop_generation":
                    if not self.legacy and req.get("request_id")!=self.live.get(cid,{}).get("request_id"):
                        await write(send,dict(req,type="error",code="no_active_generation"))
                        continue
                    if not self.legacy:
                        await write(send,dict(req,type="generation_stopped",code="stopped"))
                    if cid in self.turns:
                        self.turns[cid].cancel()
                    else:
                        await self.finish_fixture(next(c for c in self.chats if c["id"]==cid))
                    print("stop", flush=True)
                    continue
                key = req["request_id"]
                self.writes.append(req)
                if self.mode == "ignore-once":
                    self.mode = "normal"
                    continue
                if key in self.requests:
                    print("replayed existing turn", flush=True)
                    await write(send, self.requests[key])
                    continue
                if self.mode == "delayed-error":
                    await asyncio.sleep(2)
                    await self.frame(req, "error", code="archived")
                    continue
                if self.mode in ("concurrency_limit", "turn_storage_unavailable", "archived"):
                    await self.frame(req, "error", code=self.mode)
                    continue
                chat = next(c for c in self.chats if c["id"] == cid)
                if chat["running"]:
                    if self.legacy or req.get("when_busy") != "queue":
                        self.replaced = True
                        self.turns[cid].cancel()
                    else:
                        self.queued.setdefault(cid, []).append(dict(req,mine=True,created_at=now()))
                        self.requests[key] = dict(type="queued", conversation_id=cid, request_id=key)
                        await self.frame(req, "queued", code="turn_queued")
                        continue
                await self.begin(req, chat)
                if self.mode == "drop-send":
                    self.mode = "normal"
                    conn.close(1, b"test drop")
        finally:
            self.sockets.discard(send)
            self.followed.pop(send,None)

    async def serve(self, conn, stream):
        recv, send = stream.recv(), stream.send()
        try:
            req = await read(recv)
            kind = req["t"]
            peer = str(conn.remote_id())
            if kind == "pair" and self.allowed != peer:
                if req.get("s") != TEST_S or req.get("v") != 1 or self.allowed:
                    await write(send, dict(state="refused"))
                    return
                self.peers.add(peer)
                digest = hashlib.sha256(b"bob-pair-v1" + TEST_BYTES + self.ep.id().to_bytes() +
                                        conn.remote_id().to_bytes()).digest()
                if __name__ == "__main__": print(f"Compare {int.from_bytes(digest[:4], 'big') % 10000:04d}", flush=True)
                await write(send, dict(state="waiting"))
                if not await asyncio.wait_for(asyncio.shield(self.decision), 600):
                    await write(send, dict(state="refused"))
                    return
                self.allowed = peer
            if self.allowed != peer:
                conn.close(403, b"Phone not allowed")
            elif kind == "pair":
                await write(send, dict(state="allowed", device=DEVICE))
            elif kind == "hello":
                print("hello", flush=True)
                if self.mode == "slow":
                    await asyncio.sleep(19)
                await write(send, dict(v=1, server=dict(name="Test", version="1"), device=DEVICE,
                                       relays=[], now=int(time.time())))
            elif kind == "call":
                if req["path"].startswith("/tasks?") and getattr(self,"task_delay",0):
                    await asyncio.sleep(self.task_delay)
                if req["method"] == "GET" and self.read_delay:
                    await asyncio.sleep(self.read_delay)
                status, body = self.route(req)
                if self.decision_delay and req["method"] == "POST":
                    await asyncio.sleep(self.decision_delay)
                    self.items = []
                if self.pause_response and req["method"] not in ("GET","PUT"):
                    self.pause_response[0].set()
                    await self.pause_response[1].wait()
                await write(send, dict(status=status, body=body))
            elif kind == "socket":
                await self.socket(conn, send, recv)
        except (iroh.IrohError, TimeoutError):
            pass
        finally:
            with suppress(iroh.IrohError):
                await send.finish()

    async def accept(self, incoming):
        with suppress(iroh.IrohError):
            conn = await (await incoming.accept()).connect()
            self.connections.add(conn)
            try:
                while True:
                    self.task(self.serve(conn, await conn.accept_bi()))
            finally:
                self.connections.discard(conn)

    async def listen(self):
        while incoming := await self.ep.accept_next():
            self.task(self.accept(incoming))

    async def start(self):
        self.decision = asyncio.get_running_loop().create_future()
        self.ep = await iroh.Endpoint.bind(iroh.EndpointOptions(
            preset=iroh.preset_minimal(), bind_addr="127.0.0.1:0", alpns=[ALPN]))
        port = self.ep.addr().direct_addresses()[0].split(":")[-1]
        url = "bob://pair?" + urlencode(dict(v=1, k=str(self.ep.id()), r=f"udp://10.0.2.2:{port}", s=TEST_S, n="Test"))
        self.task(self.listen())
        return url

    async def run(self):
        url = await self.start()
        print("Ready. Type make to pair.", flush=True)
        while line := await asyncio.to_thread(sys.stdin.readline):
            cmd = line.strip()
            if cmd == "quit":
                break
            if cmd == "qr":
                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as image:
                    subprocess.run(["qrencode", "-s", "8", "-m", "35", "-o", image.name], input=url.encode(), check=True)
                    print(image.name, flush=True)
            if cmd == "make":
                process = await asyncio.create_subprocess_exec(
                    "adb", "-P", "5038", "-s", "emulator-5580", "shell", "am start -a android.intent.action.VIEW -d "
                    + shlex.quote(url) + " app.bob.companion", stdout=asyncio.subprocess.DEVNULL)
                assert await process.wait() == 0
            if cmd in ("allow", "refuse"):
                if not self.decision.done():
                    self.decision.set_result(cmd == "allow")
                self.decision = asyncio.get_running_loop().create_future()
            if cmd in ("legacy", "tagged"):
                self.legacy = cmd == "legacy"
            if cmd in ("design","large"):
                self.design(cmd=="large")
            if cmd in ("hold","reconnect","slow", "off", "normal", "drop-send", "core-down", "slow-reply", "silent",
                       "concurrency_limit", "turn_storage_unavailable", "archived"):
                self.mode = cmd
            if cmd == "look":
                row = self.change(merge(self.history[-1]["patch"], {"accent": "#08796a"}), "I used pine green.", True)
                await self.emit(type="look_changed", summary="Colours", **{k: row[k] for k in ("revision", "author", "author_kind", "note")})
            if cmd == "remove":
                self.allowed = None
            if cmd in ("remove", "drop", "slow", "off"):
                for conn in list(self.connections):
                    if cmd == "remove":
                        conn.close(403, b"Phone removed")
                    else:
                        conn.close(1, b"test drop")
        await self.ep.close()


if __name__ == "__main__":
    asyncio.run(Door().run())
