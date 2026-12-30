import asyncio
import json
import logging
from datetime import date, datetime
from decimal import Decimal
from time import perf_counter
from uuid import UUID, uuid4

import aiohttp
from aiohttp import WSMsgType, web

from app_state import POSTGRES_POOL_KEY, get_conversation_session, get_user_session
from auth import authenticate_ws, CredentialWebSocketResponse
from live_replies import following, hang_up, phone_frame
from config import config
from conversation_turns import ExistingTurn, QUEUED_MESSAGE, TURN_RUNTIME
from core import owner_clock
from core.execution.api import lane_id
from core.execution.attention import describe
from core.backends.provider_failure import reply_failure, stop_code
from core.execution.agent_turn import changes_something
from core.execution.models import ExecutionError
# core.permissions is on PYTHONPATH (the gateway runs with PYTHONPATH=bobclaw-core);
# auth_routes.py imports Scope the same way. Used to vouch the agent scope to core (P3).
from core.permissions import scope_vouch
from core.tools.pc_tools import WINDOW_FACES
from core.work.store import Work
from core.work.views import Views
from core.work.words import about_app
from redis_client import get_redis

logger = logging.getLogger(__name__)

router = web.RouteTableDef()
OWNER_SEND_TIMEOUT = 5

# MS9-W1 — the U7/U8 council theater frames. Core emits these on the chat SSE stream ONLY
# when the turn opted into emit_events (the app's Council theater start-turn); the relay
# below forwards them VERBATIM so the app's Live view renders the real seat/round stream.
# A chat turn that never opts in receives none of these ⇒ the relay is byte-identical, and
# a client that ignores unknown types is unaffected (chat-safe).
_COUNCIL_FRAME_TYPES = frozenset({"council_event", "council_seat", "council_synth"})


def _agent_scope_fields(token_claims: dict | None, secret: str) -> dict:
    """The ``scope`` + ``scope_vouch`` to forward for agent and portal tokens.

    Returns ``{}`` for a human/admin token or a token with no dict scope — so the
    upstream payload is byte-identical to before for human chats. For an agent token
    carrying a dict scope, returns ``{"scope", "scope_vouch"}`` where the vouch is an
    HMAC the gateway minted with the SHARED ``BOBCLAW_SECRET``. The scope is taken ONLY
    from the verified token claims — NEVER from the client WS frame — so a client cannot
    self-assert a wider blast radius, and core rejects any scope lacking this vouch.
    """
    claims = token_claims or {}
    if claims.get("token_type") not in {"agent", "portal", "channel"}:
        return {}
    token_scope = claims.get("scope")
    if not isinstance(token_scope, dict):
        return {}
    return {"scope": token_scope, "scope_vouch": scope_vouch(token_scope, secret)}


def _page_context_field(frame: dict | None) -> dict:
    """The additive ``page_context`` to forward to core for the U5 Ask-Bob helper bubble.

    Chat WS → core forward contract (truth table — what the gateway adds to the upstream
    ``/api/chat`` payload, and when):

    ============================  ====================================  =======================
    client ``message`` frame      condition                             forwarded to core
    ============================  ====================================  =======================
    (no ``page_context`` key)     absent                                nothing (byte-identical)
    ``page_context: null``        not a dict                            nothing (byte-identical)
    ``page_context: {}``          empty dict                            nothing (byte-identical)
    ``page_context: {"page":…}``  non-empty dict                        ``{"page_context": {…}}``
    ============================  ====================================  =======================

    So a page_context-free chat turn (every existing client + the main chat screen) forwards a
    BYTE-IDENTICAL upstream payload — the helper bubble is the only sender. Core additionally
    flag-gates the splice (``PAGE_CONTEXT_ENABLED``), so even a forwarded page_context changes
    nothing in the assembled prompt until the flag is on (U5 accept #1). The field carries only
    screen context, never capability — unlike ``scope`` it needs no vouch.
    """
    page_context = (frame or {}).get("page_context")
    if isinstance(page_context, dict) and page_context:
        return {"page_context": page_context}
    return {}


def _emit_events_field(frame: dict | None) -> dict:
    """The additive ``emit_events`` opt-in to forward to core (MS9-W1 live council theater).

    Returns ``{"emit_events": True}`` ONLY when the client ``message`` frame set
    ``emit_events`` to a real JSON ``true`` (the app's Council-theater start-turn) — else
    ``{}`` so every ordinary chat turn forwards a BYTE-IDENTICAL upstream payload. Strict
    ``is True`` (mirrors core's parse) so a truthy string can't flip it. Core then stamps
    ``council_spec["emit_events"]`` and streams the council_* frames the relay forwards.
    """
    if (frame or {}).get("emit_events") is True:
        return {"emit_events": True}
    return {}


def _research_field(frame: dict | None) -> dict:
    """The additive ``research`` opt-in to forward to core (MS2-R2 research orchestrator entry).

    Returns ``{"research": True}`` ONLY when the client ``message`` frame set ``research`` to a
    real JSON ``true`` — else ``{}`` so every ordinary chat turn forwards a BYTE-IDENTICAL
    upstream payload. Strict ``is True`` (mirrors core's parse and ``_emit_events_field``). Core
    sets ``research_request`` and the turn enters the research lane — which reads the federated
    LKS instances (e.g. hermes-corpus) when ``RESEARCH_LKS_INSTANCES`` is configured there.
    """
    if (frame or {}).get("research") is True:
        return {"research": True}
    return {}


def _is_pin_authoritative(token_claims: dict | None, face_id) -> bool:
    """Headless contract: an AGENT token's explicit face is authoritative — core then
    skips the intent heuristic (which can never select an explicitly-pinned face like
    planner-cc-edit). True only for an agent token WITH a face set; human tokens / no
    face ⇒ False (interactive heuristic unchanged). Changes face routing only — the
    Gate scope (vouched separately) is the security boundary."""
    return (token_claims or {}).get("token_type") == "agent" and bool(face_id)


def _face_denied_for_agent(token_claims: dict | None, face_id) -> bool:
    """Enforce non-empty agent face lists; human/legacy empty lists stay unrestricted."""
    # PATCH-LATER: household-trust "open" mode skips
    # the inner face gate entirely so Bob can work all its positions as it did
    # pre-family-layer. Re-enable strict after the scope-authority migration.
    if config.AGENT_INNER_GATES == "open":
        return False
    claims = token_claims or {}
    if claims.get("token_type") != "agent":
        return False
    faces = claims.get("faces")
    if faces is None:
        return False  # absent/null legacy claim
    # Match the mint endpoint's supported list-of-strings shape and size cap.
    # Invalid claims must never be interpreted as an unlimited token.
    if not isinstance(faces, list) or len(faces) > 32 or not all(isinstance(f, str) for f in faces):
        return True
    if not faces:
        return False
    return (face_id or "assistant") not in faces


def _jsonable(value):
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, UUID):
        return str(value)
    return value


async def _verify_conversation_access(pool, conversation_id: str, user_id: str) -> bool:
    """Return True if the conversation exists and belongs to user_id."""
    if pool is None:
        return True
    row = await pool.fetchrow(
        "SELECT id FROM conversations WHERE id = $1 AND user_id = $2 AND is_archived = FALSE",
        conversation_id,
        user_id,
    )
    return row is not None


async def _persist_approval(
    pool,
    *,
    approval_id_hex: str,
    conversation_id: str,
    user_id: str,
    action_type: str,
    details: dict,
) -> None:
    """Persist an approval row when core emits approval_request.

    Failure-tolerant: logs and returns on any exception so the chat
    stream is never blocked by an audit-trail write failure.
    """
    if pool is None:
        return
    try:
        approval_uuid = UUID(approval_id_hex)
    except ValueError:
        logger.warning("Skipping approval persist — bad approval_id %r", approval_id_hex)
        return
    try:
        await pool.execute(
            """
            INSERT INTO approvals (id, conversation_id, user_id, action_type, details, status)
            VALUES ($1, $2, $3, $4, $5, 'pending')
            ON CONFLICT (id) DO NOTHING
            """,
            approval_uuid,
            UUID(conversation_id) if conversation_id else None,
            user_id,
            action_type,
            json.dumps(details),
        )
    except Exception as exc:
        logger.warning("Approval persist failed for %s: %s", approval_id_hex, exc)


async def _publish_approval(user_id: str, payload: dict) -> None:
    """Publish a pub/sub message to the user's approvals channel.

    Failure-tolerant: logs and returns on any Redis exception so the
    chat stream is never blocked by a notification failure.
    """
    try:
        client = get_redis()
        await client.publish(f"bobclaw:approvals:{user_id}", json.dumps(payload))
    except Exception as exc:
        logger.warning("Redis publish to approvals:%s failed: %s", user_id, exc)


