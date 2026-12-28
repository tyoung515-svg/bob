"""Transient reply snapshots. Each owner has one ordered stream on this gateway."""

import asyncio
import json
import time
from collections import defaultdict
from contextlib import suppress
from datetime import UTC, datetime

from channel_auth import is_app

OFFERS = sorted(
    """
replies.failure queue.list queue.change queue.remove conversations.list conversations.seen messages.page
conversations.get conversations.create conversations.assign_project conversations.preferences.get
conversations.preferences.update conversations.waking.timer.cancel projects.list projects.get
projects.create projects.update projects.delete projects.restore files.roots files.list files.read
builder.preview builder.project.result projects.board tasks.list tasks.create tasks.change tasks.delete
work.undo work.import calendar.list calendar.create calendar.change calendar.delete calendar.run today
library.list library.create library.change library.delete library.picture library.picture_set decided.list decided.open
""".split()
)

_LABELS = {
    "web_search": "Searched the web",
    "web_fetch": "Read a page",
    "pc_run": "Ran a command on this PC",
    "pc_read": "Read a file on this PC",
    "pc_list": "Listed a folder on this PC",
    "pc_write": "Wrote a file on this PC",
    "pc_open": "Opened something on this PC",
    "pc_info": "Checked this PC's hardware",
    "pc_local": "Used the local model engines",
    "pc_search": "Searched files on this PC",
    "pc_edit": "Changed a file on this PC",
    "result_read": "Read more of an earlier result",
    "memory_save": "Saved a memory",
    "memory_recall": "Looked in memory",
    "list_backends": "Checked available models",
    "get_server_time": "Checked the time",
    "skill_list": "Read its instructions",
    "skill_view": "Read its instructions",
    "ask_operator": "Asked you a question",
    "fs_read": "Read a project file",
    "fs_list": "Read project files",
    "fs_search": "Read project files",
    "shell_run": "Ran a command",
    "checkpoint_restore": "Went back to an earlier version",
    "preview_file": "Looked at the result",
    "task_finish": "Finished",
    **dict.fromkeys(
        ("conversations_find", "conv_search", "conv_expand"), "Looked through past conversations"
    ),
    **dict.fromkeys(("fs_edit", "fs_write", "fs_delete"), "Changed a project file"),
}
_PRESENT = dict(
    zip(
        "Searched Read Ran Listed Wrote Opened Checked Used Changed Saved Looked Asked Finished Went".split(),
        "Searching Reading Running Listing Writing Opening Checking Using Changing Saving Looking Asking Finishing Going".split(),
    )
)

_FILE_ACTIONS = {
    "fs_write": ("change", "Changed"), "fs_edit": ("change", "Changed"),
    "fs_delete": ("delete", "Deleted"), "fs_read": ("read", "Read"),
    "preview_file": ("preview", "Previewed"),
}


def builder_label(tool, outcome, filename, ok, default):
    if outcome == "denied":
        return "Not done, you said no"
    if outcome == "expired":
        return "Not done, the card expired"
    if outcome == "not_started":
        return "Not done, you stopped it"
    if outcome in ("stopped", "stopped_after_start"):
        return "Stopped"
    if outcome == "unknown":
        return "Could not tell what changed"
    asked = outcome in ("proposed", "parked", "pending", "needs_approval")
    failed = not ok or outcome in ("refused", "failed", "needs_workspace")
    if tool in _FILE_ACTIONS:
        verb, past = _FILE_ACTIONS[tool]
        if not filename and not (asked or failed):
            return default
        prefix = "Asked to " + verb if asked else "Could not " + verb if failed else past
        return prefix + " " + (filename or "a project file")
    if tool == "checkpoint_restore":
        return "Asked to go back" if asked else "Could not go back" if failed else default
    if tool == "shell_run":
        if asked:
            return "Asked to run a command"
        if outcome == "failed":
            return "Ran a command that did not pass"
        if failed:
            return "Could not run a command"
    return default


