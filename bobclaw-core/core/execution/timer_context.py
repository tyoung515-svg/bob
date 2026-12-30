"""Request-bound owner authority for native chat timer tools."""
from contextvars import ContextVar
import hashlib
import hmac
import json
import time
from uuid import UUID

from core.permissions import compute_scope_vouch

from .api import lane_id
from .models import canonical
from .pc_context import TURN_SECONDS
from .wake_store import WakeScope

current = ContextVar("wake_timer_context", default=None)
call_id = ContextVar("wake_timer_call_id", default=None)


def _signature(envelope, secret):
    return compute_scope_vouch("bob-wake-timer/v1\n" + canonical(envelope), secret)


OWNER = "owner_chat"
_PHONE = ("channel_principal", "channel_kind", "channel_generation", "channel_account_stated",
          "channel_approvals", "pc_pairing_generation")


def caller(context):
    """Who a turn acts for on the owner's PC, short enough to keep with what the turn leaves behind.

    The owner's own turns are "owner_chat". A phone keeps its pairing, which is looked at again when
    the wake runs. Everybody else, and a turn without a known caller, is named and gets no right.
    """
    authority = (context or {}).get("authority") or {}
    if authority.get("pc_pairing_generation"):
        return canonical({key: authority[key] for key in _PHONE if authority.get(key)})
    if authority.get("actor") and authority["actor"] == authority.get("owner"):
        return OWNER
    return canonical({"actor": str(authority.get("actor") or "unknown")[:200]})


async def wake_origins(conn, scope, events):
    """The callers behind the events of a wake, each once. What is not known is named so."""
    found = set()
    for event in events:
        kind, source = event["source_kind"], event["source_id"]
        if kind == "timer" and event["timer_id"] is not None:
            found.add(await conn.fetchval(
                """SELECT creator_ref FROM conversation_wake_timers
                   WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND id=$4""", *scope.key, event["timer_id"]))
        elif kind in ("approval", "question", "pc_request"):
            from .parking import TABLES
            found.add(await conn.fetchval(f"SELECT resume_context->>'caller' FROM {TABLES[kind]} WHERE id=$1", source))
        elif kind == "workflow":
            run = await conn.fetchrow("""SELECT actor,run_authority->>'channel_principal' AS channel FROM agent_runs
                WHERE lane=$1 AND owner=$2 AND id=$3""", scope.lane, scope.owner, source)
            who = run and (run["channel"] or run["actor"])
            found.add(OWNER if who == scope.owner else canonical({"actor": who or "unknown"}))
        else:
            found.add(None)
    return found


async def may_decide(pool, owner, claims):
    """A phone link that may answer for the owner on the PC, not one that may only chat or be told things."""
    from core.channel_state import pc_pairing
    from .pc_modes import device_may_decide
    account = claims.get("channel_account_stated") or ""
    return bool(claims.get("approvals") == "decide" and pc_pairing(claims, account) and await device_may_decide(
        pool, owner, {"channel": claims.get("channel_kind"), "account_id_stated": account}))


async def wake_rights(pool, auth, origins):
    """The authority of a woken turn towards the PC: that of the caller with the fewest rights."""
    from dataclasses import replace
    from .pc_modes import device_may_decide, live_origin
    phone = None
    for origin in origins or {None}:
        if origin == OWNER:
            continue
        try:
            who = json.loads(origin or "{}")
            who = who if isinstance(who, dict) else {}
        except ValueError:
            who = {}
        kept = {"channel": who.get("channel_kind"), "link_generation": who.get("channel_generation"),
                "account_id_stated": who.get("channel_account_stated"),
                "pairing_generation": who.get("pc_pairing_generation"), "principal": who.get("channel_principal")}
        if not (all(kept.values()) and live_origin(auth.owner, kept) and await device_may_decide(pool, auth.owner, kept)):
            return replace(auth, actor=str(who.get("channel_principal") or who.get("actor") or "unknown"), token_type="agent")
        phone = {key: who[key] for key in _PHONE if who.get(key)}
    return replace(auth, token_type="agent", actor=phone["channel_principal"], **phone) if phone else auth


def fields(scope, admission_id, payload, secret):
    pc = payload.get("pc_context")
    envelope = {
        "caller": caller(pc),
        "lane": scope.lane, "owner": scope.owner, "conversation_id": str(scope.conversation_id),
        "credential_epoch": scope.credential_epoch, "admission_id": str(admission_id),
        "request_id": payload.get("request_id"),
        "exp": pc["exp"] if pc else int(time.time()) + 600,  # As long as this turn may use the PC.
        "content_sha256": hashlib.sha256(payload["content"].encode()).hexdigest(),
    }
    return {"timer_context": envelope, "timer_context_vouch": _signature(envelope, secret)}


def verified(payload, secret):
    envelope, proof = payload.get("timer_context"), payload.get("timer_context_vouch")
    if not secret or not isinstance(envelope, dict) or not isinstance(proof, str):
        return None
    try:
        if (set(envelope) != {"lane", "owner", "conversation_id", "credential_epoch", "admission_id",
                             "request_id", "exp", "content_sha256", "caller"}
                or not isinstance(envelope["caller"], str)
                or envelope["lane"] != lane_id()
                or not isinstance(envelope["owner"], str) or envelope["owner"] != payload.get("user_id")
                or envelope["conversation_id"] != payload.get("conversation_id")
                or envelope["request_id"] != payload.get("request_id")
                or type(envelope["credential_epoch"]) is not int
                or type(envelope["exp"]) is not int or not time.time() < envelope["exp"] <= time.time() + TURN_SECONDS
                or envelope["content_sha256"] != hashlib.sha256(payload["content"].encode()).hexdigest()
                or not hmac.compare_digest(proof, _signature(envelope, secret))):
            return None
        UUID(envelope["conversation_id"])
        UUID(envelope["admission_id"])
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return envelope


def scope_from_context(envelope):
    return WakeScope(envelope["lane"], envelope["owner"], UUID(envelope["conversation_id"]),
                     envelope["credential_epoch"])