async def _save_message(pool, conversation_id: str, role: str, content: str, metadata=None):
    if pool is None:
        return None
    return await pool.fetchrow(
        """
        INSERT INTO messages (conversation_id, role, content, metadata)
        VALUES ($1, $2, $3, $4)
        RETURNING id, conversation_id, role, content, created_at, metadata
        """,
        conversation_id,
        role,
        content,
        json.dumps(metadata or {}),
    )


def owner_message(frame, caller):
    channel_kind = caller["channel_kind"] if caller.get("token_type") == "channel" else None
    content = str(frame.get("content") or "")
    request_id = frame.get("request_id")
    return content if channel_kind else content.strip(), {
        **({"request_id": request_id} if isinstance(request_id, str) and request_id else {}),
        **({"channel_origin": {"kind": channel_kind}} if channel_kind else {}),
        **({"sender_kind": "agent"} if caller.get("token_type") == "agent" else {}),
    }


def _parse_stream_event(line: str):
    line = line.strip()
    if not line:
        return None
    if line.startswith("data:"):
        line = line[5:].strip()
    try:
        parsed = json.loads(line)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        return None  # a malformed event is not assistant prose
    return None


async def _send_ws_error(ws: web.WebSocketResponse, message: str, code: str, close: bool = False,
                         *, reason: str | None = None, frame=None) -> None:
    ids = {k: frame.get(k) for k in ("conversation_id", "request_id")} if frame and following(ws) else {}
    await ws.send_json({"type": "error", "message": message, "code": code, **ids,
                        **({"reason": reason} if reason else {})})
    if close:
        await ws.close()


# Upper bound on a stored tool ledger (core's chat.history.ledger_chars default is 2,000).
TOOL_LEDGER_CHARS = 4000


async def _get_conversation_history(pool, conversation_id: str, limit: int, max_chars: int,
                                    *, exclude_id=None) -> list[dict]:
    """Return the last *limit* messages for *conversation_id*, ordered oldest-first.

    *limit* / *max_chars* are transport ceilings; core fits the result to the routed model's context
    budget. Oldest turns are dropped first once *max_chars* is exceeded, but the newest message is
    never dropped: if it alone exceeds *max_chars* it is truncated in place (it used to return [],
    silently discarding all history). Each item carries ``id`` / ``created_at`` when the row has them.
    """
    if pool is None:
        return []
    rows = await pool.fetch(
        """
        SELECT id, role, content, created_at, metadata->>'tool_ledger' AS tool_ledger,
               count(*) OVER () AS history_count,
               first_value(id) OVER (ORDER BY created_at, id) AS first_id,
               lag(id) OVER (ORDER BY created_at, id) AS previous_id
        FROM messages
        WHERE conversation_id = $1
          AND (role <> 'system' OR metadata->>'kind' IS DISTINCT FROM 'wake_note')
          AND ($3::uuid IS NULL OR id <> $3)
        ORDER BY created_at DESC, id DESC
        LIMIT $2
        """,
        conversation_id,
        limit, exclude_id,
    )
    # rows are newest-first here. Accumulate from the newest backwards so the
    # char budget drops the OLDEST turns, then restore chronological order —
    # recent context is the valuable end.
    kept_newest_first: list[dict] = []
    total_chars = 0
    for row in rows:
        content = row["content"] or ""
        item = {"role": row["role"], "content": content}
        try:
            if row["id"] is not None:
                item["id"] = str(row["id"])
        except (KeyError, IndexError):
            pass
        try:
            created_at = row["created_at"]
            if created_at is not None:
                item["created_at"] = created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at)
        except (KeyError, IndexError):
            pass
        try:
            # O1b: the reply's tool ledger (core bounds it); core sends the last few to the model.
            ledger = row["tool_ledger"]
            if row["role"] == "assistant" and isinstance(ledger, str) and ledger:
                item["tool_ledger"] = ledger[:TOOL_LEDGER_CHARS]
        except (KeyError, IndexError):
            pass
        if not kept_newest_first and len(content) > max_chars:
            head = max_chars * 2 // 5
            tail = max_chars - head
            item["content"] = (
                content[:head]
                + f"\n[... {len(content) - max_chars} characters omitted from this message to fit the history ceiling ...]\n"
                + content[len(content) - tail:]
            )
            kept_newest_first.append(item)
            total_chars = max_chars
            continue
        total_chars += len(content)
        if total_chars > max_chars:
            break
        kept_newest_first.append(item)
    if kept_newest_first:
        oldest = rows[len(kept_newest_first) - 1]
        missing = oldest.get("history_count", len(rows)) - len(kept_newest_first)
        if missing > 0:
            kept_newest_first[-1]["history_gap"] = {
                "count": missing, "first": str(oldest.get("first_id") or ""),
                "last": str(oldest.get("previous_id") or ""),
            }
    kept_newest_first.reverse()
    return kept_newest_first


_INDEX_TASKS: set[asyncio.Task] = set()


async def _index_stored_conversation(pool, conversation_id, user_id):
    """Replay only this just-used, owned conversation after the reply is sent.

    There is no reliable lane marker on legacy shared conversations. The fresh
    gateway turn establishes lane membership; it does not authorize a bulk scan.
    Keyset pages avoid the prompt history's message and character ceilings.
    """
    offset, previous_id, after_time, after_id = 0, '', None, None
    try:
        from core.context.ingest import PAGE_SIZE, INLINE_ROW_BYTES, signature
        from core.execution.api import lane_id
        import time

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            while True:
                rows = await pool.fetch('''SELECT m.id, m.role, m.content, m.created_at
                    FROM messages m JOIN conversations c ON c.id=m.conversation_id
                    WHERE c.id=$1 AND c.user_id=$2 AND c.is_archived=FALSE
                      AND (m.role <> 'system' OR m.metadata->>'kind' IS DISTINCT FROM 'wake_note')
                      AND ($3::timestamptz IS NULL OR (m.created_at,m.id)>($3,$4::uuid))
                    ORDER BY m.created_at,m.id LIMIT $5''',
                    conversation_id, user_id, after_time, after_id, PAGE_SIZE, timeout=5)
                if not rows:
                    return
                wire_rows = [_jsonable(dict(row)) for row in rows]
                for row in wire_rows:
                    if len(json.dumps(row).encode('utf-8')) > INLINE_ROW_BYTES:
                        row['content'] = None
                now = int(time.time())
                envelope = dict(lane=lane_id(), user_id=user_id, conversation_id=conversation_id,
                                rows=wire_rows, offset=offset,
                                previous_id=previous_id, iat=now, exp=now + 30)
                async with session.post(f"{config.CORE_URL.rstrip('/')}/api/chat/index",
                        json={'envelope': envelope, 'vouch': signature(envelope, config.BOBCLAW_SECRET)}) as response:
                    if response.status != 200:
                        raise RuntimeError(f'Core rejected conversation index page ({response.status})')
                offset += len(rows)
                previous_id = str(rows[-1]['id'])
                after_time, after_id = rows[-1]['created_at'], rows[-1]['id']
                if len(rows) < PAGE_SIZE:
                    return
    except Exception:
        logger.warning('Stored conversation indexing failed for %s; the next turn will replay it',
                       conversation_id, exc_info=True)


async def _stream_chat_to_client(ws, conversation_id: str, payload: dict, conv_session: dict, pool, user_id: str = "admin", history: list[dict] | None = None, token_claims: dict | None = None, vetted_face_id: str | None = None) -> None:
    try:
        await _relay_chat_to_client(ws, conversation_id, payload, conv_session, pool,
                                   user_id, history, token_claims, vetted_face_id)
    finally:
        # Independent of the socket/producer lifetime, and never awaited on the
        # owner's reply path. This also runs after upstream/preflight failures.
        index_after_turn(pool, conversation_id, user_id)


def index_after_turn(pool, conversation_id, user_id):
    if pool is not None:
        task = asyncio.create_task(_index_stored_conversation(pool, conversation_id, user_id))
        _INDEX_TASKS.add(task)
        task.add_done_callback(_INDEX_TASKS.discard)