def builder_step(tool, event, default):
    # Older cores only send previews. Use complete JSON fields when present,
    # never splice a partial preview or file contents into the saved step.
    running = event.get("phase") == "start"
    outcome = event.pop("outcome", None)
    filename = event.pop("filename", None)
    note = event.pop("restore_note", None)
    if outcome is None:
        try:
            data = json.loads(event.get("args" if running else "preview", ""))
        except (ValueError, TypeError):
            data = None
        if isinstance(data, dict):
            outcome = data.get("status")
            filename = data.get("path")
            if not running and tool == "checkpoint_restore":
                from core.builder.summary import restore_note
                note = restore_note(data)
    name = ""
    if isinstance(filename, str):
        name = "".join(c for c in filename.rpartition("/")[2] if c.isprintable())[:60]
    if running:
        if outcome == "preparing":
            return "Checking what needs to be done"
        if outcome == "asking":
            if tool in _FILE_ACTIONS:
                return "Asks to " + _FILE_ACTIONS[tool][0] + " " + (name or "a project file")
            return "Asks to run a command" if tool == "shell_run" else "Asks to go back to an earlier version"
        if name and tool in _FILE_ACTIONS:
            verb = {"change":"Changing", "delete":"Deleting", "read":"Reading", "preview":"Previewing"}
            return verb[_FILE_ACTIONS[tool][0]] + " " + name
        return default
    if tool == "checkpoint_restore" and note:
        return note[:500]
    if outcome in ("refused", "failed", "unknown", "needs_workspace"):
        event["ok"] = False
    return builder_label(tool, outcome, name, event.get("ok"), default)


def now():
    return datetime.now(UTC).isoformat()


def following(ws):
    return hasattr(ws, "_follow_chats")


def phone_frame(event):
    if event["type"] == "tool_activity":
        return {k: v for k, v in event.items() if k not in ("args", "preview")}
    return event


_closing = set()


def hang_up(ws):
    """Never drain a stalled transport in the task producing the reply."""
    async def close():
        with suppress(Exception):
            await asyncio.wait_for(ws.close(code=1013, message=b"Please reconnect", drain=False), 5)

    if not getattr(ws, "_hanging_up", False):
        ws._hanging_up = True
        task = asyncio.create_task(close())
        _closing.add(task)
        task.add_done_callback(_closing.discard)


async def deliver(ws, event, *more):
    # Keep a follow batch together without holding up another socket's writes.
    if not hasattr(ws, "_delivery_lock"):
        ws._delivery_lock = asyncio.Lock()
    async with ws._delivery_lock:
        for frame in (event, *more):
            if ws.closed or getattr(ws, "_hanging_up", False) or not ws._generation_current():
                return
            try:
                if is_app(getattr(ws, "_channel_claims", {})):
                    frame = phone_frame(frame)
                await asyncio.wait_for(ws.send_json(frame), 1)
            except (TimeoutError, OSError, RuntimeError):
                hang_up(ws)
                return


