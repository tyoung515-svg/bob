"""
BoBClaw Core — aiohttp app factory and REST handlers

This module wires the core's public HTTP surface:

    GET  /health                  — liveness probe
    GET  /api/faces               — lightweight face summaries
    GET  /api/faces/{face_id}     — full Face profile
    GET  /api/models/local        — discovered local model backends
    POST /api/chat                — SSE streaming chat turn (B1b)
    POST /api/chat/approval       — resume after approval (B1c)
    GET  /api/graph/topology      — compiled orchestration DAG export (G1)

State is injected via :func:`build_app` so tests can construct an
application with stubs.  ``start.py`` is the production entry point
that supplies the real ``FaceRegistry``, ``LocalModelRouter``, compiled
LangGraph, and asyncpg pool.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import uuid
from time import perf_counter
from typing import Any, Optional

import asyncpg
from aiohttp import web
from langgraph.types import Command

from api.ws_protocol import (
    approval_request_event,
    chunk_event,
    error_event,
    message_complete_event,
)
from core.backends.local_router import LocalModelRouter
from core.lane_config import (configured_mode, get_lane, catalog, selectable_backends,
                              agent_service_definitions)

from core.config import (
    GRAPH_RECURSION_LIMIT,
    KNOWN_BACKENDS,
    MAX_FANOUT_WIDTH_BY_BACKEND,
    MAX_WORKER_USD_BY_BACKEND,
    config,
)
from core import teams, team_proposer
from core.faces.registry import FaceRegistry, get_registry
from core.memory.bootstrap import get_memory
from core.memory.exceptions import L1ValidationFailed, MemoryConfigError

logger = logging.getLogger(__name__)

_DISCONNECT_ERRORS = (ConnectionResetError,)

# Cloud backends wired into execute_node, in display order. Each tuple is
# (backend name, config API-key attr, config default-model attr). The
# ``available`` flag in /api/models/available is key-present for these — a
# backend with no API key configured is wired but not usable.
_CLOUD_BACKENDS: tuple[tuple[str, str, str], ...] = (
    ("claude_api", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL"),
    ("deepseek_v4_flash", "DEEPSEEK_API_KEY", "DEEPSEEK_MODEL"),
    ("kimi_code", "KIMI_API_KEY", "KIMI_MODEL"),
    ("kimi_platform", "MOONSHOT_API_KEY", "KIMI_PLATFORM_MODEL"),
    ("minimax", "MINIMAX_API_KEY", "MINIMAX_MODEL"),
    ("gemini_flash", "GOOGLE_API_KEY", "GEMINI_FLASH_MODEL"),
    ("gemini_pro", "GOOGLE_API_KEY", "GEMINI_PRO_MODEL"),
    ("gemini_deep_research", "GOOGLE_API_KEY", "GEMINI_DEEP_RESEARCH_MODEL"),
    ("glm_5_3_flash_or", "OPENROUTER_API_KEY", "OPENROUTER_GLM_FLASH_MODEL"),
)


async def _safe_write(
    response: web.StreamResponse,
    data: bytes,
    conversation_id: str,
) -> bool:
    """Write SSE data to the stream; return False if the client disconnected."""
    try:
        await response.write(data)
        return True
    except _DISCONNECT_ERRORS:
        logger.info(
            "client disconnected mid-stream, conversation=%s", conversation_id,
        )
        return False


# ─── Typed app-state keys (suppresses NotAppKeyWarning) ───────────────────────
FACES_KEY: web.AppKey[FaceRegistry] = web.AppKey("faces", FaceRegistry)
ROUTER_KEY: web.AppKey[LocalModelRouter] = web.AppKey("router", LocalModelRouter)
POOL_KEY: web.AppKey[asyncpg.Pool] = web.AppKey("pg_pool", asyncpg.Pool)
GRAPH_KEY: web.AppKey[Any] = web.AppKey("graph", object)

# approval_id -> thread_id.  An approval request is identified by a fresh
# UUID; /api/chat/approval (B1c) will look up the thread_id to resume the
# corresponding LangGraph execution.  Process-local for now.
APPROVALS_KEY: web.AppKey[dict] = web.AppKey("approvals", dict)
# Prevent concurrent replay while leaving the approval mapping intact until a
# resumed graph reaches a terminal completion.
APPROVALS_IN_FLIGHT_KEY: web.AppKey[set] = web.AppKey("approvals_in_flight", set)


routes = web.RouteTableDef()

# MS9-W1 — the U7/U8 council-theater lifecycle + completion frames. The chat SSE relay
# below forwards these custom-channel frames to the client ONLY when the turn opted into
# emit_events (the app's Council theater). Absent opt-in ⇒ the relay drops them exactly as
# today (only ``type == "token"`` was ever forwarded) ⇒ byte-identical. council_seat /
# council_synth are ungated telemetry, so relay-gating (not source-gating) is what keeps a
# council turn WITHOUT emit_events byte-identical.
_COUNCIL_SSE_FRAME_TYPES = frozenset({"council_event", "council_seat", "council_synth"})


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _sse_line(obj: dict) -> bytes:
    """Render a dict as a single ``data: ...\\n\\n`` SSE frame (utf-8)."""
    return f"data: {json.dumps(obj)}\n\n".encode("utf-8")


def _rough_tokens(text: str) -> int:
    """Rough char→token estimate (~4 chars per token).

    Used for response metadata until a proper tokenizer is wired in.
    """
    return max(1, len(text) // 4) if text else 0


# ─── Handlers ─────────────────────────────────────────────────────────────────

@routes.get("/health")
async def health(request: web.Request) -> web.Response:
    """Liveness probe, always 200. A core that is only half open says what it still waits for."""
    from core.execution.api import not_open
    if waiting := not_open(request.app):
        return web.json_response({"status": "starting", "ready": False, "waiting_for": waiting})
    return web.json_response({"status": "ok"})


@routes.post("/api/bob-guide")
async def bob_guide(request: web.Request) -> web.Response:
    """Lane-local read-only guide; the authenticated gateway supplies visible faces."""
    from core.guide import render
    body = await request.json()
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text='guide request must be an object')
    visible = body.get('visible_faces')
    if not isinstance(visible, list) or any(not isinstance(f, str) for f in visible):
        raise web.HTTPBadRequest(text='visible_faces required')
    try:
        payload = await render(body.get('topic', 'index'), registry=request.app[FACES_KEY],
                               face_id=body.get('face_id') or None, visible_faces=visible)
    except PermissionError:
        raise web.HTTPForbidden(text='face outside guide scope')
    except ValueError:
        raise web.HTTPBadRequest(text='invalid or oversized guide topic')
    return web.json_response(payload)


@routes.get("/api/faces")
async def list_faces(request: web.Request) -> web.Response:
    """Return compact summaries of every configured Face."""
    if configured_mode():
        await catalog(request.app[ROUTER_KEY])
    registry = request.app[FACES_KEY]
    return web.json_response([s.model_dump() for s in registry.list_faces()])


@routes.get("/api/agent-services/definitions")
async def agent_services_definitions(request: web.Request) -> web.Response:
    """Sanitized service snapshot from the same authority as the core catalogs."""
    if configured_mode():
        definitions = agent_service_definitions(await catalog(request.app[ROUTER_KEY]))
        return web.json_response({"mode": "configured", **definitions})
    from core.roster import get_roster
    services = get_roster().agent_services
    return web.json_response({
        "mode": "deployment",
        "models": {k: v.as_supplied() for k, v in services.models.items()},
        "teams": {k: v.as_supplied() for k, v in services.teams.items()},
        "worker_choices": services.worker_choices,
    })


@routes.get("/api/faces/{face_id}")
async def get_face(request: web.Request) -> web.Response:
    """Return the full Face profile, or 404 if unknown."""
    if configured_mode():
        await catalog(request.app[ROUTER_KEY])
    registry = request.app[FACES_KEY]
    face_id = request.match_info["face_id"]
    try:
        face = registry.get_face(face_id)
    except KeyError:
        return web.json_response(
            error_event(f"Unknown face_id: {face_id}", code="face_not_found"),
            status=404,
        )
    return web.json_response(face.model_dump())


# ─── /api/routing-view — JOAT v0 read surface ─────────────────────────────────

async def _build_routing_view(registry: FaceRegistry, team: Optional[str] = None) -> dict:
    """Compute the live faces → roles → resolved-backends map under *team* (or the
    process-active team when None) by calling ``teams.resolve`` per face.

    Read-only; no mutation. ``team`` previews a specific fleet; None reflects the
    process default (BOBCLAW_TEAM env, else per-face).
    """
    from core.backends._lc_openai import TOOL_CAPABLE_BACKENDS

    rows = []
    preferences = {}
    if configured_mode():
        from core.agent_models import view
        preferences = {r['id']:r for r in view([b.row() for b in get_lane().backends.values()], registry)['agents']}
    for face in registry.all_faces():
        preference = preferences.get(face.id)
        resolved = (preference['effective']['backend'] if preference else await teams.resolve(
            face.role, face=face, want_tools=bool(face.allowed_tools), team=team
        ))
        rows.append(
            {
                "id": face.id,
                "role": face.role,
                "preferred_backend": face.preferred_backend,
                "resolved_backend": resolved,
                "escalation_chain": [] if preference else teams.escalation_chain(face.role, face=face, team=team),
                **({k:preference[k] for k in ('assignment','effective','source','runnable','reason')} if preference else {}),
                "tool_capable": resolved in TOOL_CAPABLE_BACKENDS,
            }
        )
    return {
        "active_team": team or teams.get_active_team(),
        "teams": teams.known_teams(),
        # JOAT v1: True once start.py has installed the live health-walk probe — then
        # resolved_backend reflects per-backend health_check()/throttle-pin state and
        # walks the escalation chain. Under the no-op default (tests / un-wired) it is
        # the DECLARED team mapping, so a reader doesn't trust it as health-checked.
        "live_probe": teams.health_probe_is_live(),
        "faces": rows,
    }


def _render_routing_table(view: dict) -> str:
    """Plain-text table of the routing view — the JOAT v0 'text view'."""
    _live = bool(view.get("live_probe", False))
    _note = ("resolved = health-checked, walks escalation chain" if _live
             else "resolved = declared mapping, not health-checked")
    out = [
        f"active_team: {view['active_team'] or '(default - per-face)'}",
        f"teams:       {', '.join(view['teams'])}",
        f"live_probe:  {str(_live).lower()} ({_note})",
        "",
        f"{'FACE':<22} {'ROLE':<8} {'RESOLVED':<18} {'ESCALATION':<28} TOOLS",
        "-" * 86,
    ]
    for f in view["faces"]:
        out.append(
            f"{f['id']:<22} {(f['role'] or '-'):<8} {f['resolved_backend']:<18} "
            f"{' -> '.join(f['escalation_chain']):<28} {'yes' if f['tool_capable'] else ''}"
        )
    return "\n".join(out) + "\n"


@routes.get("/api/routing-view")
async def routing_view(request: web.Request) -> web.Response:
    """The live faces→roles→resolved-backends map + active team (JOAT v0).

    Read-only. ``?team=<name>`` previews a fleet without changing the process env;
    ``?format=text`` returns a plain-text table instead of JSON.
    """
    if configured_mode():
        await catalog(request.app[ROUTER_KEY])
    registry = request.app[FACES_KEY]
    team_q = request.query.get("team") or None
    if team_q is not None and team_q not in teams.known_teams():
        return web.json_response(
            error_event(
                f"Unknown team: {team_q}; known: {teams.known_teams()}",
                code="unknown_team",
            ),
            status=400,
        )
    view = await _build_routing_view(registry, team=team_q)
    if request.query.get("include_lane_default") == "1" and configured_mode():
        view["lane_default_backend"] = get_lane().default_backend
    if request.query.get("format") == "text":
        return web.Response(text=_render_routing_table(view), content_type="text/plain")
    return web.json_response(view)


# ─── /api/graph/topology — orchestration DAG export (G1) ──────────────────────

@routes.get("/api/graph/topology")
async def graph_topology(request: web.Request) -> web.Response:
    """The compiled orchestration graph as inspectable data (G1).

    Read-only. Sourced from the running compiled LangGraph (``get_graph()``), never a
    hand-maintained node list. Query params::

        ?format=json     (default) nodes + edges + council-shape overlay
        ?format=mermaid  the compiled DAG as mermaid + council fan-out overlay
        ?format=text     a plain-text node/edge/council table
        ?observed=<flight_id>  the observed-topology view (a documented gap — see below)

    Observed topology is a documented capability gap: orchestration events are emitted
    live but not persisted per-flight, so an after-the-fact observed view is not
    available. ``?observed=`` returns that gap + the live-tap design, not an error.
    """
    from core import graph_topology as gt

    graph = request.app.get(GRAPH_KEY)  # None ⇒ gt builds a fresh (identical) graph

    observed = request.query.get("observed")
    if observed is not None:
        return web.json_response(gt.observed_topology_gap(observed or None))

    fmt = request.query.get("format") or "json"
    if fmt not in gt.VALID_FORMATS:
        return web.json_response(
            error_event(
                f"Unknown format {fmt!r}; valid: {', '.join(gt.VALID_FORMATS)}",
                code="invalid_format",
            ),
            status=400,
        )
    try:
        if fmt == "mermaid":
            return web.Response(text=gt.render_mermaid(graph), content_type="text/plain")
        if fmt == "text":
            return web.Response(text=gt.render_text(graph), content_type="text/plain")
        return web.json_response(gt.build_topology(graph))
    except Exception:
        # A read-only introspection surface must never 500 with a raw trace — the
        # graph build / mermaid render is deterministic today, but a future graph
        # breakage should surface as a clean, logged error, not a stack dump.
        logger.exception("graph topology export failed (format=%s)", fmt)
        return web.json_response(
            error_event("topology export failed", code="topology_error"),
            status=500,
        )


# ─── /api/teams — JOAT team store (list / create / delete) ─────────────────────

@routes.get("/api/teams")
async def list_teams_endpoint(request: web.Request) -> web.Response:
    """All selectable teams (built-in + custom) with their role→backend config."""
    return web.json_response({"items": teams.list_teams()})


@routes.post("/api/teams")
async def create_team_endpoint(request: web.Request) -> web.Response:
    """Create a custom team from ``{name, roles:{role:{backend, escalation_chain}}}``.

    Validation errors (bad name, built-in collision, unknown backend/role,
    duplicate) → 400; built-ins are never mutated.
    """
    try:
        body = await request.json()
    except Exception:
        return web.json_response(
            error_event("invalid JSON body", code="invalid_json"), status=400
        )
    try:
        created = teams.create_team(
            (body or {}).get("name") or "",
            (body or {}).get("roles") or {},
            overwrite=bool((body or {}).get("overwrite")),
        )
    except ValueError as exc:
        return web.json_response(error_event(str(exc), code="invalid_team"), status=400)
    return web.json_response(created, status=201)


@routes.delete("/api/teams/{name}")
async def delete_team_endpoint(request: web.Request) -> web.Response:
    """Delete a custom team. Built-ins → 400; unknown custom → 404."""
    name = request.match_info["name"]
    try:
        removed = teams.delete_team(name)
    except ValueError as exc:
        return web.json_response(error_event(str(exc), code="invalid_team"), status=400)
    if not removed:
        return web.json_response(
            error_event(f"team {name!r} not found", code="not_found"), status=404
        )
    return web.json_response({"status": "deleted", "name": name})


@routes.get("/api/flights")
async def list_flights_endpoint(request: web.Request) -> web.Response:
    """All flights (the supervisor's registry), optional ``?status=`` filter."""
    from core.flight import service as flight_service

    status_q = request.query.get("status") or None
    return web.json_response({"items": await flight_service.list_flights(status=status_q)})


@routes.post("/api/flights")
async def create_flight_endpoint(request: web.Request) -> web.Response:
    """Create a flight from ``{flight_id, name, project?, budget_usd?, priority?}``.
    Duplicate id / invalid field → 400."""
    from core.flight import service as flight_service

    try:
        body = await request.json()
    except Exception:
        return web.json_response(error_event("invalid JSON body", code="invalid_json"), status=400)
    body = body or {}
    try:
        flight = await flight_service.create_flight(
            (body.get("flight_id") or "").strip(),
            (body.get("name") or "").strip() or (body.get("flight_id") or ""),
            project=body.get("project"),
            budget_usd=body.get("budget_usd"),
            priority=int(body.get("priority") or 0),
        )
    except ValueError as exc:
        return web.json_response(error_event(str(exc), code="invalid_flight"), status=400)
    return web.json_response(flight.to_dict(), status=201)


@routes.get("/api/flights/{flight_id}")
async def get_flight_endpoint(request: web.Request) -> web.Response:
    """A flight + its live budget status (spend vs budget). 404 if unknown."""
    from core.flight import service as flight_service

    detail = await flight_service.flight_detail(request.match_info["flight_id"])
    if detail is None:
        return web.json_response(error_event("flight not found", code="not_found"), status=404)
    return web.json_response(detail)


@routes.patch("/api/flights/{flight_id}")
async def update_flight_endpoint(request: web.Request) -> web.Response:
    """Update mutable fields (name/project/budget_usd/priority/status). Unknown field /
    bad status → 400; unknown flight → 404."""
    from core.flight import service as flight_service

    try:
        body = await request.json()
    except Exception:
        return web.json_response(error_event("invalid JSON body", code="invalid_json"), status=400)
    fields = {k: v for k, v in (body or {}).items()
              if k in {"name", "project", "budget_usd", "priority", "status"}}
    try:
        updated = await flight_service.update_flight(request.match_info["flight_id"], **fields)
    except ValueError as exc:
        return web.json_response(error_event(str(exc), code="invalid_flight"), status=400)
    if updated is None:
        return web.json_response(error_event("flight not found", code="not_found"), status=404)
    return web.json_response(updated)


@routes.delete("/api/flights/{flight_id}")
async def delete_flight_endpoint(request: web.Request) -> web.Response:
    from core.flight import service as flight_service

    removed = await flight_service.delete_flight(request.match_info["flight_id"])
    if not removed:
        return web.json_response(error_event("flight not found", code="not_found"), status=404)
    return web.json_response({"status": "deleted", "flight_id": request.match_info["flight_id"]})


@routes.get("/api/backends")
async def list_backends_endpoint(request: web.Request) -> web.Response:
    """The backend palette for the team-builder: every registered backend with its
    per-worker USD cost cap + max fan-out width, plus the role vocabulary."""
    from core.config import MAX_FANOUT_WIDTH_BY_BACKEND, MAX_WORKER_USD_BY_BACKEND
    if configured_mode():
        await catalog(request.app[ROUTER_KEY])
    items = [
        {
            "backend": b,
            "max_usd_per_worker": MAX_WORKER_USD_BY_BACKEND[b],
            "max_fanout_width": MAX_FANOUT_WIDTH_BY_BACKEND.get(b),
        }
        for b in sorted(selectable_backends())
    ]
    return web.json_response({"items": items, "roles": list(teams.ROLES)})


@routes.post("/api/teams/propose")
async def propose_team_endpoint(request: web.Request) -> web.Response:
    """Ask the team-builder assistant for a JOAT team proposal for a free-text goal.
    Returns ``{goal, name, roles, raw}`` (validated to known backends); never
    persists — the UI fills the builder form for review + Save."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    goal = (body or {}).get("goal") or ""
    proposal = await team_proposer.propose_team(goal)
    return web.json_response(proposal)


@routes.post("/api/teams/refine")
async def refine_team_endpoint(request: web.Request) -> web.Response:
    """One team-builder refine turn: ``{message, history?, draft?}`` → ``{reply, draft,
    raw}``. Multi-turn (the client threads history + draft each round); never persists."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    out = await team_proposer.refine_team(
        (body or {}).get("message") or "",
        history=(body or {}).get("history") or [],
        draft=(body or {}).get("draft"),
    )
    return web.json_response(out)