async def _app_context(pool, conversation_id, owner, claims, face):
    """What Bob knows about the app this chat is about. An outside agent may not read the Library."""
    if pool is None or claims.get("token_type") == "agent":
        return None
    from channel_auth import is_app
    try:
        if found := await Views(Work(pool, lane_id(), owner)).chat_app(conversation_id):
            app, named = found
            return about_app(app, phone=is_app(claims), window=(face or "assistant") in WINDOW_FACES, named=named)
    except Exception as exc:  # The reply matters more than this note.
        logger.warning("The app of a chat could not be read (%s)", type(exc).__name__)


async def _relay_chat_to_client(ws, conversation_id: str, payload: dict, conv_session: dict, pool, user_id: str = "admin", history: list[dict] | None = None, token_claims: dict | None = None, vetted_face_id: str | None = None) -> None:
    await run_conversation_turn(ws.send_json, conversation_id, payload, conv_session, pool,
                                user_id, history, token_claims, vetted_face_id)


async def fail_reply(emit, conversation_id, pool, admission, metadata, failure, *, code, partial=""):
    """End a failed reply without dispatching or retrying it."""
    if admission and admission.budget:
        admission.budget.timer.cancel()
    if failure["code"] == "internal_error":
        tid = metadata.setdefault("turn_id", uuid4().hex)
        logger.warning("Reply failed conversation_id=%s turn_id=%s", conversation_id, tid)
    metadata = dict(metadata, failure=failure, stopped_reason=failure["code"],
                    error=failure["code"], error_type=failure["code"])
    text = partial if failure["partial"] else failure["text"]
    if admission:
        saved = await admission.save_reply(text, metadata)
    else:
        saved = await _save_message(pool, conversation_id, "assistant", text, metadata)
    await emit(dict(type="error", code=code, message=failure["text"], failure=failure,
                    message_id=str((saved or {}).get("id") or ""), stopped_reason=failure["code"],
                    **{k: metadata[k] for k in ("request_id", "turn_origin") if k in metadata}))