class Reply:
    def __init__(self, owner, cid, rid, origin, face):
        self.owner = owner
        self.ids = dict(conversation_id=cid, request_id=rid)
        self.origin = origin
        self.face = face
        self.started = self.updated = now()
        self.parts = []
        self.steps = []
        self.count = self.seq = 0
        self.asking = set()
        self.question = None  # what this reply is waiting for the person to answer

    def frame(self, event):
        return dict(event, **self.ids, turn_origin=self.origin, seq=self.seq)

    def snapshot(self, ws):
        opened = self.ids["conversation_id"] in ws._follow_chats
        return self.frame(
            dict(
                type="reply_so_far",
                text="".join(self.parts) if opened else None,
                steps=[step.copy() for step in self.steps[-40:]],
                question=self.question,
                face_id=self.face,
                started_at=self.started,
                updated_at=self.updated,
            )
        )

    def saved_steps(self, reason=None):
        finished = datetime.now(UTC)
        steps = [step.copy() for step in self.steps[-40:]]
        for step in steps:
            if step["ms"] is None:
                elapsed = finished - datetime.fromisoformat(step["since"])
                step.update(ms=max(0, int(elapsed.total_seconds() * 1000)), ok=False)
                if step["n"] in self.asking:
                    if reason == "approval_expired":
                        step.update(text="Not done, the card expired", ok=True)
                    elif reason == "user":
                        step.update(text="Not done, you stopped it", ok=True)
                    else:
                        step.update(text="Not done, the reply ended", ok=True)
        return steps

    def tool(self, event):
        event = event.copy()
        tool = event["tool"]
        warning = event.pop("warning", None)
        running = event.get("phase") == "start"
        progress = event.get("outcome") if running else None
        step = None
        if not running or progress in ("asking", "running"):
            step = next((s for s in reversed(self.steps) if s["tool"] == tool and s["ms"] is None), None)
        if step and step["n"] in self.asking and event.get("outcome") == "stopped":
            event["outcome"] = "not_started"
        if tool == "ask_operator" and not running:
            self.question = None
        label = _LABELS.get(tool.replace("pc.", "pc_", 1))
        if label and running:
            verb, _, rest = label.partition(" ")
            label = (_PRESENT[verb] + " " + rest).strip()
        if tool in _FILE_ACTIONS or tool in ("shell_run", "checkpoint_restore"):
            label = builder_step(tool, event, label)
        if step is None:
            self.count += 1
            step = dict(n=self.count, tool=tool, since=self.updated)
            self.steps.append(step)
            self.steps = self.steps[-40:]
        if progress == "asking":
            self.asking.add(step["n"])
        else:
            self.asking.discard(step["n"])
        step.update(
            text=label or "Used a tool",
            ms=None if running else event.get("elapsed_ms", 0),
            ok=None if running else bool(event.get("ok")),
        )
        if not running and isinstance(warning, str) and warning:
            event["warning"] = step["warning"] = warning[:500]
        return dict(event, n=step["n"], since=step["since"], step=step["text"])


class LiveReplies:
    def __init__(self, sockets):
        self.sockets = sockets
        self.running = {}
        self.locks = defaultdict(asyncio.Lock)
        self.clock = 0

    def tick(self):
        self.clock = max(self.clock + 1, time.time_ns() // 1_000_000)
        return self.clock

    async def follow(self, owner, ws, chats):
        # Schedule sends in sequence under the owner lock. Only wait after releasing it.
        async with self.locks[owner]:
            ws._follow_chats = set(chats)
            replies = [r for r in self.running.values() if r.owner == owner]
            event = dict(type="following", chats=chats, offers=OFFERS, running=[r.ids for r in replies])
            sending = asyncio.create_task(deliver(ws, event, *(r.snapshot(ws) for r in replies)))
        await sending

    async def replay(self, owner, ws, event):
        async with self.locks[owner]:
            key = owner, event["conversation_id"], event["request_id"]
            if event["type"] == "turn_state":
                # Admission may have raced the first snapshot or final frame.
                if not (reply := self.running.get(key)):
                    return
                event = reply.snapshot(ws)
            elif event["type"] == "message_complete":
                event = dict(
                    event, turn_origin=event.get("turn_origin") or "owner", seq=self.tick(), final=True
                )
            sending = asyncio.create_task(deliver(ws, event))
        await sending

    async def broadcast(self, reply, event=None, *, final=False):
        owner = reply.owner
        cid = reply.ids["conversation_id"]
        key = owner, cid, reply.ids["request_id"]
        async with self.locks[owner]:
            reply.seq = self.tick()
            reply.updated = now()
            if event is None:
                self.running[key] = reply
            elif final:
                self.running.pop(key, None)
                event = dict(event, final=True)
            elif event["type"] == "chunk":
                reply.parts.append(event["content"])
            elif event["type"] == "question":
                reply.question = {key: event.get(key) for key in ("question_id", "question", "choices")}
            elif event["type"] == "tool_activity":
                event = reply.tool(event)
            elif event["type"] == "segment_saved":
                reply.parts.clear()
                event = None
            frame = reply.frame(event) if event else None
            sending = asyncio.gather(
                *(
                    deliver(ws, frame or reply.snapshot(ws))
                    for ws in tuple(self.sockets.get(owner, ()))
                    if following(ws) and (not event or event["type"] != "chunk" or cid in ws._follow_chats)
                ),
                return_exceptions=True,
            )
        await sending
