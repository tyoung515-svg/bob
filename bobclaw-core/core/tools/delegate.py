"""delegate (FB F6): hand small jobs to helper agents that run in parallel.

Up to 4 at once by default, on the parent's own seat (same backend and model).
A task may instead name another backend/model this
lane can already run (a preference, like agent_model_set; no credential or approval).
The choice is checked against the lane catalog (LaneConfiguration.require) and fails
only that task when it is not runnable. A seat that
cannot run tools (tool_backend, the turn's own rule) still runs the task as one plain
model call without tools, and its result says so. Each helper is a fresh tool loop of the same agent with a
small context: the task text only, no conversation history. It may use the
parent's tools except the ones that talk to the owner, change memory or skills,
set timers or start more agents. Only each helper's final answer comes back.

Workflows stay the path for durable, multi-stage or unattended work.
"""
from __future__ import annotations

import asyncio
import json
from contextvars import ContextVar
from typing import Annotated

from langchain_core.tools import tool
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

# Set by the tool loop around each tool call: who is calling and on which seat.
parent_turn: ContextVar[dict | None] = ContextVar("delegate_parent_turn", default=None)
depth: ContextVar[int] = ContextVar("delegate_depth", default=0)

# Tools a helper never gets: owner questions, durable memory/skill/timer changes, more agents.
HELPER_EXCLUDED = frozenset({
    "work_change", "look_change", "look_undo", "look_save", "look_use",
    "delegate", "ask_operator", "memory_save", "memory_retire", "memory_correct", "skill_manage",
    "wake_timer_set", "wake_timer_cancel", "work_start", "work_team_start", "work_team_save",
    "work_recipe_save", "workflows_propose", "workflow_run_message", "workflow_run_stop",
    "agent_model_set", "agent_model_clear", "create_team", "create_project", "pc_task_finish",
})
HELPER_ROUNDS = 40
RESULT_CHARS = 6000
MAX_TASKS = 10
TOOLLESS_NOTE = "This model cannot use tools here: answer from the task and context alone, and say what you could not check."
HELPER_NOTE = ("You are a helper running one delegated task for the main agent, which will read your final "
               "answer. Work only on this task with the tools you have. You cannot ask the owner anything. "
               "Finish with a concise result: what you found or did, the evidence (paths, line numbers, "
               "commands and their results), and anything you could not check.")


# Some models send null for an argument they leave out; read it as omitted. The schema
# stays a plain string, which keeps the tool definition short.
NullAsEmpty = Annotated[str, BeforeValidator(lambda value: "" if value is None else value)]


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str = Field(min_length=1, max_length=4000, description="what the helper should do or find")
    context: str | None = Field(default=None, max_length=12000, description="facts, paths or constraints it needs")
    backend: NullAsEmpty = Field(default="", max_length=64, description="omit for yours")
    model: NullAsEmpty = Field(default="", max_length=200, description="omit for its default")


class DelegateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tasks: list[Task] = Field(min_length=1, max_length=MAX_TASKS)


def parallel_limit() -> int:
    try:
        from core.lane_config import get_lane
        value = int(get_lane().values.get("BOB_DELEGATE_PARALLEL", "4"))
    except Exception:
        value = 4
    return max(1, min(10, value))


class SeatUnavailable(Exception):
    pass


def _level(effort):
    return getattr(effort, "requested", effort)


def runnable_seats() -> str:
    """Available catalog rows as 'backend (model, model)'; the list unrunnable choices name."""
    from core.backends._lc_openai import tool_backend
    from core.lane_config import get_lane, selectable_backends
    lane = get_lane()
    selectable = selectable_backends()
    rows = [f"{name} ({', '.join(row.models) or 'its default model'}{'' if tool_backend(name) else '; no tools'})"
            for name, row in sorted(lane.backends.items())
            if row.available and name in selectable]
    return "; ".join(rows) or "none besides your own seat"


def _parent_model(parent):
    if parent.get("model_override"):
        return parent["model_override"]
    try:
        from core.lane_config import configured_mode, get_lane
        row = get_lane().backends.get(parent["backend"]) if configured_mode() else None
        return row.model if row else None
    except Exception:
        return None


