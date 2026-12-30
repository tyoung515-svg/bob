"""Content-free provider failure vocabulary shared by chat and workflow stages.

Code mappings: OpenAI Codex codex-api/src/sse/responses_error.rs and error.rs;
incomplete reasons: OpenAI Responses streaming reference. Unknown codes stay unknown.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import logging
import math
import re
import time

logger = logging.getLogger(__name__)
# Public copy and default actions. Never interpolate a transport diagnostic.
REPLIES = {
    'model_rate_limited': ('The model is busy. Try again in a little while.', 'later'),
    'model_usage_limit': ('You’ve reached the usage limit for this model. Choose another model or wait for the limit to reset.', 'model'),
    'agent_instructions_limit': ('The agent’s instructions are too long. Shorten them in the agent settings.', 'settings'),
    'model_context_limit': ('This chat is too long for the model. Start a new chat.', 'new_chat'),
    'model_output_limit': ('The reply reached its length limit. Ask Bob to continue.', 'continue'),
    'model_provider_error': ('The model service had a problem. Please try again.', 'retry'),
    'model_content_rules': ('The model’s content rules stopped this reply.', 'none'),
    'model_auth_rejected': ('The model service refused access. Check your sign-in in Settings.', 'settings'),
    'model_stopped': ('The model stopped before finishing. Please try again.', 'retry'),
    'model_unreachable': ('Bob lost contact with the model. Please try again.', 'retry'),
    'model_timeout': ('The model took too long to answer. Please try again.', 'retry'),
    'model_offline': ('The model isn’t running on the PC. Start it or choose another model.', 'model'),
    'model_missing': ('That model is no longer available. Choose another model.', 'model'),
    'model_not_set_up': (
        'Bob needs a model before he can answer. On the PC open Settings, Models and connect one, for example with your '
        'ChatGPT or Claude sign-in. Then send your message again.', 'settings'),
    'steps_limit': ('I reached the limit of steps for one reply before finishing. Reply "continue" to carry on.', 'continue'),
    'time_limit': ('I ran out of time for one reply before finishing. Reply "continue" to carry on.', 'continue'),
    'budget_used': ('This reply used up its budget.', 'none'),
    'internal_error': ('Something went wrong inside Bob.', 'retry'),
}
SENTENCES = {code: row[0] for code, row in REPLIES.items()}
STOP_CODES = {
    'tool_round_limit': 'steps_limit', 'step_limit': 'steps_limit', 'tool_step_limit': 'steps_limit',
    'tool_refusal_limit': 'steps_limit', 'budget_exhausted': 'budget_used',
    'call_budget_exhausted': 'budget_used', 'active_time_budget_exhausted': 'budget_used',
    'stage_time_budget_exhausted': 'budget_used', 'stream_deadline': 'time_limit',
    'provider_timeout': 'model_timeout', 'provider_error': 'model_provider_error',
    'invalid_provider_response': 'model_stopped',
}


def stop_code(reason):
    if isinstance(reason, str):
        return reason if reason in REPLIES else STOP_CODES.get(reason)


def usable_limited_reply(problem, text):
    """Buffered callers can still use real output cut only by a length or step limit."""
    return bool(problem.get('partial') and problem.get('code') in {'model_output_limit', 'steps_limit'}
                and text.strip())


def reply_failure(code, *, retry_at=None, partial=False, changed=False):
    code = stop_code(code) or 'internal_error'
    sentence, action = REPLIES[code]
    if changed and action in {'retry', 'later'}:
        action = 'continue'
    return dict(code=code, text=sentence, action=action, retry_at=reset_time(retry_at),
                partial=bool(partial))


CODE_CATEGORIES = {
    'model_not_found': 'model_missing', 'unknown_model': 'model_missing',
    'invalid_model': 'model_missing', 'model_removed': 'model_missing',
    'model_deprecated': 'model_missing', 'model_not_loaded': 'model_offline',
    'model_does_not_exist': 'model_missing', 'model_not_installed': 'model_missing',
    'no_model_loaded': 'model_offline', '1113': 'model_usage_limit',
    '1308': 'model_usage_limit', 'exceed_context_size_error': 'model_context_limit',
    'insufficient_balance': 'model_usage_limit', 'billing_error': 'model_usage_limit',
    'rate_limit_error': 'model_rate_limited', 'rate_limit': 'model_rate_limited',
    'api_error': 'model_provider_error', 'overloaded_error': 'model_provider_error',
    'authentication_error': 'model_auth_rejected', 'not_authenticated': 'model_auth_rejected',
    'invalid_token': 'model_auth_rejected', 'invalid_grant': 'model_auth_rejected',
    'authentication_failed': 'model_auth_rejected', 'invalid_api_key': 'model_auth_rejected',
    'permission_error': 'model_auth_rejected', 'error_max_turns': 'steps_limit',
    'error_max_budget_usd': 'budget_used', 'request_timeout': 'model_timeout',
    'max_tokens': 'model_output_limit', 'length': 'model_output_limit',
    'content_filter': 'model_content_rules', 'model_context_window_exceeded': 'model_context_limit',
    'rate_limit_exceeded': 'model_rate_limited', 'slow_down': 'model_rate_limited',
    'usage_limit_reached': 'model_usage_limit', 'insufficient_quota': 'model_usage_limit',
    'credit_balance_exhausted': 'model_usage_limit',
    'organization_spend_limit_exceeded': 'model_usage_limit',
    'project_spend_limit_exceeded': 'model_usage_limit', 'usage_not_included': 'model_usage_limit',
    'context_length_exceeded': 'model_context_limit',
    'server_error': 'model_provider_error', 'server_is_overloaded': 'model_provider_error',
    'policy_capacity_unavailable': 'model_provider_error',
    'content_policy_violation': 'model_content_rules', 'cyber_policy': 'model_content_rules',
    'bio_policy': 'model_content_rules', 'misalignment_policy_violation': 'model_content_rules',
}


def token(value):
    # Codes are identifiers, never prose. repr/logs must not carry provider messages.
    if isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9_.:-]{1,128}', value):
        return value
    return 'redacted_identifier' if value is not None else None


def seconds(value, *, now=None):
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        try:
            result = parsedate_to_datetime(value).timestamp() - (time.time() if now is None else now)
        except (ValueError, TypeError, OverflowError, AttributeError, OSError):
            return None
    return max(0.0, result) if math.isfinite(result) else None


def reset_time(value):
    try:
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, str) and 'T' in value:
            dt = datetime.fromisoformat(value)
            if not dt.tzinfo:
                return None
            return dt.astimezone(timezone.utc).isoformat()
        return datetime.fromtimestamp(float(value), timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError, OSError):
        return None


@dataclass(frozen=True)
class ProviderFailure:
    code: str = 'model_stopped'
    event_type: str | None = None
    provider_code: str | None = None
    provider_type: str | None = None
    incomplete_reason: str | None = None
    retry_after: float | None = None
    resets_at: str | None = None
    status: int | None = None
    # Buffered Codex transports historically retry connection failures.
    transport_retry: bool = False

    @property
    def sentence(self):
        return SENTENCES[self.code]

    def public(self, *, partial=False, changed=False):
        retry_at = self.resets_at
        if retry_at is None and self.retry_after is not None:
            retry_at = time.time() + self.retry_after
        return reply_failure(self.code, retry_at=retry_at, partial=partial, changed=changed)

    @property
    def retryable(self):
        return (self.transport_retry or self.code in {'model_rate_limited', 'model_provider_error'}
                or (self.status == 504 and self.code == 'model_timeout'))

    def log(self):
        logger.warning('Model failure category=%s event_type=%s provider_code=%s provider_type=%s '
                       'incomplete_reason=%s retry_after_seconds=%s resets_at=%s status=%s',
                       self.code, self.event_type, self.provider_code, self.provider_type,
                       self.incomplete_reason, self.retry_after, self.resets_at, self.status)


def from_payload(payload=None, *, event_type=None, status=None, headers=None, fallback=None):
    payload = payload if isinstance(payload, dict) else {}
    response = payload.get('response')
    response = response if isinstance(response, dict) else payload
    error = response.get('error')
    error = error if isinstance(error, dict) else response
    details = response.get('incomplete_details') or {}
    reason = token(details.get('reason')) if isinstance(details, dict) else None
    raw = error.get('code')
    code, kind = token(str(raw) if type(raw) is int else raw), token(error.get('type'))
    if status is None:
        status = error.get('status') or payload.get('api_error_status') or payload.get('status')
    if isinstance(status, str) and re.fullmatch(r'[0-9]{3}', status):
        status = int(status)
    if type(status) is not int:
        status = None
    if code in {'400', '401', '402', '403', '404', '408', '429', '500', '502', '503', '504'}:
        status = int(code) if code in {"401", "403"} else status or int(code)
        code = None
    # The top-level event type is not an error type.
    if error is payload and kind == event_type:
        kind = None
    category = CODE_CATEGORIES.get(code or kind, 'model_stopped')
    if status in {401, 403} or 'model_auth_rejected' in (
            category, CODE_CATEGORIES.get(kind), CODE_CATEGORIES.get(token(payload.get('api_error_status')))):
        category = 'model_auth_rejected'
    elif code and code not in CODE_CATEGORIES:
        category = 'model_stopped'
    elif reason == 'content_filter':
        category = 'model_content_rules'
    elif reason == 'max_output_tokens':
        category = 'model_output_limit'
    elif not code and not kind:
        category = ('model_rate_limited' if status == 429 else
                    'model_usage_limit' if status == 402 else
                    'model_timeout' if status in {408, 504} else
                    'model_provider_error' if status is not None and status >= 500 else
                    fallback or 'model_stopped')
    # Read only named timing fields; never keep/log arbitrary headers or messages.
    delay_values = []
    for source in (headers, error.get('headers'), response.get('headers'), payload.get('headers')):
        if hasattr(source, 'items'):
            timing = {str(k).lower(): v for k, v in source.items()
                      if str(k).lower() in {'retry-after', 'retry-after-ms'}}
            delay_values.append(seconds(timing.get('retry-after')))
            ms = seconds(timing.get('retry-after-ms'))
            delay_values.append(ms / 1000 if ms is not None else None)
    for source in (error, response, payload):
        delay_values.append(seconds(source.get('retry_after')))
        ms = seconds(source.get('retry_after_ms'))
        delay_values.append(ms / 1000 if ms is not None else None)
    # Codex CLI parses this narrow phrase only for rate-limit errors.
    if category == 'model_rate_limited' and isinstance(error.get('message'), str):
        match = re.search(r'(?i)try again in\s*(\d+(?:\.\d+)?)\s*(ms|seconds?|s)\b', error['message'])
        if match:
            parsed = seconds(match[1])
            if parsed is not None:
                delay_values.append(parsed / (1000 if match[2].lower() == 'ms' else 1))
    delay = max((v for v in delay_values if v is not None), default=None)
    return ProviderFailure(category, token(event_type), code, kind, reason, delay,
                           reset_time(error.get('resets_at') or payload.get('resets_at')), status)


def unavailable_code(backend, reason):
    if backend == 'local':
        return 'model_offline'
    if isinstance(reason, str) and reason.lower().startswith('sign in'):
        return 'model_auth_rejected'
    return 'model_missing'


class ModelChoiceError(ValueError):
    """Catalog rejection with separate setup diagnostics and safe chat copy."""

    def __init__(self, detail, *, failure_code=None):
        super().__init__(detail)
        self.failure_code = failure_code


class ReplyError(RuntimeError):
    """A provider stopped without a usable reply."""

    def __init__(self, failure=None, detail=None):
        self.failure = failure or ProviderFailure()
        super().__init__(detail or self.failure.sentence)


def cli_failure(event):
    if not isinstance(event, dict):
        return ProviderFailure()
    error = event.get('error')
    if isinstance(error, str):
        event = dict(event, error={'code': error})
    elif not isinstance(error, dict):
        status = event.get('api_error_status')
        if isinstance(status, str) and not status.isdigit():
            event = dict(event, error={'code': status})
        elif token(event.get('subtype')) in CODE_CATEGORIES:
            event = dict(event, error={'code': event['subtype']})
    problem = from_payload(event, event_type=event.get('type'))
    if problem.code == 'model_stopped' and event.get('terminal_reason') == 'prompt_too_long':
        return replace(problem, code='model_context_limit')
    return problem


# Codex exec sometimes supplies only an error sentence. Never inspect reply
# text, tool output or stderr, and never retain the sentence in the result.
_CODEX_ERRORS = (
    ('model_auth_rejected', ('status 401', 'status: 401', 'not logged in', 'please log in',
                             'login again', 'refresh token', 'sign in again')),
    ('model_usage_limit', ('usage limit', 'quota exceeded')),
    ('model_context_limit', ('context window',)),
    ('model_rate_limited', ('status: 429', 'status 429', 'rate limit', '429 too many requests')),
    ('model_provider_error', ('stream disconnected', 'high demand', 'at capacity', 'status 5', 'status: 5')),
    ('model_missing', ('does not exist or you do not have access', 'model is not supported')),
)


def codex_reconnecting(event):
    message = event.get('message')
    return event.get('type') == 'error' and isinstance(message, str) and message.startswith('Reconnecting')


def codex_failure(event):
    problem = cli_failure(event)
    if problem.code != 'model_stopped' or not isinstance(event, dict):
        return problem
    if event.get('type') not in (None, 'turn.failed', 'error'):
        return problem
    error = event.get('error')
    message = error.get('message') if isinstance(error, dict) else None
    if event.get('type') == 'error' and not message:
        message = event.get('message')
    if isinstance(message, str):
        lower = message.lower()
        for code, phrases in _CODEX_ERRORS:
            if any(phrase in lower for phrase in phrases):
                return replace(problem, code=code)
    return problem


def http_payload(data, status, headers):
    # An unknown body code must not hide the HTTP transport status. Keep
    # workflow/event classification independent of this HTTP-only fallback.
    problem = from_payload(data, status=status, headers=headers, event_type='http.error')
    if problem.code == 'model_stopped':
        return replace(problem, code=from_payload(status=status).code)
    return problem


def describe_failure(exc):
    failure = getattr(exc, 'failure', None) or getattr(exc, 'reply_failure', None)
    if isinstance(failure, ProviderFailure):
        return failure
    import aiohttp
    import httpx
    import socket
    from openai import APIConnectionError, APIStatusError, APITimeoutError
    if isinstance(exc, (TimeoutError, httpx.TimeoutException, APITimeoutError)):
        return ProviderFailure('model_timeout')
    if isinstance(exc, (ConnectionError, socket.gaierror, aiohttp.ClientConnectionError,
                        aiohttp.ClientPayloadError, httpx.TransportError, APIConnectionError)):
        return ProviderFailure('model_unreachable')
    if isinstance(exc, ModelChoiceError) and exc.failure_code:
        return ProviderFailure(exc.failure_code)
    if isinstance(exc, aiohttp.ContentTypeError):
        return ProviderFailure()
    if isinstance(exc, aiohttp.ClientResponseError):
        return from_payload(status=exc.status, event_type='http.error', headers=exc.headers)
    if isinstance(exc, (APIStatusError, httpx.HTTPStatusError)):
        body = getattr(exc, 'body', None)
        if body is None and exc.response.is_stream_consumed:
            try:
                body = exc.response.json()
            except (ValueError, httpx.StreamError):
                pass
        return http_payload(body, exc.response.status_code, exc.response.headers)
    from .openai_codex_auth import CodexProviderError
    if isinstance(exc, CodexProviderError):
        return from_payload(status=exc.status, event_type='codex.error')
    return None


class AdapterError(RuntimeError):
    """Keep the adapter's exception type for existing retry and routing decisions."""

    def __init__(self, detail, *, failure=None):
        super().__init__(detail)
        self.reply_failure = failure or ProviderFailure()