async def run_conversation_turn(emit, conversation_id, payload, conv_session, pool,
                                user_id, history=None, token_claims=None, vetted_face_id=None, *, admission=None):
    """Resolve and relay one turn, delivering frames via the caller's event subscriber."""
    started = perf_counter()
    assistant_parts: list[str] = []
    pre_question_saved = None
    pre_question_message_ids: list[str] = []
    request_id = payload.get("request_id")
    turn_metadata = {"request_id": request_id} if isinstance(request_id, str) and request_id else {}
    wake = admission is not None and admission.autonomous
    if admission is not None:
        if history is None:
            history = await _get_conversation_history(
                pool, conversation_id, config.HISTORY_MESSAGE_COUNT, config.HISTORY_MAX_CHARS)
        turn_metadata.update(admission.metadata)
    completion = None
    failure = None
    changed = False
    interrupted = waiting = False
    notice = None
    superseded = False
    tool_ledger = None

    # Pull the conversation's stored pins + its project's instructions so server
    # state is authoritative (default-face/backend inheritance and project
    # context survive even when the client sends nothing). Fail-open if no pool.
    conv_row = None
    if pool is not None:
        conv_row = await pool.fetchrow(
            "SELECT c.face_id, c.model_preference, c.backend_preference, c.profile, c.locale, "
            "to_jsonb(c)->>'effort_preference' AS effort_preference, "
            "to_jsonb(c)->>'effort_backend' AS effort_backend, "
            "p.name AS project_name, p.description AS project_description, "
            "p.instructions AS project_instructions "
            "FROM conversations c LEFT JOIN projects p ON c.project_id = p.id "
            "WHERE c.id = $1",
            conversation_id,
        )

    # Compose the project context conveyed to the model. Lead with the project
    # IDENTITY (name) so the assistant knows which chat workspace it's in —
    # explicitly distinct from any code repo it may be running in (claude_code
    # auto-loads the repo's CLAUDE.md, which otherwise dominates "what project
    # are we in?"). Goal/instructions follow.
    project_context = None
    if conv_row and conv_row["project_name"]:
        parts = [
            f'This conversation belongs to the user\'s BoBClaw chat workspace '
            f'(a "project") named "{conv_row["project_name"]}". This is the user\'s '
            f'organizational project for the conversation — NOT the code repository '
            f'you may be running in. If the user asks which project this chat is in, '
            f'the answer is "{conv_row["project_name"]}".'
        ]
        if conv_row["project_description"]:
            parts.append(f'Project goal: {conv_row["project_description"]}')
        if conv_row["project_instructions"]:
            parts.append(f'Project instructions:\n{conv_row["project_instructions"]}')
        project_context = "\n\n".join(parts)

    upstream_payload = {
        "conversation_id": conversation_id,
        "content": payload["content"],
        "face_id": vetted_face_id or payload.get("face_id") or conv_session.get("face_id") or (conv_row["face_id"] if conv_row else None) or ("assistant" if wake else None),
        "model": payload.get("model") or conv_session.get("model") or (conv_row["model_preference"] if conv_row else None),
        "backend": payload.get("backend") or conv_session.get("backend") or (conv_row["backend_preference"] if conv_row else None),
        "profile": payload.get("profile") or conv_session.get("profile") or (conv_row["profile"] if conv_row else None),
        "locale": payload.get("locale") or conv_session.get("locale") or (conv_row["locale"] if conv_row else None) or "en",  # absent => "en"
        "project_instructions": project_context,
        "history": history or [],
        "user_id": user_id,
        **turn_metadata,
    }

    claims = token_claims or {}
    if about := await _app_context(pool, conversation_id, user_id, claims, upstream_payload["face_id"]):
        upstream_payload["project_instructions"] = "\n\n".join(filter(None, (project_context, about)))
    if claims.get('token_type') == 'channel' and conv_row:
        # Phone preferences are durable and shared with the portal. A
        # socket-local model from a different surface cannot shadow them.
        upstream_payload['backend'] = conv_row['backend_preference']
        upstream_payload['model'] = conv_row['model_preference']

    if zone := await owner_clock.known(pool, lane_id(), user_id, token_claims):
        upstream_payload["owner_zone"] = zone

    # Revalidate stored pins too: the offered list may have changed since selection.
    if upstream_payload.get('backend') and upstream_payload.get('model'):
        from .models import validate_chat_pin
        try:
            await validate_chat_pin(upstream_payload['backend'], upstream_payload['model'])
        except ValueError as exc:
            problem = reply_failure(getattr(exc, "failure_code", None) or "model_stopped")
            return await fail_reply(emit, conversation_id, pool, admission, turn_metadata, problem, code="invalid_pin")

    # Scoped Auto uses core's existing default, never the first allowed face.
    # Vouch that concrete choice so core cannot heuristic-swap it outside the list.
    # Only interactive owner chat can offer more steps. Never copy this from a
    # client frame; outside-agent/MCP turns retain their existing round stop.
    from channel_auth import work_enabled
    from core.channel_origin import turn_fields
    from channel_auth import is_app
    from .look import is_look_owner
    may_change = False
    if not wake:
        if is_app(claims):
            from .phones import device_role
            may_change = await device_role(pool, user_id, claims.get("channel_account_stated")) == "approve"
        elif claims.get("token_type") == "channel":
            may_change = claims.get("channel_kind") in ("telegram","discord") and work_enabled(claims)
        else:
            may_change = bool(is_look_owner(claims)) and payload.get("shared_room") is not True
    upstream_payload.update(turn_fields(claims, conversation_id, payload['content'], config.BOBCLAW_SECRET,
                                       may_change=may_change))
    upstream_payload['step_questions_allowed'] = not wake and (claims.get('token_type', 'human') in {'human', 'portal'}
        or (claims.get('token_type') == 'channel' and work_enabled(claims)))
    if not upstream_payload["face_id"] and claims.get("token_type") == "agent" and claims.get("faces"):
        upstream_payload["face_id"] = "assistant"

    # Recheck the actual upstream face after the DB await. Scoped socket turns
    # use the preflight snapshot, not mutable pins reread after side effects.
    if _face_denied_for_agent(token_claims, upstream_payload["face_id"]):
        await emit({"type": "error", "message": "Face is not in this token's allow-list", "code": "face_forbidden"})
        return

    # Headless contract: an AGENT token's face is an explicit, already-vetted choice
    # (the gateway checked it against the token's `faces` claim) — tell core to honor
    # the pin and SKIP the intent heuristic, which can never select an explicitly-pinned
    # face like planner-cc-edit. Only when a face is actually set; human turns keep the
    # interactive heuristic (byte-identical). Pin only changes face routing, not the
    # Gate scope (still vouched below), so it grants no new capability.
    if wake or _is_pin_authoritative(token_claims, upstream_payload["face_id"]) or (
            claims.get('token_type') == 'channel' and upstream_payload['face_id']):
        upstream_payload["pin_authoritative"] = True

    # Neck Beard P3 — forward the AGENT TOKEN's vouched Gate scope so core can light up
    # the Gate for destructive sub-actions (no-op for human tokens — byte-identical).
    upstream_payload.update(_agent_scope_fields(token_claims, config.BOBCLAW_SECRET))
    # Work authority is derived only from this socket's authenticated caller.
    # Client frames cannot supply it, and owner-session rights never enter chat.
    from routers.execution import chat_work_fields
    from routers.execution import chat_pc_fields
    if wake:
        claims, authority = admission.wake_authority()
        upstream_payload.update(await chat_work_fields(
            claims, conversation_id, upstream_payload['face_id'], verified_owner=authority))
        # Towards the PC a wake is no more than whoever set the timer or asked the question.
        authority, began = await admission.wake_pc_authority(authority)
        upstream_payload.update(await chat_pc_fields(
            claims, conversation_id, upstream_payload['face_id'], verified_owner=authority, began=began))
    else:
        upstream_payload.update(await chat_work_fields(token_claims,conversation_id,upstream_payload['face_id']))
        upstream_payload.update(await chat_pc_fields(token_claims,conversation_id,upstream_payload['face_id']))
    # Set only by the internal Agent Services handler; never forwarded from WS frames.
    if conv_session.get("agent_service_single_turn") is True:
        upstream_payload["agent_service_single_turn"] = True
    # Internal seat effort remains independent of the conversation preference.
    # Neither value is accepted from a WebSocket message frame.
    if conv_session.get("effort"):
        upstream_payload["effort"] = conv_session["effort"]
    elif conv_row and conv_row.get('effort_preference'):
        upstream_payload['effort'] = conv_row['effort_preference']
        upstream_payload['effort_backend'] = conv_row.get('effort_backend')

    # U5 Ask-Bob helper bubble — forward the additive page_context snapshot when the bubble
    # sent one (no key added for an ordinary page_context-free turn ⇒ byte-identical upstream).
    upstream_payload.update(_page_context_field(payload))

    # MS9-W1 — forward the additive council-theater opt-in (no key added for an ordinary chat
    # turn ⇒ byte-identical upstream). Only the Council screen's start-turn sets it.
    upstream_payload.update(_emit_events_field(payload))

    # MS2-R2 — forward the additive research opt-in (no key added for an ordinary chat
    # turn ⇒ byte-identical upstream). The turn enters core's research orchestrator.
    upstream_payload.update(_research_field(payload))

    upstream_started = False
    try:
        # A CoCouncil restart turn (two claude_code grounding spawns + an extra
        # panel round) runs well past aiohttp's default 300s total timeout, and a
        # SINGLE grounding/planner spawn is silent on the SSE stream for up to
        # core CC_TIMEOUT_SECONDS (300s). So: no overall cap (total=None) and a
        # per-read cap (sock_read) comfortably larger than the longest silent
        # spawn — that still kills a genuinely-stuck core, but never a slow turn.
        # Detached owner replies have a server-side active clock that also
        # covers silence and pauses for bounded operator waits.
        _stream_timeout = aiohttp.ClientTimeout(total=None, sock_read=None if admission and admission.budget else 600)
        async with aiohttp.ClientSession(timeout=_stream_timeout) as session:
            if admission is not None:
                upstream_payload.update(await admission.before_dispatch(upstream_payload))
            upstream_started = True
            async with session.post(
                f"{config.CORE_URL.rstrip('/')}" + "/api/chat",
                json=upstream_payload,
                **({"headers": admission.relay_headers} if admission is not None else {}),
            ) as response:
                if response.status >= 400:
                    body = await response.text()
                    try:
                        error = json.loads(body)
                    except (ValueError, TypeError):
                        error = {}
                    if not isinstance(error, dict):
                        error = {}
                    if isinstance(error.get('error'), dict):
                        error = error['error']
                    code = error.get("code") or "upstream_error"
                    if response.status >= 500 or code == "invalid_pin" or error.get("failure"):
                        problem = error.get("failure")
                        failure = reply_failure(problem.get("code") if isinstance(problem, dict) else None)
                        return await fail_reply(emit, conversation_id, pool, admission, turn_metadata, failure, code=code)
                    # Permission and scope refusals are not provider failures.
                    await emit({"type": "error", "message": "Bob could not start this reply.", "code": code})
                    return

                async for raw_chunk in response.content:
                    decoded = raw_chunk.decode(errors="ignore")
                    for line in decoded.splitlines():
                        event = _parse_stream_event(line)
                        if not event:
                            continue
                        event_type = event.get("type")
                        if wake and event_type in {"approval_request", "question", "builder_wait"}:
                            logger.warning("Dropped unexpected %s from an autonomous wake turn", event_type)
                            continue
                        if event_type == "chunk":
                            if event.get("failure_text"):
                                continue  # emitted once below, from the canonical table
                            chunk = event.get("content", "")
                            if not isinstance(chunk, str):
                                continue
                            if chunk.strip():
                                notice = None  # an untyped warning followed by output was not terminal
                            assistant_parts.append(chunk)
                            await emit(
                                {
                                    "type": "chunk",
                                    "content": chunk,
                                    "model": event.get("model") or upstream_payload.get("model"),
                                    "backend": event.get("backend") or upstream_payload.get("backend"),
                                }
                            )
                        elif event_type == "approval_request":
                            waiting = True
                            approval_id_hex = event.get("approval_id") or ""
                            action = event.get("action") or "task_approval"
                            details = event.get("details") or {}
                            # Persist for the dashboard tile + audit trail.
                            await _persist_approval(
                                pool,
                                approval_id_hex=approval_id_hex,
                                conversation_id=conversation_id,
                                user_id=user_id,
                                action_type=action,
                                details=details,
                            )
                            # Live notify the user's dashboard subscribers.
                            await _publish_approval(user_id, {
                                "type": "new_approval",
                                "approval_id": approval_id_hex,
                                "conversation_id": conversation_id,
                                "action_type": action,
                                "details": details,
                            })
                            await emit({
                                "type": "approval_request",
                                "approval_id": approval_id_hex,
                                "action": action,
                                "details": details,
                                "about": describe("approval", {"action_type": action, "details": details}),
                            })
                        elif event_type == "error":
                            # Keep the diagnostic id, never relay raw error prose.
                            if isinstance(event.get("failure"), dict):
                                failure = event["failure"]
                            else:
                                notice = reply_failure(event.get("error_type") or event.get("code"))
                            if event.get("turn_id"):
                                turn_metadata["turn_id"] = event["turn_id"]
                        elif event_type == "question":
                            # S2 (2026-10-27): the turn is parked in core until the
                            # operator answers. Forward the question verbatim; the
                            # answer comes back on POST /chat/questions/{id}/answer.
                            # Save preceding prose before the question is exposed:
                            # its answer is saved by core while this turn is parked.
                            if not turn_metadata and isinstance(event.get('request_id'), str) and event['request_id']:
                                turn_metadata['request_id'] = event['request_id']
                            preface = "".join(assistant_parts)
                            if preface.strip():
                                metadata = {"kind": "pre_question", "question_id": event.get("question_id"),
                                            **({"origin": event["origin"]} if event.get("origin") else {}), **turn_metadata}
                                if admission is not None and admission.live and admission.live.steps:
                                    metadata["steps"] = [s for s in admission.live.steps[-40:] if s["ms"] is not None]
                                save = asyncio.create_task(
                                    admission.save_segment(preface, metadata, event.get("question_id")) if wake
                                    else _save_message(pool, conversation_id, "assistant", preface, metadata)
                                )
                                try:
                                    await asyncio.shield(save)
                                finally:
                                    pre_question_saved = await save
                                    if pre_question_saved:
                                        pre_question_message_ids.append(str(pre_question_saved["id"]))
                                    assistant_parts.clear()
                                if admission is not None:
                                    await emit({"type": "segment_saved"})
                            await emit(event)
                        elif event_type in {'model_observation', 'model_usage'}:
                            if event_type == 'model_observation':
                                turn_metadata.update(backend=event.get('backend'),
                                    requested_model=event.get('model'),
                                    provider_reported_model=event.get('provider_reported_model'),
                                    model=event.get('provider_reported_model') or event.get('model'))
                            else:
                                turn_metadata['model_usage'] = event
                            await emit(event)
                        elif event_type == "tool_ledger":
                            # O1b: kept with the reply (metadata only, never shown or relayed).
                            if isinstance(event.get("text"), str) and event["text"].strip():
                                tool_ledger = event["text"][:TOOL_LEDGER_CHARS]
                        elif event_type in {"tool_activity", "builder_wait"}:
                            if event_type == "tool_activity" and event.get("phase") == "result":
                                changed |= changes_something(event.get("tool"))
                            # S1 (2026-10-27): the tool-loop trail, forwarded verbatim.
                            # Additive by construction: the frame only appears on turns
                            # that used a tool, and a client that ignores unknown types
                            # sees exactly what it saw before.
                            await emit(event)
                        elif event_type in _COUNCIL_FRAME_TYPES and not wake:
                            # MS9-W1: relay the U7/U8 council theater frames VERBATIM. Core
                            # only emits them when the turn opted into emit_events, so an
                            # ordinary chat turn never reaches this branch (byte-identical).
                            # Additive: the chunk/approval/error/message_complete paths above
                            # are untouched, and a client ignoring unknown types is unaffected.
                            await emit(event)
                        elif event_type == "message_complete":
                            completion = event
                            if isinstance(event.get("failure"), dict):
                                failure = event["failure"]
                            if event.get("turn_id"):
                                turn_metadata["turn_id"] = event["turn_id"]
                            turn_metadata.update({key: event[key] for key in (
                                'model', 'backend', 'requested_model', 'provider_reported_model', 'model_usage')
                                if key in event})
    except aiohttp.ClientConnectorError as exc:
        if isinstance(exc.os_error, ConnectionRefusedError) and not wake:
            # No upstream turn started. Reusing this request id must still resume the unanswered question.
            await emit({"type": "error", "message": "Bob is restarting. Please try again.", "code": "core_restarting"})
            return
        failure = reply_failure("model_unreachable")
    except asyncio.CancelledError:
        interrupted = True
        if admission is not None and upstream_started:
            await admission.stop_live_relay()
        if wake:
            raise
        if getattr(asyncio.current_task(), "_superseded", False):
            superseded = True
            await emit({"type": "generation_stopped", "code": "superseded"})
        pass
    except (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, TimeoutError) as exc:
        if not upstream_started:
            raise
        failure = reply_failure("model_timeout" if isinstance(exc, TimeoutError) else "model_unreachable")
    except Exception:
        if admission is not None and upstream_started:
            await admission.stop_live_relay()
        raise
    finally:
        # The deadline must never interrupt persistence of the final text.
        if admission and admission.budget:
            admission.budget.timer.cancel()

    assistant_message = "".join(assistant_parts)
    saved = pre_question_saved
    expired = admission.budget.expired if admission and admission.budget else None
    stopped_reason = expired or (completion or {}).get("stopped_reason") or getattr(asyncio.current_task(), "_stopped_reason", None)
    if stop_code(stopped_reason) and not failure:
        failure = reply_failure(stopped_reason)
    failure = failure or notice
    if not (failure or interrupted or waiting or stopped_reason):
        if completion is None:
            failure = reply_failure("internal_error")
        elif not assistant_message.strip() and not pre_question_saved:
            failure = reply_failure("model_stopped")
    if failure and not superseded:
        failure = reply_failure(failure.get("code"), retry_at=failure.get("retry_at"),
                                partial=bool(assistant_message.strip()),
                                changed=changed or failure.get("action") == "continue")
        stopped_reason = stopped_reason or failure["code"]
        turn_metadata.update(failure=failure, stopped_reason=stopped_reason)
        if failure["code"] == "internal_error":
            tid = turn_metadata.setdefault("turn_id", uuid4().hex)
            logger.warning("Reply failed conversation_id=%s turn_id=%s", conversation_id, tid)
        if not failure["partial"]:
            assistant_message = failure["text"]
    if superseded and assistant_message.strip() and admission is not None:
        await admission.save_reply(assistant_message, {**turn_metadata, "stopped_reason": "superseded"})
    if not superseded:
        # An unanswered question has no operator_answer row. Keep it on the
        # stopped assistant reply, including readable text for older clients.
        question = admission.live.question if stopped_reason == "user" and admission and admission.live else None
        if question and question.get("question"):
            choices = question.get("choices") or []
            asked = question["question"]
            if choices:
                asked += "\n\n" + "\n".join("- " + choice for choice in choices)
            assistant_message = "\n\n".join(filter(None, (assistant_message, asked)))
        # Pre-question prose is already durable, ahead of any operator answer.
        # Save only the remaining tail; a stop at the question needs no empty row.
        if wake or assistant_message.strip() or pre_question_saved is None:
            metadata = {
                    "tokens_in": (completion or {}).get("tokens_in", 0),
                    "tokens_out": (completion or {}).get("tokens_out", 0),
                    "step_extensions": (completion or {}).get("step_extensions", 0),
                    **turn_metadata,
                    **(question or {}),
                    **({"stopped_reason": stopped_reason} if stopped_reason else {}),
                    **({"tool_ledger": tool_ledger} if tool_ledger else {}),
                    **({"error": failure["code"], "error_type": failure["code"]} if failure else {}),
            }
            if admission is not None:
                saved = await admission.save_reply(assistant_message, metadata)
            else:
                saved = await _save_message(pool, conversation_id, "assistant", assistant_message, metadata)
        elif stopped_reason:
            # Stopped at the question: its row is the last one of this reply and says so.
            await pool.execute("UPDATE messages SET metadata=metadata || $3::jsonb WHERE id=$1 AND conversation_id=$2",
                               pre_question_saved["id"], conversation_id, json.dumps({"stopped_reason": stopped_reason}))
        if failure and not failure["partial"] and not expired:
            await emit({"type": "chunk", "content": assistant_message})
        elapsed_ms = int((perf_counter() - started) * 1000)
        await emit(
            {
                "type": "message_complete",
                "step_extensions": (completion or {}).get("step_extensions", 0),
                "message_id": str((saved or {}).get("id") or (completion or {}).get("message_id") or ""),
                **turn_metadata,
                **({"pre_question_message_ids": pre_question_message_ids} if pre_question_message_ids else {}),
                **({"stopped_reason": completion["stopped_reason"]}
                   if (completion or {}).get("stopped_reason") else {}),
                "tokens_in": int((completion or {}).get("tokens_in", 0)),
                "tokens_out": int((completion or {}).get("tokens_out", 0)),
                "elapsed_ms": int((completion or {}).get("elapsed_ms", elapsed_ms)),
            }
        )