def choose_seat(parent, task) -> dict:
    """The helper's _run_tool_loop seat. No choice: exactly the parent's call, unchanged."""
    if not task.get("backend") and not task.get("model"):
        return dict(backend=parent["backend"], model_override=parent.get("model_override"), tools=True,
                    effort=parent.get("effort") or None, report=dict(backend=parent["backend"],
                    model=_parent_model(parent), **({"effort": _level(parent["effort"])} if parent.get("effort") else {})))
    from core.lane_config import configured_mode, get_lane, require_backend, selectable_backends, LaneConfigurationError
    requested = task.get("backend") or parent["backend"]
    if not configured_mode():
        raise SeatUnavailable("choosing a helper's backend or model needs a configured lane; omit backend and model")
    try:
        row = get_lane().require(requested, task.get("model"))
        require_backend(row.backend, task.get("model") or row.model)
    except (LaneConfigurationError, ValueError) as exc:
        raise SeatUnavailable(f"{requested}{' / ' + task['model'] if task.get('model') else ''} is not runnable "
                              f"here: {exc}. Runnable: {runnable_seats()}") from None
    if row.backend not in selectable_backends():
        raise SeatUnavailable(f"{row.backend} has no selectable model here. Runnable: {runnable_seats()}")
    model = task.get("model") or row.model
    if not model:
        raise SeatUnavailable(f"{row.backend} needs a model; choose one of: {', '.join(row.models) or 'none'}")
    from core.backends._lc_openai import tool_backend
    tools = bool(tool_backend(row.backend))
    report = dict(backend=row.backend, model=model)
    if not tools:
        report.update(tools=False, note="ran without tools: " + (
            row.row().get("tool_unavailable_reason") or "this provider cannot run Bob's tools"))
    effort = None
    if parent.get("effort"):
        level = _level(parent["effort"])
        if not tools and row.backend != "openai_codex":
            pass  # the plain call carries effort only for openai_codex, as the chat turn does
        elif row.backend == parent["backend"] and model == _parent_model(parent):
            effort = parent["effort"]
        else:
            from core.model_choices import effort_choices
            if level in effort_choices(row.backend, model, row=row.row()):
                if row.backend == "openai_codex":
                    from core.backends.openai_codex import ReasoningEffort
                    effort = ReasoningEffort(level)
                else:
                    effort = level
        report.update({"effort": level} if effort else {"effort_dropped": level})
    return dict(backend=row.backend, model_override=model, tools=tools, effort=effort, report=report)


def _helper_writer(writer, index):
    if writer is None:
        return None

    def forward(event):
        if isinstance(event, dict) and event.get("type") not in {"token", "model_usage", "model_observation"}:
            writer({**event, "helper": index})
    return forward


@tool(args_schema=DelegateArgs)
async def delegate(tasks: list) -> str:
    """Run 1-10 independent tasks in parallel helper agents (fresh context, your tools, no owner questions); returns each result with its backend/model. A task may set backend/model (bob_guide models)."""
    parent = parent_turn.get()
    if parent is None:
        return json.dumps({"ok": False, "error": "delegate is only available inside an agent turn"})
    if depth.get() > 0:
        return json.dumps({"ok": False, "error": "helpers cannot delegate further"})
    from core.nodes import execute

    gate = asyncio.Semaphore(parallel_limit())

    async def run(index, task):
        task = task if isinstance(task, dict) else task.model_dump()
        prompt = HELPER_NOTE + "\n\nTask: " + task["goal"] + (
            "\n\nContext from the main agent:\n" + task["context"] if task.get("context") else "")
        try:
            seat = choose_seat(parent, task)
        except Exception as exc:  # an unrunnable choice fails only this task, before any model call
            requested = {k: task[k] for k in ("backend", "model") if task.get(k)}
            return {"task": index + 1, "status": "error", "requested": requested,
                    "result": str(exc) if isinstance(exc, SeatUnavailable) else f"{type(exc).__name__}: {exc}"}
        async with gate:
            token = depth.set(depth.get() + 1)
            try:
                if seat["tools"]:
                    reply = await execute._run_tool_loop(
                        [{"role": "user", "content": prompt}], seat["backend"], parent["face_id"],
                        _helper_writer(parent.get("writer"), index), model_override=seat["model_override"],
                        **({"effort": seat["effort"]} if seat["effort"] else {}))
                else:
                    reply = await execute._stream_and_collect(
                        [{"role": "user", "content": prompt + "\n\n" + TOOLLESS_NOTE}], seat["backend"],
                        seat["model_override"], _helper_writer(parent.get("writer"), index),
                        **({"effort": seat["effort"]} if seat["effort"] else {}))
                text = str(reply)
                status = getattr(reply, "stopped_reason", None) or "finished"
            except Exception as exc:  # one helper failing must not lose the others' results
                text, status = f"{type(exc).__name__}: {exc}", "error"
            finally:
                depth.reset(token)
        return {"task": index + 1, "status": status, **seat["report"], "result": text[:RESULT_CHARS],
                **({"truncated": True} if len(text) > RESULT_CHARS else {})}

    results = await asyncio.gather(*(run(i, t) for i, t in enumerate(tasks)))
    return json.dumps({"ok": True, "helpers": len(results), "results": results})


DELEGATE_TOOLS = [delegate]
