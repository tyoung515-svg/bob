"""Model workflow tools. Owner clicks are deliberately absent."""
from typing import Literal
from uuid import uuid4
from langchain_core.tools import tool, StructuredTool
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from core.tools.workflow_context import call


class Args(BaseModel):
    model_config = ConfigDict(extra='forbid')


class StrictEmptyTool(StructuredTool):
    def _to_args_and_kwargs(self, tool_input, tool_call_id):
        # LangChain skips validation for an empty BaseModel schema by default.
        self.args_schema.model_validate(tool_input)
        return super()._to_args_and_kwargs(tool_input, tool_call_id)


class ListArgs(Args):
    cursor: StrictStr | None = None
    limit: StrictInt = 20


class GetArgs(Args):
    id: StrictStr
    revision: StrictInt | None = None


class ProposeArgs(Args):
    inputs: dict
    bindings: dict[str, str]
    expires_at: StrictStr
    request_key: StrictStr
    definition_ref: dict | None = None
    definition: dict | None = None
    project_id: StrictStr | None = None
    workspace: dict | None = None
    run_mode: Literal['auto', 'approve'] = 'auto'
    notification_mode: StrictStr | None = None


class RunArgs(Args):
    run_id: StrictStr


class StatusArgs(RunArgs):
    stage_cursor: StrictStr | None = None
    child_cursor: StrictStr | None = None
    child_limit: StrictInt | None = None
    stage_key: StrictStr | None = None
    cursor: StrictStr | None = None
    wait_cursor: StrictStr | None = None


class EventsArgs(RunArgs):
    after_seq: StrictInt | str | None = None
    limit: StrictInt = Field(default=12,ge=1,le=16)
    wait: float = Field(default=0,ge=0,le=5,strict=True)


class ReportArgs(RunArgs):
    cursor: StrictStr | None = None


class StopArgs(RunArgs):
    request_key: StrictStr


class NotificationsArgs(RunArgs):
    mode: StrictStr
    request_key: StrictStr | None = None


class MessageArgs(StopArgs):
    stage_key: StrictStr
    text: StrictStr


@tool(args_schema=Args)
async def workflows_catalog() -> dict:
    """Read workflow premades, enrolled bindings, availability and limits before suggesting a run.

    The platform checks the review policy when a proposal is made. An unmet
    policy needs the owner's explicit same-model review choice, which is recorded.
    """
    return await call('catalog', {})


workflows_catalog = StrictEmptyTool(name=workflows_catalog.name,
    description=workflows_catalog.description, args_schema=Args,
    coroutine=workflows_catalog.coroutine)


@tool(args_schema=ListArgs)
async def workflows_list(cursor: str | None = None, limit: int = 20) -> dict:
    """List saved workflow definitions visible to this caller, with pagination."""
    return await call('list', {**({'cursor': cursor} if cursor else {}), 'limit': limit})


@tool(args_schema=GetArgs)
async def workflows_get(id: str, revision: int | None = None) -> dict:
    """Read a visible workflow definition and its exact version before proposing it."""
    return await call('get', {'id': id, **({'revision': revision} if revision is not None else {})})


@tool(args_schema=ProposeArgs)
async def workflows_propose(inputs: dict, bindings: dict[str, str], expires_at: str, request_key: str,
        definition_ref: dict | None = None, definition: dict | None = None, project_id: str | None = None,
        workspace: dict | None = None, run_mode: str = 'auto', notification_mode: str | None = None) -> dict:
    """Propose a workflow for multi-stage build, review and fix or longer unattended work.

    Plan with the user first. Explain what it will do, its call/time cost and what
    remains unverified. Choose exactly one definition or definition_ref. This
    returns frozen coverage and an owner review card; only the user's Start click
    runs it. Show the returned action in a bob-action fence. The authenticated
    conversation supplies the origin; it cannot be chosen by a tool argument.

    Minimal new-workspace example (substitute binding IDs from workflows_catalog and
    replace expires_at with server UTC time plus one hour, within catalog limits):
    {"definition_ref":{"id":"premade-plan-build-review-fix","revision":1},
     "inputs":{"task":"Create hello.txt containing hello"},
     "bindings":{"planner":"planner-binding-id","builder":"builder-binding-id","reviewer":"reviewer-binding-id"},
     "workspace":{"create":"Hello workflow"},
     "expires_at":"2026-11-18T12:00:00Z","request_key":"hello-workflow-001"}
    workspace has exactly the key create; omit project_id for a new workspace.
    definition_ref needs both id and revision; omit definition when using it.
    expires_at must be future UTC ending in Z or +00:00, not a local offset.
    Use notification_mode quiet for owner-wait notices only, or default for waits and completion.
    Use fresh request_key and arguments for a corrected refusal; replay an identical
    request_key and identical arguments only after an uncertain acknowledgement.
    """
    args = dict(inputs=inputs, bindings=bindings, expires_at=expires_at,
        request_key=request_key, run_mode=run_mode)
    args.update({k: v for k, v in dict(definition_ref=definition_ref, definition=definition,
        project_id=project_id, workspace=workspace, notification_mode=notification_mode).items() if v is not None})
    return await call('propose', args)