@router.post("/chat/questions/{question_id}/answer")
async def chat_question_answer(request: web.Request) -> web.Response:
    """S2: carry the operator's answer to the parked mid-turn question in core.

    The question id only exists for the turn that asked it; core answers 404 once
    it is resolved or gone, and this proxy passes that status through unchanged.
    """
    from channel_auth import check
    denied = check(request, write=True)
    if denied is not None:
        return denied
    question_id = str(request.match_info.get("question_id") or "").strip()
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid_json"}, status=400)
    answer = str((body or {}).get("answer") or "")
    if request.get("user",{}).get("token_type") != "channel":
        answer = answer.strip()
    if not question_id or not answer.strip():
        return web.json_response({"error": "question_id and answer are required"}, status=400)

    url = f"{config.CORE_URL.rstrip('/')}/api/chat/questions/{question_id}/answer"
    import time
    from core.execution.chat_records import answer_signature
    now=int(time.time())
    if not request.get('user',{}).get('sub') or len(answer)>12000:
        return web.json_response({'error':'invalid_answer'},status=400)
    envelope={'question_id':question_id,'user_id':str(request['user']['sub']),
              'answer':answer,'iat':now,'exp':now+30}
    from channel_auth import audit, origin, account
    if request['user'].get('token_type') == 'channel':
        envelope['channel_origin'] = origin(request['user'],account(request))
    await audit(request,'questions.answer',{'question_id':question_id,'answer':answer})
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url, json={'envelope':envelope,'vouch':answer_signature(envelope,config.BOBCLAW_SECRET)}, timeout=aiohttp.ClientTimeout(total=15)
            ) as response:
                raw = await response.text()
                status = response.status
    except Exception:
        return web.json_response({"error": "core_unreachable"}, status=502)
    try:
        payload = json.loads(raw) if raw else {}
    except ValueError:
        return web.json_response({"error": "core_invalid_response"}, status=502)
    return web.json_response(payload, status=status)


