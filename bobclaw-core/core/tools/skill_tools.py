"""skill_manage (FB F5): Bob writes its own lane skills.

Skill writes go straight through in auto/yolo; approve/suggest
show the change first. The mode is this conversation's PC permission mode when
the Windows app reports one; the lane value BOB_SKILL_WRITES=ask|auto overrides
it. With no mode known Bob is loose by default (auto).
"""
from __future__ import annotations

import json
from typing import Literal

from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field

ASK_MODES = {"approve", "suggest"}


class SkillManageArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["create", "patch", "delete"]
    skill_id: str = Field(description="e.g. coding.debug (lowercase, dots/dashes)")
    summary: str | None = Field(default=None, description="one line: when to use it")
    body: str | None = Field(default=None, description="create: the whole Markdown procedure")
    old: str | None = Field(default=None, description="patch: text in the body to replace")
    new: str | None = Field(default=None, description="patch: replacement text")
    faces: list[str] | None = Field(default=None, description='agents that see it; default all')
    required_tools: list[str] | None = None


async def _mode() -> str:
    try:
        from core.lane_config import get_lane
        forced = get_lane().values.get("BOB_SKILL_WRITES")
        if forced in {"ask", "auto"}:
            return forced
    except Exception:
        pass
    try:
        from core.execution.chat_context import current
        from core.execution.chat_records import POOL
        from core.execution.pc_modes import status
        context = current.get()
        if context and POOL is not None:
            auth = context["authority"]
            _, local = await status(POOL, auth["lane"], auth["owner"], auth.get("credential_epoch"),
                                    context["conversation_id"])
            mode = ((local or {}).get("grant") or {}).get("mode")
            if mode in ASK_MODES:
                return "ask"
    except Exception:
        pass
    return "auto"


def _registered(names):
    from core.tools.registry import registered_tool_names
    unknown = set(names) - registered_tool_names()
    if unknown:
        raise ValueError("unknown tools: " + ", ".join(sorted(unknown)))


@tool(args_schema=SkillManageArgs)
async def skill_manage(action: str, skill_id: str, summary: str | None = None, body: str | None = None,
                       old: str | None = None, new: str | None = None, faces: list[str] | None = None,
                       required_tools: list[str] | None = None) -> str:
    """Create, patch or delete a reusable skill (a SKILL.md procedure in this install's skills folder)."""
    from core import skills
    from core.builder.textedit import resolve_edit
    from core.execution.models import ExecutionError

    try:
        current = skills.catalog().get(skill_id)
        lane_copy = current if current and current.source == "lane" else None
        before = skills.render(current.id, current.summary, current.body, current.faces,
                               current.required_tools, current.version) if current else ""
        if action == "delete":
            if lane_copy is None:
                return json.dumps({"ok": False, "error": "only skills saved in this install can be deleted"
                                   + (" (this one ships with Bob; patch it to override)" if current else "")})
            after = ""
        elif action == "create":
            if lane_copy is not None:
                return json.dumps({"ok": False, "error": "skill exists; use action=patch"})
            if not summary or not body:
                return json.dumps({"ok": False, "error": "create needs summary and body"})
            tools = required_tools or []
            _registered(tools)
            after = skills.render(skill_id, summary, body, faces or "all", tools,
                                  (current.version + 1) if current else 1)
        else:
            if current is None:
                return json.dumps({"ok": False, "error": "no such skill; use action=create"})
            text = current.body
            if old is not None:
                exact, replacement, _ = resolve_edit(text, old, new or "")
                text = text.replace(exact, replacement, 1)
            elif body:
                text = body
            tools = required_tools if required_tools is not None else list(current.required_tools)
            _registered(tools)
            after = skills.render(skill_id, summary or current.summary, text,
                                  faces if faces is not None else current.faces, tools, current.version + 1)
        if after:
            skills.parse(after, source="lane")
    except ExecutionError as exc:
        return json.dumps({"ok": False, "error": exc.detail or exc.code})
    except (ValueError, PermissionError) as exc:
        return json.dumps({"ok": False, "error": str(exc)})

    change = skills.diff(skill_id, before, after)
    if await _mode() == "ask":
        from core.tools.ask import _ask_question
        added = sum(1 for l in change.splitlines() if l.startswith("+") and not l.startswith("+++"))
        removed = sum(1 for l in change.splitlines() if l.startswith("-") and not l.startswith("---"))
        verb = {"create": "Save the new", "patch": "Update the", "delete": "Delete the"}[action]
        head = f"{verb} skill {skill_id}? (+{added}/-{removed} lines)\n"
        answer = await _ask_question(head + change[:900 - len(head)], ["Yes, save it", "No"])
        if not str(answer).lower().startswith("yes"):
            return json.dumps({"ok": False, "error": "the owner did not approve this skill change", "diff": change[:8000]})
    try:
        if action == "delete":
            skills.remove(skill_id)
        else:
            skills.write(skill_id, after)
    except (OSError, PermissionError, ValueError) as exc:
        return json.dumps({"ok": False, "error": str(exc)})
    return json.dumps({"ok": True, "action": action, "skill_id": skill_id, "source": "lane",
                       "diff": change[:8000], "live": "skill_list and skill_view see it now"})


SKILL_TOOLS = [skill_manage]