@tool(args_schema=StatusArgs)
async def workflow_run_status(run_id: str, stage_cursor: str | None = None,
        child_cursor: str | None = None, child_limit: int | None = None,
        stage_key: str | None = None, cursor: str | None = None, wait_cursor: str | None = None) -> dict:
    """Read a bounded run summary. Stage rows follow stage_fields. Use next_stage_cursor,
    next_wait_cursor or child_limit/child_cursor to page. Pass stage_key for its
    answer, checks and tool receipts in 8,000-character JSON chunks. Concatenate
    chunk values in offset order using next_cursor as cursor.
    """
    return await call('run', {k:v for k,v in dict(run_id=run_id,stage_cursor=stage_cursor,child_cursor=child_cursor,
        child_limit=child_limit,stage_key=stage_key,cursor=cursor,wait_cursor=wait_cursor).items() if v is not None})


@tool(args_schema=EventsArgs)
async def workflow_run_events(run_id: str, after_seq: int | str | None = None,
        limit: int = 12, wait: float = 0) -> dict:
    """Read the last 1–16 workflow events, or read forward from after_seq.
    Keep next_seq to continue after a short wait of up to five seconds.
    Large event bodies are clipped. Observation does not control execution.
    """
    return await call('events', {'run_id':run_id,'limit':limit,'wait':wait,
                                 **({'after_seq':after_seq} if after_seq is not None else {})})


@tool(args_schema=ReportArgs)
async def workflow_run_report(run_id: str, cursor: str | None = None) -> dict:
    """Read the report or null before it exists. For a large report, concatenate
    the JSON chunks using next_cursor as cursor.
    """
    return await call('report', {'run_id': run_id, **({'cursor':cursor} if cursor is not None else {})})


@tool(args_schema=MessageArgs)
async def workflow_run_message(run_id: str, stage_key: str, text: str, request_key: str) -> dict:
    """Queue steering only for a run originating in this Assistant or Planner conversation.

    A message cannot answer owner gates, widen authority or replace acceptance.
    Reuse the same request key and arguments after a lost acknowledgement.
    """
    return await call('message', dict(run_id=run_id, stage_key=stage_key, text=text, request_key=request_key))


@tool(args_schema=StopArgs)
async def workflow_run_stop(run_id: str, request_key: str) -> dict:
    """Request stop only for a run originating in this Assistant or Planner conversation. Inspect the returned cleanup and terminal state."""
    return await call('stop', dict(run_id=run_id, request_key=request_key))


@tool(args_schema=NotificationsArgs)
async def workflow_run_notifications(run_id: str, mode: str, request_key: str | None = None) -> dict:
    """Set future notices for an enrolled run from this Assistant or Planner conversation.

    Default sends owner-wait and end notices. Quiet sends owner-wait notices only.
    Supply a request key to replay the same change after an uncertain acknowledgement.
    """
    return await call('notifications', dict(run_id=run_id, mode=mode,
                                            request_key=uuid4().hex if request_key is None else request_key))


WORKFLOW_TOOLS = [workflows_catalog, workflows_list, workflows_get, workflows_propose,
    workflow_run_status, workflow_run_events, workflow_run_report, workflow_run_message, workflow_run_stop,
    workflow_run_notifications]
WORKFLOW_READ_NAMES = ['workflows_catalog', 'workflows_list', 'workflows_get',
    'workflow_run_status', 'workflow_run_events', 'workflow_run_report']