@router.get("/ws/chat")
async def chat_socket(request: web.Request) -> web.StreamResponse:
    phone_link = hasattr(request, "get") and request.get("user", {}).get("channel_kind") == "app"
    ws = CredentialWebSocketResponse(heartbeat=30, **({"max_msg_size": 8 * 1024 * 1024} if phone_link else {}))
    await ws.prepare(request)

    payload, initial_message = await authenticate_ws(request, ws, allow_agent=True)
    if payload is None:
        return ws

    if payload.get('token_type')=='channel':
        from channel_auth import account
        payload={**payload,'channel_account_stated':account(request) or ''}
    from channel_auth import is_app
    phone = is_app(payload)
    user_id = payload.get("sub", "admin")
    session_state = get_user_session(request.app, user_id)
    pool = request.app[POSTGRES_POOL_KEY]
    turn_runtime = request.app.get(TURN_RUNTIME)
    socket_streams = set()
    queued_observers = set()
    gone = False

    async def owner_event(event):
        nonlocal gone
        if gone or ws.closed:
            return
        try:
            await asyncio.wait_for(ws.send_json(phone_frame(event) if phone else event), timeout=OWNER_SEND_TIMEOUT)
        except (TimeoutError, OSError, RuntimeError, aiohttp.ClientConnectionError):
            # A stalled observer costs one timeout, not one per chunk.
            gone = True
            hang_up(ws)

    def _make_cleanup_stream_task(conv_session: dict, conversation_id: str):
        """Build a done-callback bound to one conversation's stream state."""

        def _cleanup_stream_task(task: asyncio.Task) -> None:
            """Called when a stream task finishes (naturally or by cancellation)."""
            socket_streams.discard(task)
            # Identity check: only the conversation's CURRENT active stream may
            # clear the state — a superseded task's late callback must not erase
            # its replacement (nor release the user's concurrency slot).
            if conv_session.get("active_stream") is task:
                conv_session.pop("active_stream", None)
                active_streams = session_state.get("active_streams")
                if active_streams is not None:
                    active_streams.discard(conversation_id)
            # task.exception() raises CancelledError on a cancelled task.
            if not task.cancelled():
                exc = task.exception()
                if exc is not None and not isinstance(exc, asyncio.CancelledError):
                    logger.exception("Stream task failed unexpectedly")

        return _cleanup_stream_task

    async def _handle_message(data: dict) -> bool:
        message_type = data.get("type")
        if payload.get('token_type') == 'channel':
            from core.channel_state import channel_current
            if not channel_current(payload):
                await ws.close(code=4401, message=b'channel_revoked')
                return False
            from channel_auth import FRAMES
            fields = {'type', 'conversation_id', 'content', 'face_id'}
            if phone:
                from routers.phones import authenticate_device
                if not await authenticate_device(request, payload):
                    await ws.close(code=4401)
                    return False
                fields.update({'request_id', 'when_busy'})
            if message_type not in FRAMES or (message_type == 'message' and set(data) - fields):
                await _send_ws_error(ws, 'This action is not available from this channel.', 'channel_not_allowed')
                return True
        if message_type == "follow":
            from .look import is_look_owner
            chats = data.get("chats")
            if not app_socket or not is_look_owner(payload):
                await _send_ws_error(ws, "Following replies is unavailable here.", "channel_not_allowed")
            elif not isinstance(chats, list) or len(chats) > 10 or not all(isinstance(c, str) for c in chats):
                await _send_ws_error(ws, "Choose up to ten chats.", "invalid_args")
            else:
                if not following(ws):
                    # Reconnecting apps read their own snapshots. Only send changes
                    # committed after this subscription began.
                    ws._work_revision = await pool.fetchval(
                        "SELECT revision FROM work_revisions WHERE lane=$1 AND owner=$2",
                        turn_runtime.lane, user_id) or 0
                await turn_runtime.live.follow(user_id, ws, chats)
            return True
        if message_type in {'message','switch_face','switch_profile','switch_locale','switch_model','stop_generation'}:
            from .conversations import workflow_owner
            run=await workflow_owner(pool,user_id,str(data.get('conversation_id') or ''))
            if run:
                ids = {k: data.get(k) for k in ("conversation_id","request_id")} if following(ws) else {}
                await ws.send_json({'type':'error','code':'conversation_owned_by_run','run_id':run, **ids,
                    'message':'This conversation belongs to a workflow. Send steering or stop the run from its run view.'})
                return True

        if message_type == "switch_face":
            face_id = str(data.get("face_id") or "").strip()
            conversation_id = str(data.get("conversation_id") or "").strip()
            if not conversation_id:
                await _send_ws_error(ws, "conversation_id is required", "invalid_conversation")
                return True
            if not await _verify_conversation_access(pool, conversation_id, user_id):
                await _send_ws_error(ws, "Conversation not found or access denied", "not_found")
                return True
            if _face_denied_for_agent(payload, face_id):
                await _send_ws_error(ws, "Face is not in this token's allow-list", "face_forbidden")
                return True
            conv_session = get_conversation_session(request.app, user_id, conversation_id)
            if not face_id:
                # Empty face_id clears the pin → back to "Auto" (unpinned face
                # routing). The UI sends this when the user re-selects Auto.
                conv_session["face_id"] = None
                conv_session["face_name"] = None
                # Persist so the unpin survives a restart AND overrides any face
                # inherited from the conversation's project default.
                if pool is not None:
                    await pool.execute(
                        "UPDATE conversations SET face_id = NULL, updated_at = NOW() WHERE id = $1 AND user_id = $2",
                        conversation_id, user_id,
                    )
                if turn_runtime:
                    await turn_runtime.work_changed(user_id, "chat", conversation_id, "Chat settings changed")
                await ws.send_json(
                    {"type": "face_switched", "face_id": None, "face_name": None}
                )
                return True
            conv_session["face_id"] = face_id
            conv_session["face_name"] = data.get("face_name") or face_id
            if pool is not None:
                await pool.execute(
                    "UPDATE conversations SET face_id = $2, updated_at = NOW() WHERE id = $1 AND user_id = $3",
                    conversation_id, face_id, user_id,
                )
            if turn_runtime:
                await turn_runtime.work_changed(user_id, "chat", conversation_id, "Chat settings changed")
            await ws.send_json(
                {
                    "type": "face_switched",
                    "face_id": face_id,
                    "face_name": conv_session["face_name"],
                }
            )
            return True

        if message_type == "switch_profile":
            # Pin a saved profile (HOW layer) to this conversation — empty
            # clears it. The next turn's upstream payload reads
            # conv_session["profile"], so a council-shaped profile runs.
            profile = str(data.get("profile") or "").strip()
            conversation_id = str(data.get("conversation_id") or "").strip()
            if not conversation_id:
                await _send_ws_error(ws, "conversation_id is required", "invalid_conversation")
                return True
            if not await _verify_conversation_access(pool, conversation_id, user_id):
                await _send_ws_error(ws, "Conversation not found or access denied", "not_found")
                return True
            conv_session = get_conversation_session(request.app, user_id, conversation_id)
            conv_session["profile"] = profile or None
            if pool is not None:
                await pool.execute(
                    "UPDATE conversations SET profile = $2, updated_at = NOW() WHERE id = $1 AND user_id = $3",
                    conversation_id, profile or None, user_id,
                )
            await ws.send_json({"type": "profile_switched", "profile": profile or None})
            return True

        if message_type == "switch_locale":
            # Pin a locale to this conversation — empty clears it (defaults to
            # "en" upstream). The next turn's upstream payload reads
            # conv_session["locale"].
            locale = str(data.get("locale") or "").strip()
            conversation_id = str(data.get("conversation_id") or "").strip()
            if not conversation_id:
                await _send_ws_error(ws, "conversation_id is required", "invalid_conversation")
                return True
            if not await _verify_conversation_access(pool, conversation_id, user_id):
                await _send_ws_error(ws, "Conversation not found or access denied", "not_found")
                return True
            conv_session = get_conversation_session(request.app, user_id, conversation_id)
            conv_session["locale"] = locale or None
            if pool is not None:
                await pool.execute(
                    "UPDATE conversations SET locale = $2, updated_at = NOW() WHERE id = $1 AND user_id = $3",
                    conversation_id, locale or None, user_id,
                )
            await ws.send_json({"type": "locale_switched", "locale": locale or None})
            return True

        if message_type == "switch_model":
            model = str(data.get("model") or "").strip()
            backend = str(data.get("backend") or "").strip()
            conversation_id = str(data.get("conversation_id") or "").strip()
            if not conversation_id:
                await _send_ws_error(ws, "conversation_id is required", "invalid_conversation")
                return True
            if not await _verify_conversation_access(pool, conversation_id, user_id):
                await _send_ws_error(ws, "Conversation not found or access denied", "not_found")
                return True
            conv_session = get_conversation_session(request.app, user_id, conversation_id)
            if not backend:
                # Empty backend clears the pin → back to "Auto" (unpinned
                # backend routing). The UI sends this when re-selecting Auto.
                conv_session["model"] = None
                conv_session["backend"] = None
                # Persist the unpin so it survives a restart AND overrides a
                # backend inherited from the conversation's project default
                # (otherwise the server-side fallback re-applies the stored pin).
                if pool is not None:
                    await pool.execute(
                        "UPDATE conversations SET backend_preference = NULL, model_preference = NULL, updated_at = NOW() WHERE id = $1 AND user_id = $2",
                        conversation_id, user_id,
                    )
                if turn_runtime:
                    await turn_runtime.work_changed(user_id, "chat", conversation_id, "Chat settings changed")
                await ws.send_json(
                    {"type": "model_switched", "model": None, "backend": None}
                )
                return True
            from .models import validate_chat_pin
            try:
                await validate_chat_pin(backend, model)
            except ValueError as exc:
                await _send_ws_error(ws, str(exc), 'invalid_pin')
                return True
            conv_session["model"] = model or None
            conv_session["backend"] = backend
            if pool is not None:
                await pool.execute(
                    "UPDATE conversations SET backend_preference = $2, model_preference = $3, updated_at = NOW() WHERE id = $1 AND user_id = $4",
                    conversation_id, backend, (model or None), user_id,
                )
            if turn_runtime:
                await turn_runtime.work_changed(user_id, "chat", conversation_id, "Chat settings changed")
            await ws.send_json({"type": "model_switched", "model": model or None, "backend": backend})
            return True

        if message_type == "message":
            if data.get("request_id") is not None and not isinstance(data["request_id"], str):
                await _send_ws_error(ws, "Choose a message ID.", "invalid_args", frame=data)
                return True
            if "when_busy" in data and (data["when_busy"] not in ("queue", "replace") or not app_socket):
                await _send_ws_error(ws, "Choose whether to wait or send now.", "invalid_args", frame=data)
                return True
            conversation_id = str(data.get("conversation_id") or "").strip()
            content, message_metadata = owner_message(data, payload)
            if following(ws) and (not conversation_id or not content.strip()):
                await owner_event(dict(type="error", code="invalid_message", message="Choose a chat and write a message.",
                                       conversation_id=conversation_id, request_id=data.get("request_id")))
                return True
            if not conversation_id or not content.strip():
                await _send_ws_error(ws, "conversation_id and content are required", "invalid_message")
                return True
            if not await _verify_conversation_access(pool, conversation_id, user_id):
                await _send_ws_error(ws, "Conversation not found or access denied", "not_found", frame=data)
                return True
            conv_session = get_conversation_session(request.app, user_id, conversation_id)
            effective_face = data.get("face_id") or conv_session.get("face_id")
            if payload.get("token_type") == "agent" and not data.get("face_id") and pool is not None:
                row = await pool.fetchrow(
                    "SELECT face_id FROM conversations WHERE id = $1 AND user_id = $2 AND is_archived = FALSE",
                    conversation_id, user_id,
                )
                effective_face = (row["face_id"] if row else None) or effective_face
            # Check before reserving a slot, saving the turn, or changing pins.
            if _face_denied_for_agent(payload, effective_face):
                await _send_ws_error(ws, "Face is not in this token's allow-list", "face_forbidden", frame=data)
                return True
            active_streams = session_state.setdefault("active_streams", set())
            uses_turn_runtime = turn_runtime is not None and payload.get("token_type", "human") in {"human", "portal", "channel"}
            at_capacity = (
                conversation_id not in active_streams
                and len(active_streams) >= config.MAX_CONCURRENT_STREAMS_PER_USER
            )
            if at_capacity and not uses_turn_runtime:
                await _send_ws_error(ws, "Too many concurrent conversations", "concurrency_limit",
                                     reason="too_many_active_conversations")
                return True
            # Reserve the slot IMMEDIATELY (idempotent add): the history fetch and
            # message save below await, and a second connection passing the same
            # check before our add() would exceed the cap (audit 1A finding).
            reserved = conversation_id not in active_streams
            active_streams.add(conversation_id)
            if uses_turn_runtime:
                queue_id = uuid4()
                queued_notice_sent = asyncio.Event()

                async def queued_event(event):
                    await queued_notice_sent.wait()
                    await owner_event(event)

                turn_runtime.observers[queue_id] = queued_event, ws
                try:
                    async with conv_session.setdefault("owner_admission_lock", asyncio.Lock()):
                        turn, history = await turn_runtime.admit_owner(
                            conversation_id, data, conv_session, payload, queue_id, at_capacity=at_capacity,
                        )
                        if turn is not None and not isinstance(turn, ExistingTurn):
                            turn_runtime.observers.pop(queue_id, None)
                            if data.get("face_id"):
                                conv_session["face_id"] = data["face_id"]
                            if data.get("model"):
                                conv_session["model"] = data["model"]
                            active_streams.add(conversation_id)
                            task = turn_runtime.start_task(
                                turn_runtime.relay(turn, data, conv_session, payload, history,
                                                   owner_event if app_socket else ws.send_json, origin_socket=ws),
                            )
                            task.add_done_callback(_make_cleanup_stream_task(conv_session, conversation_id))
                            if not app_socket:
                                socket_streams.add(task)
                            conv_session["active_stream"] = task
                            # Let the producer install its lease cleanup before this
                            # socket can receive Stop or see the peer disconnect.
                            await asyncio.sleep(0)
                            return True
                except (ExecutionError, TimeoutError) as exc:
                    turn_runtime.observers.pop(queue_id, None)
                    if reserved:
                        active_streams.discard(conversation_id)
                    if following(ws):
                        code = getattr(exc, "code", "turn_storage_unavailable")
                        await owner_event(dict(type="error", code=code, conversation_id=conversation_id,
                                               request_id=data.get("request_id"),
                                               message="There are already 20 waiting messages." if code == "queue_full"
                                               else "Bob cannot start this reply right now."))
                    elif getattr(exc, "code", "") == "concurrency_limit":
                        await _send_ws_error(ws, "Too many concurrent conversations", "concurrency_limit",
                                             reason="too_many_active_conversations")
                    else:
                        await _send_ws_error(ws, "Conversation admission is unavailable.",
                                             getattr(exc, "code", "turn_storage_unavailable"))
                    return True
                except BaseException:
                    turn_runtime.observers.pop(queue_id, None)
                    if reserved:
                        active_streams.discard(conversation_id)
                    raise
                if reserved:
                    active_streams.discard(conversation_id)
                if isinstance(turn, ExistingTurn):
                    turn_runtime.observers.pop(queue_id, None)
                    if following(ws):
                        await turn_runtime.live.replay(user_id, ws, turn.event)
                    else:
                        await owner_event(turn.event)
                    return True
                queued_observers.add(queue_id)
                try:
                    await owner_event({
                        "type": "queued", "code": "turn_queued", "message": QUEUED_MESSAGE,
                        "conversation_id": conversation_id, "request_id": message_metadata.get("request_id", str(queue_id)),
                        "position": data["_position"],
                    })
                finally:
                    queued_notice_sent.set()
                await turn_runtime.work_changed(user_id, "queue", conversation_id, "A waiting message changed")
                return True
            vetted_face_id = None
            try:
                history = await _get_conversation_history(
                    pool, conversation_id,
                    limit=config.HISTORY_MESSAGE_COUNT,
                    max_chars=config.HISTORY_MAX_CHARS,
                )
                if payload.get("token_type") == "agent" and payload.get("faces"):
                    # Resolve again after history's await, BEFORE saving, mutating
                    # pins, or cancelling a prior stream. Freeze the vetted face:
                    # later DB awaits must not substitute a different routing choice.
                    row = await pool.fetchrow(
                        "SELECT face_id FROM conversations WHERE id = $1 AND user_id = $2 AND is_archived = FALSE",
                        conversation_id, user_id,
                    ) if pool is not None else None
                    vetted_face_id = (data.get("face_id") or (row["face_id"] if row else None)
                                      or conv_session.get("face_id") or "assistant")
                    if _face_denied_for_agent(payload, vetted_face_id):
                        if reserved:
                            active_streams.discard(conversation_id)
                        await _send_ws_error(ws, "Face is not in this token's allow-list", "face_forbidden", frame=data)
                        return True
                await _save_message(pool, conversation_id, "user", content, message_metadata)
            except Exception:
                if reserved:
                    active_streams.discard(conversation_id)
                raise
            if data.get("face_id"):
                conv_session["face_id"] = data["face_id"]
            if data.get("model"):
                conv_session["model"] = data["model"]
            # Cancel any existing stream in this conversation before starting a new one
            existing = conv_session.get("active_stream")
            if existing is not None and not existing.done():
                setattr(existing, "_superseded", True)
                existing.cancel()
            # Launch streaming as a background task so stop_generation can cancel it
            task = asyncio.create_task(
                _stream_chat_to_client(ws, conversation_id, data, conv_session, pool, user_id, history, payload, vetted_face_id)
            )
            task.add_done_callback(_make_cleanup_stream_task(conv_session, conversation_id))
            socket_streams.add(task)
            conv_session["active_stream"] = task
            return True

        if message_type == "approval_response":
            # Neck Beard P3 — an agent token must NOT self-approve its own parked
            # destructive action (that would defeat the always-human gate). Only a
            # human/admin token may resume an approval; an agent's destructive actions
            # surface to the human /approvals queue, resolved out-of-band. (This closes
            # the deferred P1/P2 finding: an agent on /ws/chat could otherwise forward
            # an approval_response straight to core /api/chat/approval.)
            if payload.get("token_type") == "agent":
                await _send_ws_error(ws, "Agent tokens cannot submit approvals", "forbidden")
                return True
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.post(
                        f"{config.CORE_URL.rstrip('/')}" + "/api/chat/approval",
                        json={
                            "approval_id": data.get("approval_id"),
                            "decision": data.get("decision"),
                            "edit_content": data.get("edit_content"),
                        },
                    ) as response:
                        if response.status >= 400:
                            body = await response.text()
                            await _send_ws_error(ws, body or "Approval forwarding failed", "approval_error")
            except ConnectionResetError:
                raise  # socket notice failed; the outer receive loop ends quietly
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                # Core unreachable / timeout: surface an error frame instead of
                # letting the exception bubble out of _handle_message and silently
                # kill the WebSocket (the message path guards this; this one didn't).
                logger.warning("approval forwarding to core failed: %s", exc)
                await _send_ws_error(ws, "Approval service unavailable", "approval_error")
            return True

        if message_type == "stop_generation":
            conversation_id = str(data.get("conversation_id") or "").strip()
            if not conversation_id:
                await _send_ws_error(ws, "conversation_id is required", "invalid_conversation", frame=data)
                return True
            if not await _verify_conversation_access(pool, conversation_id, user_id):
                await _send_ws_error(ws, "Conversation not found or access denied", "not_found", frame=data)
                return True
            from core.builder.lifecycle import end_sessions
            from core.execution.api import lane_id
            conv_session = get_conversation_session(request.app, user_id, conversation_id)
            active = conv_session.get("active_stream")
            if turn_runtime is not None and payload.get("token_type", "human") in {"human", "portal", "channel"}:
                active = turn_runtime.conversation_stream(user_id, conversation_id) or active
            rid = data.get("request_id")
            ids = dict(conversation_id=conversation_id, request_id=rid or getattr(active, "_wire_id", None)) if following(ws) else {}
            if active is not None and not active.done() and (rid is None or getattr(active, "_wire_id", None) == rid):
                if not active.cancelling():
                    active._stopped_reason = "user"
                    active.cancel()
                await ws.send_json({"type": "generation_stopped", "code": "stopped", **ids})
                await end_sessions(pool,lane_id(),user_id,[conversation_id])
            else:
                if rid is None:
                    await end_sessions(pool,lane_id(),user_id,[conversation_id])
                await ws.send_json({"type": "error", "message": "No active generation to stop", "code": "no_active_generation", **ids})
            return True

        await _send_ws_error(ws, "Unsupported message type", "unsupported_message")
        return True

    app_socket = turn_runtime is not None and (phone or payload.get("token_type", "human") in {"human", "portal"})
    if app_socket:
        turn_runtime.app_sockets.setdefault(user_id, set()).add(ws)
    try:
        if initial_message is not None:
            await _handle_message(initial_message)
        async for incoming in ws:
            if incoming.type == WSMsgType.TEXT:
                try:
                    data = json.loads(incoming.data)
                except json.JSONDecodeError:
                    await _send_ws_error(ws, "Invalid JSON", "invalid_json")
                    continue
                await _handle_message(data)
            elif incoming.type == WSMsgType.ERROR:
                logger.debug("WebSocket closed with exception: %s", ws.exception())
                break
            elif incoming.type in {WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED}:
                break
    except (ConnectionResetError, aiohttp.ClientConnectionError):
        # A notice racing the peer's disconnect is the end of this socket.
        pass
    finally:
        if app_socket:
            sockets = turn_runtime.app_sockets[user_id]
            sockets.discard(ws)
            if not sockets:
                turn_runtime.app_sockets.pop(user_id)
        # Only socket-bound producers are registered here. The runtime owns
        # signed-in app replies through completion, Stop or sign-out.
        # Keep task identities: an older socket must not cancel a replacement
        # producer started by another socket in the same conversation.
        for active in tuple(socket_streams):
            if not active.done() and not active.cancelling():
                active.cancel()
        if turn_runtime is not None:
            for queue_id in queued_observers:
                turn_runtime.observers.pop(queue_id, None)

    return ws


