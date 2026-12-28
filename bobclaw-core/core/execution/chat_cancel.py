"""Authenticate cancellation of a live core request by its gateway relay."""
import hmac
from uuid import UUID

from core.permissions import compute_scope_vouch


HEADER = "X-Bob-Live-Turn"


def proof(request_id, secret):
    return str(request_id) + "." + compute_scope_vouch("bob-live-chat/v1\n" + str(request_id), secret)


def verified(header, secret):
    if not header or not secret:
        return None
    try:
        request_id = UUID(header.split(".", 1)[0])
        return request_id if hmac.compare_digest(header, proof(request_id, secret)) else None
    except (ValueError, TypeError):
        return None
