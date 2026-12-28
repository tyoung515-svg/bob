"""handoff_status: what the server can see of an agent session. Read only."""
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field, StrictStr


class HandoffStatusArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')
    session: StrictStr = Field(
        default='', max_length=128,
        description="The agent session's conversation id (the report's session line); empty lists recent sessions")


@tool(args_schema=HandoffStatusArgs)
async def handoff_status(session: str = '') -> dict:
    """An agent session's state, steps, waits, latest message and outcome.

    With session: that session's state. Without: sessions whose report reached this
    conversation plus your latest agent sessions. Only your own sessions are visible.
    Hand-off cards, Manage and report delivery are app-side and not visible here.
    """
    from core.tools.inspection import call
    return await call('handoff_status', {'session': session} if session else {})


HANDOFF_TOOLS = [handoff_status]