# ─── /api/profiles — full profile envelopes (superset of teams) ────────────────

@routes.get("/api/profiles")
async def list_profiles_endpoint(request: web.Request) -> web.Response:
    """All profiles (built-in + custom) as full envelopes (roles + role_prompts +
    shape + bounds + schedule)."""
    return web.json_response({"items": teams.list_profiles()})


@routes.get("/api/profiles/{name}")
async def get_profile_endpoint(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    env = teams.load_profile(name)
    if env is None:
        return web.json_response(
            error_event(f"profile {name!r} not found", code="not_found"), status=404
        )
    return web.json_response(env)


@routes.post("/api/profiles")
async def create_profile_endpoint(request: web.Request) -> web.Response:
    """Create a profile from ``{name, roles, shape?, synth_backend?, protocol_bounds?,
    seats?, schedule?}``. Validation errors → 400."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response(error_event("invalid JSON body", code="invalid_json"), status=400)
    name = (body or {}).get("name") or ""
    profile = {k: v for k, v in (body or {}).items() if k not in ("name", "overwrite")}
    try:
        created = teams.create_profile(name, profile, overwrite=bool((body or {}).get("overwrite")))
    except ValueError as exc:
        return web.json_response(error_event(str(exc), code="invalid_profile"), status=400)
    return web.json_response(created, status=201)


@routes.delete("/api/profiles/{name}")
async def delete_profile_endpoint(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    try:
        removed = teams.delete_team(name)  # same YAML store
    except ValueError as exc:
        return web.json_response(error_event(str(exc), code="invalid_profile"), status=400)
    if not removed:
        return web.json_response(
            error_event(f"profile {name!r} not found", code="not_found"), status=404
        )
    return web.json_response({"status": "deleted", "name": name})


@routes.get("/api/models/local")
async def list_local_models(request: web.Request) -> web.Response:
    """Probe Ollama and LM Studio; return reachable backends with models."""
    router = request.app[ROUTER_KEY]
    backends = await router.discover()
    return web.json_response(
        [
            {"name": b.name, "url": b.url, "models": b.models}
            for b in backends
        ]
    )


@routes.get("/api/models/available")
async def list_available_models(request: web.Request) -> web.Response:
    """Return every wired backend with an ``available`` flag.

    Drives the UI's pin selector (PLAN.md T3): the frontend offers "Auto"
    (unpinned, default) plus a pick from these. ``available`` reflects whether
    the backend can actually serve a turn right now:

    * ``local`` — at least one reachable Ollama/LM Studio backend
      (``router.discover()``); ``models`` lists what those backends expose.
    * cloud backends — the API key is configured (key-present); ``model`` is
      the configured default model id for that backend.
    * ``opencode_serve`` — at least one OpenCode instance is configured.

    A backend that is wired but unconfigured is returned with
    ``available: false`` so the UI can show (and disable) it.
    """
    if configured_mode():
        rows = await catalog(request.app[ROUTER_KEY])
        for row in rows:
            row.pop("kind", None)
        return web.json_response(rows)
    router = request.app[ROUTER_KEY]
    try:
        local_backends = await router.discover()
    except Exception:
        logger.warning("local backend discovery failed", exc_info=True)
        local_backends = []
    local_models = sorted(
        {m for b in local_backends for m in (b.models or [])}
    )

    result: list[dict] = [
        {
            "backend": "local",
            "available": bool(local_backends),
            "model": None,
            "models": local_models,
        }
    ]
    for name, key_attr, model_attr in _CLOUD_BACKENDS:
        lapsed = name in _unavailable_backends()
        entry = {
            "backend": name,
            "available": bool(getattr(config, key_attr, "")) and not lapsed,
            "model": getattr(config, model_attr, None),
        }
        if lapsed:
            entry["unavailable_reason"] = "entitlement_lapsed"
        result.append(entry)
    signin = get_lane().backends.get("openai_codex")
    if signin is not None:
        entry = signin.row()
        entry.pop("kind", None)
        result.append(entry)
    # claude_code (planning tier) — the subscription CLI, NOT key-gated: it runs
    # the genuine ``claude`` binary under the user's OAuth login. Available when
    # the binary resolves on PATH (or CC_CLI_PATH points at it). which() only,
    # no spawn — this endpoint is polled by the UI status strip.
    result.append(
        {
            "backend": "claude_code",
            "available": bool(shutil.which(config.CC_CLI_PATH or "claude")),
            "model": None,
        }
    )
    # agy_code (Gemini Second Voice) — subscription CLI, NOT key-gated. AGY_CLI_PATH
    # is an absolute path (agy is not on PATH); which() echoes an absolute exe back.
    result.append(
        {
            "backend": "agy_code",
            "available": bool(shutil.which(config.AGY_CLI_PATH or "agy")),
            "model": None,
        }
    )
    result.append(
        {
            "backend": "opencode_serve",
            "available": bool(config.opencode_instances_parsed()),
            "model": None,
        }
    )
    from core.model_choices import with_choices
    return web.json_response([with_choices(row) for row in result])


# ─── Unified backend catalog (F3, 2026-10-01) ───────────────────────────────
# /api/models/available only knows key-present cloud backends + local + the
# three CLI probes that were added ad hoc — so the MCP list_backends tool and
# the face's own router view disagreed (12 vs 17). This endpoint exposes the
# ROUTER view (every backend in KNOWN_BACKENDS, which derives from
# MAX_WORKER_USD_BY_BACKEND) with an honest availability probe per kind:
# cloud = API-key-present, cli = binary resolves (or instances configured),
# local = discovery finds a reachable server.

# backend → (api-key config attr, default-model config attr)
_CATALOG_CLOUD: dict[str, tuple[str, str]] = {
    "claude_api": ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL"),
    "deepseek_v4_flash": ("DEEPSEEK_API_KEY", "DEEPSEEK_MODEL"),
    "deepseek_v4": ("DEEPSEEK_API_KEY", "DEEPSEEK_MODEL"),
    "kimi_code": ("KIMI_API_KEY", "KIMI_MODEL"),
    "kimi_platform": ("MOONSHOT_API_KEY", "KIMI_PLATFORM_MODEL"),
    "minimax": ("MINIMAX_API_KEY", "MINIMAX_MODEL"),
    "gemini_flash": ("GOOGLE_API_KEY", "GEMINI_FLASH_MODEL"),
    "gemini_pro": ("GOOGLE_API_KEY", "GEMINI_PRO_MODEL"),
    "gemini_deep_research": ("GOOGLE_API_KEY", "GEMINI_DEEP_RESEARCH_MODEL"),
    "glm_5_3": ("ZAI_API_KEY", "ZAI_MODEL"),
    "glm_5_3_flash_or": ("OPENROUTER_API_KEY", "OPENROUTER_GLM_FLASH_MODEL"),
}


def _unavailable_backends() -> set[str]:
    """Backends with a live credential but a lapsed entitlement.

    ``BOB_UNAVAILABLE_BACKENDS`` is a comma-separated list set by the operator
    when a subscription ends. Key-presence alone must never be reported as
    availability — a cancelled seat still has its key in the env file, and
    advertising it as available makes the catalog lie to team composition and
    to every client reading ``list_backends``.
    """
    raw = getattr(config, "BOB_UNAVAILABLE_BACKENDS", "") or ""
    if not isinstance(raw, str):
        raw = ",".join(raw)
    return {name.strip() for name in raw.split(",") if name.strip()}


@routes.get("/api/backends/catalog")
async def backends_catalog(request: web.Request) -> web.Response:
    """Every router backend with kind, availability, and caps.

    ``available`` reports WIRING (key present / binary resolves / local
    server reachable), not policy — an available backend may still be
    off-policy for a given face. Caps come from the cost/fan-out maps so
    team composition and the catalog can never drift apart.
    """
    if configured_mode():
        rows = await catalog(request.app[ROUTER_KEY])
        for row in rows:
            row["max_usd_per_worker"] = MAX_WORKER_USD_BY_BACKEND[row["backend"]]
            row["max_fanout_width"] = MAX_FANOUT_WIDTH_BY_BACKEND.get(row["backend"])
        return web.json_response(rows)
    router = request.app[ROUTER_KEY]
    try:
        local_backends = await router.discover()
    except Exception:
        logger.warning("local backend discovery failed", exc_info=True)
        local_backends = []

    # Resolved per-request so tests monkeypatching config attrs see their
    # values (module-level capture would freeze them at import).
    cli_binaries = {
        "claude_code": config.CC_CLI_PATH or "claude",
        "agy_code": config.AGY_CLI_PATH or "agy",
        "codex_code": config.CODEX_CLI_PATH or "codex",
        "kimi_cli": config.KIMI_CLI_PATH or "kimi",
        "pi_code": config.PI_CLI_PATH or "pi",
    }

    local_models = sorted(
        {m for b in local_backends for m in (b.models or [])}
    )
    unavailable = _unavailable_backends()

    result: list[dict] = []
    for name in sorted(KNOWN_BACKENDS):
        if name == "openai_codex":
            # This transport requires lane-owned ChatGPT sign-in even in
            # deployment mode. Never probe the host CLI home or infer a model.
            row = get_lane().backends.get(name)
            if row is not None:
                result.append({**row.row(), "max_usd_per_worker": MAX_WORKER_USD_BY_BACKEND[name],
                               "max_fanout_width": MAX_FANOUT_WIDTH_BY_BACKEND[name]})
            continue
        entry: dict = {
            "backend": name,
            "max_usd_per_worker": MAX_WORKER_USD_BY_BACKEND[name],
            "max_fanout_width": MAX_FANOUT_WIDTH_BY_BACKEND.get(name),
        }
        if name == "local":
            entry.update(
                kind="local",
                available=bool(local_backends),
                model=None,
                models=local_models,
            )
        elif name == "opencode_serve":
            entry.update(
                kind="cli",
                available=bool(config.opencode_instances_parsed()),
                model=None,
                models=[],
            )
        elif name in _CATALOG_CLOUD:
            key_attr, model_attr = _CATALOG_CLOUD[name]
            default_model = getattr(config, model_attr, None)
            entry.update(
                kind="cloud",
                available=bool(getattr(config, key_attr, "")),
                model=default_model,
                # Cloud backends can't be enumerated live; offer the
                # configured default so slug-staleness checks have something
                # honest to compare against.
                models=[default_model] if default_model else [],
            )
        elif name in cli_binaries:
            entry.update(
                kind="cli",
                available=bool(shutil.which(cli_binaries[name])),
                model=None,
                models=[],
            )
        else:
            # A router backend with no probe rule — fail closed and make it
            # visible instead of silently dropping it from the catalog.
            entry.update(kind="unknown", available=False, model=None, models=[])
        if name in unavailable:
            # Operator-declared lapsed entitlement overrides every probe: the
            # key/binary may still resolve, but a paid seat that ended cannot
            # serve a turn, so reporting available=true is a lie.
            entry["available"] = False
            entry["unavailable_reason"] = "entitlement_lapsed"
        result.append(entry)
    return web.json_response(result)


# ─── Memory facts: list + forget (T4) ─────────────────────────────────────────

# The L1 extractor stamps this generation_method on every auto-extracted fact
# (core/memory/extractor.py). The memory browser lists only these — not
# manually-seeded or markdown-ingested facts.
_L1_GENERATION_METHOD = "extract_facts_from_event"


def _fact_to_summary(fact) -> dict:
    """Project a Fact into the browser's row shape (text/subject/predicate out
    of body; confidence flattened to a jsonable dict)."""
    from dataclasses import asdict

    body = fact.body or {}
    return {
        "fact_id": fact.fact_id,
        "text": body.get("text"),
        "subject": body.get("subject"),
        "predicate": body.get("predicate"),
        "ts": fact.ts,
        "source_event_id": fact.source_event_id,
        "confidence": asdict(fact.confidence),
        **({"retirement": body["retirement"]} if body.get("retirement") else {}),
    }


@routes.get("/api/memory/facts")
async def list_memory_facts(request: web.Request) -> web.Response:
    """List L1 (auto-extracted) facts for the memory browser, newest-first.

    Query: ``limit`` (default 50, capped 500), ``offset`` (default 0). Returns
    ``[]`` when memory is disabled or not yet bootstrapped — never 500s.
    """
    if not config.MEMORY_ENABLED:
        return web.json_response([])
    try:
        mem = get_memory()
    except MemoryConfigError:
        return web.json_response([])

    try:
        limit = int(request.query.get("limit", "50"))
        offset = int(request.query.get("offset", "0"))
    except ValueError:
        return web.json_response(
            error_event("limit and offset must be integers", code="invalid_request"),
            status=400,
        )
    limit = max(0, min(limit, 500))
    offset = max(0, offset)

    status = request.query.get("status", "default")
    if status not in {"default", "retired"}:
        return web.json_response(error_event("status must be retired or omitted", code="invalid_request"), status=400)
    filters = ({"generation_method": "face_memory_save:v1", "rank": "deprecated"}
               if status == "retired" else {"generation_method": _L1_GENERATION_METHOD})
    facts = await mem.fact_store.query(filters)
    facts.sort(key=lambda f: f.ts or "", reverse=True)  # newest-first
    page = facts[offset : offset + limit]
    return web.json_response([_fact_to_summary(f) for f in page])


@routes.delete("/api/memory/facts/{fact_id}")
async def forget_memory_fact(request: web.Request) -> web.Response:
    """Forget a fact: remove it from BOTH the Qdrant vector store and the
    SQLite FactStore.

    Vector-first, then SQLite: if the SQLite delete fails after the vector is
    gone, the fact is simply un-retrievable (it still lists, retry works). The
    reverse order would leave a dangling vector whose fact lookup throws
    ``L1ValidationFailed`` and aborts recall (the bug this guards against —
    see also the recall fail-open in retriever.search).
    """
    fact_id = request.match_info["fact_id"]
    if not config.MEMORY_ENABLED:
        return web.json_response(
            error_event("memory is disabled", code="memory_unavailable"),
            status=503,
        )
    try:
        mem = get_memory()
    except MemoryConfigError:
        return web.json_response(
            error_event("memory not initialised", code="memory_unavailable"),
            status=503,
        )

    try:
        await mem.fact_store.get(fact_id)
    except L1ValidationFailed:
        return web.json_response(
            error_event(f"Unknown fact_id: {fact_id}", code="fact_not_found"),
            status=404,
        )

    # 1) Qdrant vector(s) — scroll by source_fact_id payload → delete points.
    await mem.indexer.drop_facts([fact_id])
    # 2) SQLite row.
    await mem.fact_store.delete(fact_id)
    return web.json_response({"status": "forgotten", "fact_id": fact_id})


# ─── Memory graph: read-only assembly for the 3D memory page (U4a) ────────────

_EMPTY_GRAPH = {"nodes": [], "edges": [], "meta": {"node_count": 0, "edge_count": 0}}


@routes.get("/api/memory/graph")
async def memory_graph(request: web.Request) -> web.Response:
    """Assemble a read-only graph of the internal memory substrate (U4a).

    Nodes = L1 facts + L0 conversation turns + any additional live Qdrant
    collections. Edges = provenance (fact → source conversation) + vector k-NN.
    Query params: ``nodes`` (node cap, default 500), ``k`` (k-NN neighbours,
    default/max 5), ``floor`` (k-NN score floor, default 0.35), ``types``
    (comma-separated node-type filter). Returns an empty graph (never 500) when
    memory is disabled or not yet bootstrapped. ZERO writes anywhere (inv. 16).
    """
    if not config.MEMORY_ENABLED:
        return web.json_response(_EMPTY_GRAPH)
    try:
        mem = get_memory()
    except MemoryConfigError:
        return web.json_response(_EMPTY_GRAPH)

    from core.memory_graph import (
        DEFAULT_KNN_SCORE_FLOOR,
        DEFAULT_NODE_CAP,
        build_graph_from_memory,
    )

    q = request.query
    try:
        node_cap = int(q["nodes"]) if "nodes" in q else DEFAULT_NODE_CAP
        knn_k = int(q["k"]) if "k" in q else 5
        floor = float(q["floor"]) if "floor" in q else DEFAULT_KNN_SCORE_FLOOR
    except ValueError:
        return web.json_response(
            error_event("nodes/k must be integers and floor a number", code="invalid_request"),
            status=400,
        )
    type_filter = (
        [t.strip() for t in q["types"].split(",") if t.strip()] if q.get("types") else None
    )

    graph = await build_graph_from_memory(
        mem,
        node_cap=node_cap,
        knn_k=knn_k,
        knn_score_floor=floor,
        type_filter=type_filter,
    )
    return web.json_response(graph)


# ─── SSE streamer (shared by /api/chat and /api/chat/approval) ────────────────

def _track_progress(operation: str, *args) -> None:
    try:
        from core.execution import live_progress
        getattr(live_progress, operation)(*args)
    except Exception:
        logger.debug("live progress %s failed; continuing", operation, exc_info=True)


async def _stream_graph_turn(
    *,
    request: web.Request,
    graph: Any,
    graph_input: Any,
    thread_id: str,
    approvals: dict,
    face_id: str,
    user_content: str,
    model_override: Optional[str],
    backend_override: Optional[str],
    emit_council_events: bool = False,
    consume_approval_id: Optional[str] = None,
) -> web.StreamResponse:
    """Run a graph turn and stream SSE events back to the client.

    ``graph_input`` is either a fresh initial AgentState (``/api/chat``)
    or a :class:`langgraph.types.Command` (``/api/chat/approval``) that
    resumes an interrupted checkpointed thread.

    ``emit_council_events`` (MS9-W1): when True (the turn opted into the live council
    theater), the U7 ``council_event`` lifecycle frames + the ``council_seat`` /
    ``council_synth`` completion frames on the custom channel are forwarded VERBATIM to
    the client. Default False ⇒ they are dropped exactly as before ⇒ byte-identical.
    """
    # recursion_limit must cover the deepest council loop (a debate of up to
    # COUNCIL_MAX_ROUNDS_CEILING rounds, grounded restarts, fan-out waves) — the
    # langgraph default of 25 would crash a long debate mid-run. See config.
    config = {"configurable": {"thread_id": thread_id},
              "recursion_limit": GRAPH_RECURSION_LIMIT}

    response = web.StreamResponse(
        status=200,
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
    await response.prepare(request)

    started = perf_counter()
    full_response: list[str] = []
    approval_emitted = False
    disconnected = False
    stream_failed = False
    from core.backends.provider_failure import reply_failure, stop_code
    from core.execution.agent_turn import changes_something
    failure = turn_id = None
    partial = changed = False
    stopped_reason = None
    step_extensions = 0
    actual_model = None
    actual_backend = backend_override
    requested_model = model_override
    model_usage = None
    # Process-local progress for handoff_status. Best effort: never fails a turn.
    progress_id = graph_input.get("conversation_id") if isinstance(graph_input, dict) else None
    if progress_id:
        _track_progress("begin", progress_id, graph_input.get("user_id"), face_id,
                        graph_input.get("request_id"))

    try:
        # stream_mode is a list → each item is a (mode, payload) tuple.
        #   "custom"  — per-token deltas emitted by execute_node's stream writer
        #   "updates" — per-node state deltas (errors, approvals, and the
        #               non-streaming fan-out/decompose assistant output)
        async for mode, chunk in graph.astream(
            graph_input, config, stream_mode=["updates", "custom"]
        ):
            if disconnected:
                break

            # ── Per-token deltas from execute_node's stream writer ───────────
            if mode == "custom":
                if progress_id:
                    _track_progress("observe", progress_id, chunk)
                if isinstance(chunk, dict) and chunk.get("type") == "token":
                    delta = chunk.get("content") or ""
                    if delta:
                        full_response.append(delta)
                        partial |= bool(delta.strip())
                        if not await _safe_write(
                            response,
                            _sse_line(
                                chunk_event(
                                    content=delta,
                                    model=chunk.get("model") or model_override,
                                    backend=chunk.get("backend") or backend_override,
                                )
                            ),
                            thread_id,
                        ):
                            disconnected = True
                # MS9-W1: additively forward the council theater frames — ONLY when the turn
                # opted in. Verbatim (the U8 client parses the flat frame by top-level type;
                # extra keys like flight_id/ts are ignored). Gated ⇒ a council turn without
                # emit_events streams exactly what it does today (byte-identical).
                elif isinstance(chunk, dict) and chunk.get("type") == "question":
                    partial = False  # the preceding segment is saved separately
                    # S2 (2026-10-27): a mid-turn question for the operator. The
                    # turn is parked in core until an answer arrives on
                    # POST /chat/questions/{id}/answer.
                    if not await _safe_write(response, _sse_line(chunk), thread_id):
                        disconnected = True
                elif isinstance(chunk, dict) and chunk.get('type') in {'model_observation', 'model_usage'}:
                    actual_backend = chunk.get('backend') or actual_backend
                    if chunk['type'] == 'model_observation':
                        actual_model = chunk.get('provider_reported_model') or actual_model
                        requested_model = chunk.get('model') or requested_model
                    elif chunk.get('available'):
                        prior = model_usage if actual_backend != 'claude_code' else None
                        model_usage = {key: (prior or {}).get(key, 0) + chunk.get(key, 0)
                                       for key in ('input_tokens', 'output_tokens', 'total_tokens')}
                        if chunk.get('model'):
                            actual_model = chunk['model']
                    if not await _safe_write(response, _sse_line(chunk), thread_id):
                        disconnected = True
                elif isinstance(chunk, dict) and chunk.get("type") in {"tool_activity", "builder_wait"}:
                    if chunk.get("type") == "tool_activity" and chunk.get("phase") == "result":
                        changed |= changes_something(chunk.get("tool"))
                    # S1 (2026-10-27): forward the tool-loop trail verbatim. Additive:
                    # clients that do not know the frame ignore it, and it carries no
                    # secrets beyond a bounded preview the operator already owns.
                    if not await _safe_write(response, _sse_line(chunk), thread_id):
                        disconnected = True
                elif isinstance(chunk, dict) and chunk.get("type") == "tool_ledger" and not chunk.get("helper"):
                    # O1b: the turn's tool ledger; the gateway stores it with the reply.
                    if isinstance(chunk.get("text"), str) and not await _safe_write(
                            response, _sse_line({"type": "tool_ledger", "text": chunk["text"]}), thread_id):
                        disconnected = True
                elif (
                    emit_council_events
                    and isinstance(chunk, dict)
                    and chunk.get("type") in _COUNCIL_SSE_FRAME_TYPES
                ):
                    if not await _safe_write(response, _sse_line(chunk), thread_id):
                        disconnected = True
                continue

            # ── Per-node state updates ───────────────────────────────────────
            if not isinstance(chunk, dict):
                continue
            for node_name, update in chunk.items():
                if not isinstance(update, dict):
                    continue
                if update.get("stopped_reason"):
                    stopped_reason = update["stopped_reason"]
                problem = update.get("failure") or {}
                code = problem.get("code") or stop_code(update.get("stopped_reason"))
                if update.get("flight_refused"):
                    code = "budget_used"
                if code or update.get("error"):
                    failure = reply_failure(code or update.get("error_type"), retry_at=problem.get("retry_at"),
                                            partial=partial, changed=changed)
                    turn_id = update.get("turn_id") or turn_id or uuid.uuid4().hex
                    stopped_reason = stopped_reason or failure["code"]
                if "step_extensions" in update:
                    step_extensions = update["step_extensions"]

                for msg in update.get("messages") or []:
                    if (
                        isinstance(msg, dict)
                        and msg.get("role") == "assistant"
                        and msg.get("content")
                    ):
                        # execute_node already streamed this text token-by-token
                        # via the "custom" channel — don't re-emit it (and don't
                        # double-count it toward the completion token total).
                        # The council nodes (synthesize / council) emit their
                        # whole-block answer the same way (message-level "custom"
                        # chunk via get_stream_writer), so suppress them here too
                        # or the answer double-emits (the 4f7d8f4 streaming-drop
                        # class, inverted). The answer still rides "messages" into
                        # checkpoint state for these nodes.
                        # Send failure copy separately. Previously streamed words stand alone.
                        if failure or node_name in ("execute", "synthesize", "council", "ground", "debate_converge"):
                            continue
                        text = msg["content"]
                        full_response.append(text)
                        partial |= bool(text.strip())
                        if not await _safe_write(
                            response,
                            _sse_line(
                                chunk_event(
                                    content=text,
                                    model=model_override,
                                    backend=backend_override,
                                )
                            ),
                            thread_id,
                        ):
                            disconnected = True
                            break

                if disconnected:
                    break

                if update.get("error"):
                    logger.warning('Chat state error conversation_id=%s turn_id=%s face=%s backend=%s node=%s error_type=%s',
                                   thread_id, turn_id, face_id, backend_override,
                                   node_name, update.get('error_type') or 'state_error')
                    if not await _safe_write(
                        response,
                        _sse_line(
                            {**error_event(
                                failure["text"],
                                code="state_error",
                            ), 'error_type': update.get('error_type') or 'state_error',
                                'turn_id': turn_id, 'failure': failure}
                        ),
                        thread_id,
                    ):
                        disconnected = True
                        break

                if update.get("approval_required") and not approval_emitted:
                    approval_id = uuid.uuid4().hex
                    approvals[approval_id] = thread_id
                    approval_emitted = True
                    # A node may supply its own action_type + details (C4
                    # cc_edit); otherwise fall back to the generic task gate.
                    action_type = update.get("approval_action_type") or "task_approval"
                    node_details = update.get("approval_details")
                    details = node_details if isinstance(node_details, dict) else {
                        "face_id": face_id,
                        "task": user_content[:200],
                        "thread_id": thread_id,
                    }
                    if not await _safe_write(
                        response,
                        _sse_line(
                            approval_request_event(
                                approval_id=approval_id,
                                action=action_type,
                                details=details,
                            )
                        ),
                        thread_id,
                    ):
                        disconnected = True
                        break
    except _DISCONNECT_ERRORS:
        logger.info(
            "client disconnected mid-stream, conversation=%s", thread_id,
        )
        disconnected = True
    except asyncio.CancelledError:
        if progress_id:
            _track_progress("end", progress_id, "stopped")
        raise
    except Exception as exc:
        stream_failed = True
        turn_id = turn_id or uuid.uuid4().hex
        safe = RuntimeError(type(exc).__name__)
        logger.exception("Chat stream failed conversation_id=%s turn_id=%s", thread_id, turn_id,
                         exc_info=(type(safe), safe, exc.__traceback__))
        failure = reply_failure('internal_error', partial=partial, changed=changed)
        try:
            await response.write(
                _sse_line(dict(error_event(failure["text"], code="stream_error"), failure=failure, turn_id=turn_id))
            )
        except ConnectionResetError:
            pass

    if progress_id:
        _track_progress("end", progress_id, "disconnected" if disconnected else "error" if stream_failed
                        else "approval_requested" if approval_emitted else stopped_reason or "complete")

    if disconnected:
        try:
            await response.write_eof()
        except _DISCONNECT_ERRORS:
            pass
        return response

    assistant_text = "".join(full_response)
    elapsed_ms = int((perf_counter() - started) * 1000)

    turn_completed = not approval_emitted and not stream_failed
    if turn_completed and consume_approval_id is not None:
        # The graph, including checkpoint writes and terminal-node work, has
        # completed.  Only now is replay forbidden.
        approvals.pop(consume_approval_id, None)

    if turn_completed:
        # Threads belong to one turn, including any approval resumes. Live
        # questions await inside astream. Never delete an interrupted thread.
        if thread_id not in approvals.values() and getattr(graph, "checkpointer", None):
            try:
                from core.execution.chat_records import POOL
                from core.execution.workflow_context import conversation_run, current
                snapshot = await graph.aget_state(config)
                state = snapshot.values
                # workflow_context is a chat tool grant, present even on
                # ordinary owner turns. Check actual workflow ownership.
                if (not snapshot.next and not snapshot.tasks and not snapshot.interrupts
                        and not state.get("approval_required") and not state.get("parked")
                        and current.get() is None
                        and not await conversation_run(POOL, state.get("user_id"), state.get("conversation_id"))):
                    await graph.checkpointer.adelete_thread(thread_id)
            except Exception:
                logger.warning("Could not release completed turn checkpoints", exc_info=True)
        try:
            if failure and not partial:
                # A legacy direct SSE client still sees the explanation exactly once.
                await response.write(_sse_line(dict(chunk_event(content=failure["text"],
                    model=model_override, backend=backend_override), failure_text=True)))
            await response.write(
                _sse_line(
                    {**message_complete_event(
                        message_id=uuid.uuid4().hex,
                        tokens_in=model_usage['input_tokens'] if model_usage else _rough_tokens(user_content),
                        tokens_out=model_usage['output_tokens'] if model_usage else _rough_tokens(assistant_text),
                        elapsed_ms=elapsed_ms,
                        model=actual_model or requested_model,
                        backend=actual_backend,
                    ), "step_extensions": step_extensions,
                    "requested_model": requested_model, "provider_reported_model": actual_model,
                    **({"model_usage": model_usage} if model_usage else {}),
                    **({"failure": failure, "turn_id": turn_id} if failure else {}),
                    **({"stopped_reason": stopped_reason} if stopped_reason else {})}
                )
            )
        except ConnectionResetError:
            pass

    try:
        await response.write_eof()
    except _DISCONNECT_ERRORS:
        pass
    return response


# ─── Scope ingress (Neck Beard P3) ────────────────────────────────────────────

def _recent_tool_ledgers(history) -> list[str]:
    """O1b: the tool ledgers the gateway stored with the last few replies (never fails the turn)."""
    try:
        from core.tools.results import recent_ledgers
        return recent_ledgers(history)
    except Exception:
        return []


def _resolve_ingress_scope(
    scope: Optional[dict], vouch: Optional[str], secret: str
) -> Optional[dict]:
    """Decide the AgentState scope for a turn from the (scope, vouch) the gateway sent.

    Core has no auth of its own, so a scope is honored ONLY when the gateway has
    attested it with a valid HMAC vouch (``permissions.verify_scope``). This is the
    self-grant guard: a direct-to-core caller (``:7825``) can put a fat ``scope`` in the
    payload but cannot forge ``scope_vouch`` without ``BOBCLAW_SECRET``, so its scope is
    stripped and every destructive sub-action falls back to human (``evaluate_action``
    with ``scope=None`` → ``"human"``).

    Semantics (kept distinct on purpose):
      * absent / ``None`` scope            → ``None`` (legacy: destructive → human).
      * valid-vouched ``{}`` empty scope   → ``{}`` (all-gate: nothing in auto_actions,
                                             destructive → gate/critic, never silent-auto).
      * valid-vouched populated scope      → the scope dict (the Gate honors it).
      * present scope, BAD/absent vouch    → ``None`` + a loud warning (strip, fail closed).
      * malformed scope (vouch can't match)→ ``None`` (verify_scope fails closed).
    """
    if scope is None:
        return None  # legacy turn — unchanged behaviour
    from core.permissions import verify_scope

    if verify_scope(scope, vouch or "", secret):
        # Audit: this turn carries a gateway-attested blast radius. INFO so an operator
        # can see which scoped agent turns ran (and confirm ingress is working live).
        logger.info(
            "scope ingress: honoring a gateway-vouched scope "
            "(auto_actions=%s may_touch=%s)",
            scope.get("auto_actions"), scope.get("may_touch"),
        )
        return scope
    # Present-but-unvouched: the self-grant attack (or a BOBCLAW_SECRET mismatch). Strip
    # to None so destructive sub-actions fail closed to human; never honor it. Loud so a
    # misconfig is visible (vs. silently degrading every agent action).
    logger.warning(
        "scope ingress: rejecting an un-vouched scope claim on /api/chat "
        "(self-grant blocked / BOBCLAW_SECRET mismatch); scope stripped, "
        "destructive actions fall back to human. vouch_present=%s secret_set=%s",
        bool(vouch), bool(secret),
    )
    return None


# ─── /api/chat — SSE streaming turn (B1b) ─────────────────────────────────────

_LIVE_CHAT = web.AppKey("live_chat_requests", dict)
_STOPPED_CHAT = web.AppKey("stopped_chat_requests", set)


@routes.post("/api/chat/stop-live")
async def stop_live_chat(request):
    from core.execution import chat_cancel
    identifier = chat_cancel.verified(request.headers.get(chat_cancel.HEADER), config.BOBCLAW_SECRET)
    if identifier is None:
        return web.Response(status=403)
    active = request.app[_LIVE_CHAT]
    task = active.get(identifier)
    if task is not None:
        if not task.done() and not task.cancelling():
            task.cancel()
        await asyncio.shield(asyncio.gather(task, return_exceptions=True))
    else:
        # The stop can arrive just before core starts reading the original POST.
        # Its random, signed identifier is specific to this relay invocation.
        stopped = request.app[_STOPPED_CHAT]
        if identifier not in stopped:
            stopped.add(identifier)
            asyncio.get_running_loop().call_later(60, stopped.discard, identifier)
    return web.Response(status=204)


@routes.post("/api/chat")
async def registered_chat(request):
    from core.execution import chat_cancel
    # The gateway can forward six million characters (up to twelve bytes
    # each in escaped JSON), plus row metadata and recent tool ledgers.
    # Only this route needs more than aiohttp's 1 MiB default.
    request = request.clone(client_max_size=96 * 1024 * 1024)
    token = request.headers.get(chat_cancel.HEADER)
    if token is None:
        return await chat(request)
    identifier = chat_cancel.verified(token, config.BOBCLAW_SECRET)
    if identifier is None:
        return web.Response(status=403)
    active = request.app[_LIVE_CHAT]
    if identifier in active or identifier in request.app[_STOPPED_CHAT]:
        return web.Response(status=409)
    task = asyncio.create_task(chat(request))
    active[identifier] = task
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if not task.done() and not task.cancelling():
            task.cancel()
        await asyncio.shield(asyncio.gather(task, return_exceptions=True))
        raise
    finally:
        active.pop(identifier, None)


async def chat(request: web.Request) -> web.StreamResponse:
    """Stream a single LangGraph turn to the client as Server-Sent Events.

    Body (JSON)::

        {
          "conversation_id": "<uuid>",
          "content":         "<user prompt>",
          "face_id":         "builder-bob",      (optional, defaults to "assistant")
          "model":           "gemma-4-27b",      (optional override)
          "backend":         "local"             (optional override)
        }

    SSE events emitted (each as ``data: <json>\\n\\n``):

    * ``chunk``             — one assistant token/delta
    * ``approval_request``  — graph paused awaiting human sign-off
    * ``message_complete``  — terminal event with token counts + elapsed_ms
    * ``error``             — something failed mid-stream
    """
    graph = request.app.get(GRAPH_KEY)
    if graph is None:
        return web.json_response(
            error_event("LangGraph is not initialised", code="graph_unavailable"),
            status=503,
        )

    faces: FaceRegistry = request.app[FACES_KEY]
    approvals: dict = request.app.setdefault(APPROVALS_KEY, {})

    # ── Parse + validate body ───────────────────────────────────────────────
    try:
        payload = await request.json()
    except (json.JSONDecodeError, ValueError):
        return web.json_response(
            error_event("Request body must be valid JSON", code="invalid_json"),
            status=400,
        )
    conversation_id = (payload.get("conversation_id") or "").strip()
    from core.execution import wake_context
    wake = wake_context.verified(payload, config.BOBCLAW_SECRET)
    from core.execution import timer_context
    timers = timer_context.verified(payload, config.BOBCLAW_SECRET)
    if payload.get("source") in ("wake", "owner_fold") and wake is None:
        return web.json_response(error_event("Invalid service turn context", code="invalid_wake_context"), status=403)
    autonomous_wake = bool(wake and wake["source"] == "wake")
    from core.channel_origin import verified
    content = payload.get('content') or ''
    origin = verified(payload,config.BOBCLAW_SECRET)
    if timers is not None:
        timers = dict(timers, may_change=bool(origin and not autonomous_wake and payload["channel_origin"]["may_change"]))
    if not origin or origin == "pc":
        content = content.strip()
    if not conversation_id or not content:
        return web.json_response(
            error_event(
                "conversation_id and content are required",
                code="invalid_request",
            ),
            status=400,
        )
    face_id = (payload.get("face_id") or "assistant").strip()
    model_override = payload.get("model")
    backend_override = payload.get("backend")
    if backend_override and model_override:
        try:
            if configured_mode():
                get_lane().require(backend_override, model_override)
            else:
                from core.model_choices import validate_pin
                rows = json.loads((await list_available_models(request)).text)
                validate_pin(rows, backend_override, model_override)
        except ValueError as exc:
            from core.backends.provider_failure import reply_failure
            failure = reply_failure(getattr(exc, 'failure_code', None) or 'model_stopped')
            return web.json_response(dict(error_event(failure['text'], code='invalid_pin'), failure=failure), status=400)
    # JOAT v0: optional per-conversation team pin (role→backend fleet). None/absent
    # ⇒ the process default (BOBCLAW_TEAM env, else per-face) — no behaviour change.
    team_pin = (payload.get("team") or None)
    # Profiles (HOW layer): optional per-conversation profile name. route_node loads
    # it; a council-shaped profile drives the council subgraph. None/absent ⇒ no change.
    profile_pin = (payload.get("profile") or None)
    locale = payload.get("locale") or "en"  # absent/"en" => no directive => byte-identical.
    history: list[dict] = payload.get("history") or []
    # Project-level instructions resolved by the gateway (LEFT JOIN conversation
    # -> project). Spliced into the system prompt by execute_node. None/absent
    # when the conversation has no project.
    project_instructions = payload.get("project_instructions") or None
    from core.channel_origin import system_instruction
    phone_instruction = system_instruction(payload, config.BOBCLAW_SECRET)
    if phone_instruction:
        project_instructions = '\n\n'.join(filter(None, [project_instructions,phone_instruction]))
    # U5 Ask-Bob helper bubble: the screen the user is viewing, forwarded by the gateway
    # ({"page", "snapshot"}). execute_node splices it as a front-adjacent system card ONLY
    # when config.PAGE_CONTEXT_ENABLED is on (flag off ⇒ prompt assembly byte-identical).
    # Kept as a dict or None; a non-dict value is ignored (defensive) so it can never
    # perturb assembly. Threaded plainly — it carries no capability, only context.
    _raw_page_context = payload.get("page_context")
    page_context = _raw_page_context if isinstance(_raw_page_context, dict) and _raw_page_context else None
    # Gateway-derived user identity (JWT subject), threaded to tool contextvars.
    user_id = payload.get("user_id")
    from core.execution.chat_records import POOL as workflow_pool
    from core.execution.workflow_context import conversation_run
    owning_run=await conversation_run(workflow_pool,user_id,conversation_id)
    if owning_run:
        return web.json_response({'error':'conversation_owned_by_run','run_id':owning_run},status=409)
    # The gateway-derived owner is available before prompt fitting/model work.
    # Import stays independent of the turn, including when its start fails.
    try:
        from core.context.backfill import ensure_started
        ensure_started(user_id)
    except Exception:
        logger.warning('Earlier conversation backfill could not start', exc_info=True)
    # Headless contract: the gateway sets this for an agent-token turn whose face was
    # explicitly chosen (and checked against the token's `faces` claim) — route_node
    # then honors the pin and skips the intent heuristic. Changes face routing only
    # (the Gate scope above is the security boundary), so it is safe to pass plainly.
    pin_authoritative = bool(payload.get("pin_authoritative"))
    # NB-W2 A2 — hierarchical-managers trigger. Like pin_authoritative this only selects
    # a TOPOLOGY (recall → manager_dispatch, the 2-level agent tree); it grants no new
    # capability and the Gate/scope below remains the security boundary, so it is safe to
    # pass plainly. A profile with `hierarchical: true` sets the same flag in route_node.
    # F8: require a real JSON `true` — `bool()` would cast the strings "false"/"0" (and any
    # truthy junk) to True. Mirrors the strict bool the profile path validates in teams.py.
    hierarchical = payload.get("hierarchical") is True
    # MS9-W1 — live council theater opt-in. The app's Council screen sets this on its start
    # turn; the gateway forwards it. route_node stamps council_spec["emit_events"] so the U7
    # tap emits council_event frames, and the SSE relay forwards the council_* frames to the
    # client. Require a real JSON `true` (mirrors `hierarchical`) so a stray truthy value can't
    # flip it. Absent/false ⇒ U7 OFF + relay drops council frames ⇒ byte-identical.
    emit_events = payload.get("emit_events") is True
    # Research orchestrator entry (MS2-R2 + hermes wiring): the EXPLICIT per-turn trigger
    # _route_after_recall reads — absent, a turn can never enter research_plan, so the whole
    # research lane (and RESEARCH_LKS_INSTANCES federated reads) stays dormant. Require a
    # real JSON `true` (mirrors `hierarchical`/`emit_events`) so a stray truthy value can't
    # reroute a chat turn into the fan-out arm. Absent/false ⇒ byte-identical.
    research_request = payload.get("research") is True
    # Neck Beard P3 — scope ingress. The gateway forwards the agent token's Gate scope
    # plus an HMAC vouch it minted with the shared BOBCLAW_SECRET. Honor the scope ONLY
    # when the vouch validates (else strip → destructive sub-actions fall back to human).
    # A direct-to-core caller cannot forge the vouch, so it cannot self-grant auto_actions.
    resolved_scope = None if autonomous_wake else _resolve_ingress_scope(
        payload.get("scope"), payload.get("scope_vouch"), config.BOBCLAW_SECRET
    )

    # ── Build initial AgentState ─────────────────────────────────────────────
    try:
        tools_allowed = faces.get_allowed_tools(face_id)
    except KeyError:
        tools_allowed = []

    initial_messages: list[dict] = []
    history_fit: dict | None = None
    cli_history = {}
    if history:
        # Fit the history to the model's real context window (not a fixed 2K tokens). The backend is
        # a hint at this point; core.context.enforce_backend_limits re-checks the backend actually called.
        from core.context import build_prior_conversation

        try:
            _preferred_backend = faces.get_face(face_id).preferred_backend
        except Exception:
            _preferred_backend = None
        prior_conversation, history_fit = build_prior_conversation(
            history,
            preferred_backend=_preferred_backend,
            cli_history=cli_history,
            backend_override=backend_override,
            conversation_id=conversation_id,
            user_id=user_id,
        )
        initial_messages.append({"role": "system", "content": prior_conversation})
        # Index the history by message id so conv_expand / conv_search / the compactor resolve it exactly.
        try:
            import asyncio as _asyncio_ctx

            from core.context.store import record_history

            await _asyncio_ctx.to_thread(record_history, conversation_id, user_id, history)
        except Exception:
            import logging as _logging_ctx

            _logging_ctx.getLogger(__name__).debug("context: history indexing failed", exc_info=True)

    if wake:
        initial_messages.append(wake_context.prompt(wake))

    initial_state = {
        "messages": initial_messages,
        "task": content,
        "conversation_id": conversation_id,
        "request_id": payload.get("request_id") if isinstance(payload.get("request_id"), str) else None,
        "stopped_reason": None,
        "failure": None,
        "step_extensions": 0,
        "step_questions_allowed": not autonomous_wake and payload.get("step_questions_allowed") is True,
        **({"turn_origin": "wake"} if autonomous_wake else {}),
        "user_id": user_id,
        "history_fit": history_fit,
        "cli_history": cli_history,
        # O1b: the tool ledgers the gateway stored with recent replies.
        "tool_ledgers": _recent_tool_ledgers(history),
        "face_id": face_id,
        "selected_face_id": face_id,
        **({"phone_chat": True} if phone_instruction else {}),
        "model_override": model_override,
        "model_effort": payload.get("effort"),
        **({"model_effort_backend": payload["effort_backend"]} if payload.get("effort_backend") else {}),
        "backend_override": backend_override,
        "team": team_pin,
        "profile_name": profile_pin,
        "locale": locale,
        "pin_authoritative": pin_authoritative,
        "agent_service_single_turn": payload.get("agent_service_single_turn") is True,
        "hierarchical": hierarchical,
        # MS2-R2: the research orchestrator's entry trigger (False/absent ⇒ arm unvisited).
        "research_request": research_request,
        # MS9-W1: threaded to route_node so a council turn stamps council_spec["emit_events"].
        "emit_events": emit_events,
        "backend": backend_override or "local",
        "tools_allowed": tools_allowed,
        "approval_required": False,
        "approval_response": None,
        "artifacts": [],
        "error": None,
        "project_instructions": project_instructions,
        # U5: the helper-bubble page snapshot (None for every non-bubble turn). Spliced by
        # execute_node only under config.PAGE_CONTEXT_ENABLED (flag off ⇒ byte-identical).
        "page_context": page_context,
        "work_context": payload.get("work_context"),
        "timer_context": timers,
        "owner_zone": payload.get("owner_zone"),
        "work_context_vouch": payload.get("work_context_vouch"),
        "workflow_context": payload.get("workflow_context"),
        "workflow_context_vouch": payload.get("workflow_context_vouch"),
        "pc_context": payload.get("pc_context"),
        "pc_context_vouch": payload.get("pc_context_vouch"),
        # P3: only set when a valid gateway-vouched scope rode in (else None ⇒ today's
        # human-gated behaviour). The Gate (execute/dispatch/worker) reads state["scope"].
        "scope": resolved_scope,
        "scope_refused": not autonomous_wake and payload.get("scope") is not None and resolved_scope is None,
    }
    thread_id = f"{conversation_id}:{uuid.uuid4().hex[:8]}"

    return await _stream_graph_turn(
        request=request,
        graph=graph,
        graph_input=initial_state,
        thread_id=thread_id,
        approvals=approvals,
        face_id=face_id,
        user_content=content,
        model_override=model_override,
        backend_override=backend_override,
        emit_council_events=emit_events,
    )


# ─── /api/chat/approval — resume interrupted graph (B1c) ──────────────────────

_VALID_DECISIONS = {"approve", "reject"}


@routes.post("/api/chat/suggest")
async def suggest_reply(request: web.Request) -> web.Response:
    from core.context.suggestion import receive
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest() from None
    status, result = await receive(body, config.BOBCLAW_SECRET)
    return web.json_response(result, status=status)


@routes.post("/api/chat/index")
async def index_stored_conversation(request: web.Request) -> web.Response:
    """Receive signed stored rows after the gateway has finished replying."""
    from core.context.ingest import receive
    try:
        body = await request.json()
    except (ValueError, TypeError):
        return web.json_response({'error': 'invalid_json'}, status=400)
    try:
        status, result = await receive(body, config.BOBCLAW_SECRET)
        return web.json_response(result, status=status)
    except Exception:
        logger.warning('Stored conversation indexing failed', exc_info=True)
        return web.json_response({'error': 'index_unavailable'}, status=503)


@routes.post("/api/chat/questions/{question_id}/answer")
async def chat_question_answer(request: web.Request) -> web.Response:
    """S2: deliver the operator's answer to a parked mid-turn question.

    Only the running turn's own question id resolves, once. An unknown or already
    answered id is a 404 — never an error the turn has to interpret.
    """
    from core.execution.chat_records import valid_answer, accept
    from core.execution.models import ExecutionError

    question_id = str(request.match_info.get("question_id") or "").strip()
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid_json"}, status=400)
    if not isinstance(body,dict):return web.json_response({'error':'invalid_json'},status=400)
    value=body.get('envelope')
    if not valid_answer(value,(body or {}).get('vouch'),config.BOBCLAW_SECRET,question_id):
        return web.json_response({'error':'invalid_question_vouch'},status=403)
    try:
        return web.json_response(await accept(value))
    except ExecutionError as exc:
        return web.json_response({'error':exc.code},status=exc.status)


@routes.post("/api/chat/approval")
async def approval(request: web.Request) -> web.StreamResponse:
    """Resume a paused LangGraph turn with the user's approval decision.

    Body (JSON)::

        {
          "approval_id": "<hex from prior approval_request event>",
          "decision":    "approve" | "reject"
        }

    On success the response is an SSE stream identical in shape to
    ``/api/chat``.  On an unknown ``approval_id`` a 404 JSON error is
    returned instead of an SSE stream; on a malformed body, a 400.
    """
    graph = request.app.get(GRAPH_KEY)
    if graph is None:
        return web.json_response(
            error_event("LangGraph is not initialised", code="graph_unavailable"),
            status=503,
        )

    approvals: dict = request.app.setdefault(APPROVALS_KEY, {})

    try:
        payload = await request.json()
    except (json.JSONDecodeError, ValueError):
        return web.json_response(
            error_event("Request body must be valid JSON", code="invalid_json"),
            status=400,
        )

    approval_id = (payload.get("approval_id") or "").strip()
    decision = (payload.get("decision") or "").strip().lower()
    # Optional human-edited diff for a cc_edit approval (C4). Threaded into
    # state so execute_node applies the edited version on approve.
    edit_content = payload.get("edit_content")

    if not approval_id or decision not in _VALID_DECISIONS:
        return web.json_response(
            error_event(
                "approval_id and decision ('approve'|'reject') are required",
                code="invalid_request",
            ),
            status=400,
        )

    # Lease the approval for this request, but do not consume it until the
    # resumed graph completes.  A checkpoint/graph/stream failure therefore
    # leaves the same id retryable instead of burning the human decision.
    thread_id = approvals.get(approval_id)
    if thread_id is None:
        return web.json_response(
            error_event(
                f"Unknown or already-consumed approval_id: {approval_id}",
                code="approval_not_found",
            ),
            status=404,
        )
    in_flight: set = request.app.setdefault(APPROVALS_IN_FLIGHT_KEY, set())
    if approval_id in in_flight:
        return web.json_response(
            error_event(
                f"Approval is already being resumed: {approval_id}",
                code="approval_in_progress",
            ),
            status=409,
        )
    in_flight.add(approval_id)

    # Resume the paused turn.  The graph is compiled with
    # interrupt_before=["approval"], so ``Command(update=...)`` writes the
    # decision into the checkpointed state AND leaves the "next=(approval,)"
    # step armed; the graph then runs approval → execute to completion.
    # ``aupdate_state`` alone would clear ``next`` and cause the stream to
    # exit immediately without producing any assistant output.
    resume_update: dict = {"approval_response": decision}
    if isinstance(edit_content, str) and edit_content.strip():
        resume_update["approval_edit_content"] = edit_content
    try:
        return await _stream_graph_turn(
            request=request,
            graph=graph,
            graph_input=Command(update=resume_update),
            thread_id=thread_id,
            approvals=approvals,
            face_id="",
            user_content="",
            model_override=None,
            backend_override=None,
            consume_approval_id=approval_id,
        )
    finally:
        # On failure the mapping was never popped, so dropping the lease re-arms
        # the same approval id for an explicit retry.
        in_flight.discard(approval_id)


# ─── App factory ──────────────────────────────────────────────────────────────

def build_app(
    *,
    faces: Optional[FaceRegistry] = None,
    router: Optional[LocalModelRouter] = None,
    graph: Any = None,
    pg_pool: Optional[asyncpg.Pool] = None,
) -> web.Application:
    """Construct the aiohttp Application with routes and typed app state.

    All dependencies are injectable so tests can supply stubs.  When
    ``faces``/``router`` are omitted, real instances are constructed.
    ``graph`` and ``pg_pool`` may be omitted here and attached by
    ``start.py``'s ``_on_startup`` (both are built asynchronously).
    """
    app = web.Application()
    app[FACES_KEY] = faces if faces is not None else get_registry()
    app[ROUTER_KEY] = router if router is not None else LocalModelRouter()
    app[APPROVALS_KEY] = {}
    app[APPROVALS_IN_FLIGHT_KEY] = set()
    app[_LIVE_CHAT] = {}
    app[_STOPPED_CHAT] = set()
    if graph is not None:
        app[GRAPH_KEY] = graph
    if pg_pool is not None:
        app[POOL_KEY] = pg_pool
    app.add_routes(routes)
    from core.execution.api import router as execution_routes
    app.add_routes(execution_routes)
    from core.tools.workflow_context import router as workflow_tool_routes
    app.add_routes(workflow_tool_routes)
    from core.inspection_api import router as inspection_routes
    app.add_routes(inspection_routes)
    from core.tools.agent_models import router as agent_model_routes
    app.add_routes(agent_model_routes)
    return app
