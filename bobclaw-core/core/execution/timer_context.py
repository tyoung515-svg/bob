"""Request-bound owner authority for native chat timer tools."""
from contextvars import ContextVar
import hashlib
import hmac
import time
from uuid import UUID

from core.permissions import compute_scope_vouch

from .api import lane_id
from .models import canonical
from .wake_store import WakeScope

current = ContextVar("wake_timer_context", default=None)
call_id = ContextVar("wake_timer_call_id", default=None)


def _signature(envelope, secret):
    return compute_scope_vouch("bob-wake-timer/v1\n" + canonical(envelope), secret)


def fields(scope, admission_id, payload, secret):
    envelope = {
        "lane": scope.lane, "owner": scope.owner, "conversation_id": str(scope.conversation_id),
        "credential_epoch": scope.credential_epoch, "admission_id": str(admission_id),
        "request_id": payload.get("request_id"), "exp": int(time.time()) + 600,
        "content_sha256": hashlib.sha256(payload["content"].encode()).hexdigest(),
    }
    return {"timer_context": envelope, "timer_context_vouch": _signature(envelope, secret)}


def verified(payload, secret):
    envelope, proof = payload.get("timer_context"), payload.get("timer_context_vouch")
    if not secret or not isinstance(envelope, dict) or not isinstance(proof, str):
        return None
    try:
        if (set(envelope) != {"lane", "owner", "conversation_id", "credential_epoch", "admission_id",
                             "request_id", "exp", "content_sha256"}
                or envelope["lane"] != lane_id()
                or not isinstance(envelope["owner"], str) or envelope["owner"] != payload.get("user_id")
                or envelope["conversation_id"] != payload.get("conversation_id")
                or envelope["request_id"] != payload.get("request_id")
                or type(envelope["credential_epoch"]) is not int
                or type(envelope["exp"]) is not int or not time.time() < envelope["exp"] <= time.time() + 600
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