async def http_failure(response):
    import aiohttp
    import json
    try:
        if isinstance(response, aiohttp.ClientResponse):
            raw = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                raw.extend(chunk)
                if len(raw) > 65536:
                    break
            data = json.loads(raw) if len(raw) <= 65536 else None
        else:
            data = json.loads(await response.text())
    except (ValueError, TypeError, aiohttp.ClientError, TimeoutError):
        data = None
    return http_payload(data, response.status, response.headers)


async def check_response(response):
    import aiohttp
    status = getattr(response, 'status', None)
    if type(status) is int and status >= 400:
        failure = await http_failure(response)
        try:
            response.raise_for_status()
        except aiohttp.ClientResponseError as exc:
            exc.reply_failure = failure
            raise
        raise ReplyError(failure)
    response.raise_for_status()


def check_event(data):
    if not isinstance(data, dict):
        raise ReplyError()
    if data.get('error') or data.get('type') == 'error':
        raise ReplyError(from_payload(data, event_type=data.get('type')))
    return data


def check_finish(reason):
    if reason in ('length', 'max_tokens', 'content_filter', 'model_context_window_exceeded'):
        raise ReplyError(ProviderFailure(CODE_CATEGORIES[reason]))
    if reason == 'error':
        raise ReplyError()


async def read_reply(response):
    await check_response(response)
    try:
        data = check_event(await response.json(content_type=None))
    except ValueError:
        raise ReplyError() from None
    choices = data.get('choices')
    if 'choices' in data:
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ReplyError()
        reason = choices[0].get('finish_reason')
        message = choices[0].get('message')
        text = message.get('content') if isinstance(message, dict) else None
    else:
        reason = data.get('stop_reason')
        blocks = data.get('content')
        text = None
        if isinstance(blocks, list):
            text = ''.join(block['text'] for block in blocks
                           if isinstance(block, dict) and block.get('type') == 'text'
                           and isinstance(block.get('text'), str))
    # Buffered helpers can use a truncated answer. Live streams must still
    # report that the person can continue after a length limit.
    if reason not in ('length', 'max_tokens') or not isinstance(text, str) or not text.strip():
        check_finish(reason)
    return data


async def stream_reply(response, *, claude=False):
    """OpenAI-compatible and Claude SSE. Check terminal errors even after text."""
    import json
    await check_response(response)
    async for raw in response.content:
        line = raw.decode('utf-8', errors='replace').strip()
        if not line.startswith(('data:', '{')):
            continue
        chunk = line.removeprefix('data:').strip()
        if chunk == '[DONE]':
            break
        try:
            obj = check_event(json.loads(chunk))
        except ValueError:
            continue  # retain tolerance for malformed keepalives
        if claude:
            if obj.get('type') == 'message_stop':
                break
            delta = obj.get('delta') or {}
            text = delta.get('text') if obj.get('type') == 'content_block_delta' else None
            reason = delta.get('stop_reason')
        else:
            choices = obj.get('choices')
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                continue
            choice = choices[0]
            text = (choice.get('delta') or {}).get('content')
            reason = choice.get('finish_reason')
        if isinstance(text, str) and text:
            yield text
        check_finish(reason)