_PIPE_NONCES_KEY = web.AppKey("pipe_nonces", dict)


@router.post("/chat/pipes")
async def pipes(request):
    """Internal core hop: the envelope itself authenticates this request."""
    import hashlib
    import time
    from core.permissions import (canonical_pipe_json, pipe_claims_valid,
                                  compute_pipe_vouch, verify_pipe_vouch)
    from routers import agent_services as svc

    try:
        try:
            body = await request.json()
        except (ValueError, TypeError):
            raise svc.ServiceError("bad_envelope", 401)
        if not isinstance(body, dict) or set(body) != {"claims", "vouch", "args"}:
            raise svc.ServiceError("bad_envelope", 401)
        claims, vouch, args = body["claims"], body["vouch"], body["args"]
        if not pipe_claims_valid(claims, check_time=False):
            raise svc.ServiceError("bad_envelope", 401)
        # Authenticate before disclosing expiry; never record unauthenticated nonces.
        import hmac
        expected = compute_pipe_vouch(claims, config.BOBCLAW_SECRET)
        if (not expected or not isinstance(vouch, str) or not vouch.isascii()
                or not hmac.compare_digest(expected, vouch)):
            raise svc.ServiceError("bad_envelope", 401)
        if claims["exp"] <= time.time():
            raise svc.ServiceError("envelope_expired", 401)
        if not verify_pipe_vouch(claims, vouch, config.BOBCLAW_SECRET):
            raise svc.ServiceError("bad_envelope", 401)
        if claims["op"] != "runs.get":
            raise svc.ServiceError("unknown_operation", 422)
        if not isinstance(args, dict) or set(args) != {"run_id"} or not isinstance(args["run_id"], str):
            raise svc.ServiceError("args_mismatch", 422)
        if hashlib.sha256(canonical_pipe_json(args).encode()).hexdigest() != claims["args_sha256"]:
            raise svc.ServiceError("args_mismatch", 422)
        # Slice 1B: in-memory, process-local TTL set; restart loses replay history.
        # No await between checking and consuming: concurrent requests cannot reuse it.
        nonces = request.app[_PIPE_NONCES_KEY]
        now = time.time()
        for nonce, expiry in list(nonces.items()):
            if expiry <= now:
                del nonces[nonce]
        if claims["nonce"] in nonces:
            raise svc.ServiceError("envelope_replayed", 409)
        nonces[claims["nonce"]] = claims["exp"]

        # Ownership for this hop is (same subject) AND (the same conversation that
        # dispatched the run). The agent-boundary owner string cannot be rebuilt
        # from an envelope, so it is not used here; a run started outside a
        # conversation is not readable from a conversation.
        row = svc._read_row(request.app, args["run_id"])
        if (str(row.get("owner", "")).split(":", 1)[0] != claims["sub"]
                or not row.get("conversation_id")
                or row.get("conversation_id") != claims["conversation_id"]):
            raise svc.ServiceError("run_foreign", 404)
        return web.json_response(dict(
            ok=True, operation_id=claims["nonce"], status=row["status"],
            receipt=dict(kind="run", id=row["id"], independently_verified=False),
            warnings=[]))
    except svc.ServiceError as exc:
        return svc.error(exc)
