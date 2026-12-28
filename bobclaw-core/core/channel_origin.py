"""Gateway-attested turn presentation; never inferred from client text."""
import hashlib
import hmac
import time
from core.permissions import compute_scope_vouch
from core.execution.models import canonical


def signature(value, secret):
    return compute_scope_vouch('bob-channel-origin/v1\n' + canonical(value), secret)


def turn_fields(claims, conversation_id, content, secret, *, may_change=False):
    if not claims.get("sub") or claims.get("token_type","human") not in ("channel","human","portal"):
        return {}
    value = {'kind':claims.get('channel_kind','pc'), 'may_change':may_change, 'owner':claims['sub'],
        'conversation_id':conversation_id, 'content_sha256':hashlib.sha256(content.encode()).hexdigest(),
        'exp':int(time.time())+600}
    return {'channel_origin':value, 'channel_origin_vouch':signature(value,secret)}


def verified(payload, secret):
    value = payload.get('channel_origin')
    if (not isinstance(value,dict) or set(value) != {'kind','owner','conversation_id','content_sha256','exp','may_change'}
            or type(value['may_change']) is not bool
            or not isinstance(value.get('kind'),str) or not value['kind']
            or value['owner'] != payload.get('user_id')
            or value['conversation_id'] != payload.get('conversation_id')
            or type(value['exp']) is not int or not time.time() < value['exp'] <= time.time()+600
            or value['content_sha256'] != hashlib.sha256(payload.get('content','').encode()).hexdigest()):
        return None
    proof = payload.get('channel_origin_vouch')
    return value['kind'] if isinstance(proof,str) and hmac.compare_digest(signature(value,secret),proof) else None


def system_instruction(payload, secret):
    kind = verified(payload,secret)
    return ('This turn arrived through a phone channel ('+kind+'). Answer for a small phone screen; '
            'use short paragraphs and put the result first.') if kind and kind != 'pc' else None
