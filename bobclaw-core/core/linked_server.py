"""One owner-enrolled, lane-local MCP link. Core owns this transport."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import time
import weakref
from urllib.parse import urlsplit

import httpcore
import httpx
from httpcore._backends.anyio import AnyIOBackend
from jsonschema.validators import validator_for
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

CONNECT_SECONDS = 10
CALL_SECONDS = 120
MAX_ARGUMENT_BYTES = 65_536
MAX_RESULT_BYTES = 262_144
MAX_IN_FLIGHT = 4
MAX_TOOLS = 32
LINKS = Path('/etc/bob/linked-servers')
TOOL_NAME = re.compile(r'[A-Za-z0-9_-]{1,46}')
LANE_NAME = re.compile(r'[a-z][a-z0-9_-]{0,31}')
TRUNCATION_NOTICE = '\n[Linked server text was cut at the result byte limit.]'
ERRORS = {
    'invalid_link_url': 'Use an HTTP or HTTPS URL with a host and path, without credentials, query or fragment, up to 2048 characters.',
    'linked_destination_refused': 'The linked server destination is loopback, link-local, multicast, unspecified or broadcast and is refused.',
    'invalid_link_label': 'Use a label of one to 60 printable characters.',
    'invalid_link_tools': 'Choose one to 32 distinct tool names containing one to 46 letters, digits, underscores or hyphens.',
    'linked_tool_missing': 'An enrolled or requested tool is no longer listed by the linked server.',
    'linked_server_unreachable': 'The linked server could not be reached; ask the owner to check its address and network path.',
    'linked_server_timeout': 'The linked server call timed out; ask the owner to check the server before retrying.',
    'linked_tool_error': 'The linked server reported a tool error; check its returned text before retrying.',
    'linked_result_invalid': 'The linked server returned an invalid MCP response.',
    'invalid_tool_arguments': 'The supplied arguments do not match the enrolled schema or exceed the argument byte limit.',
    'tool_not_bound': 'This linked tool is not available to this turn or workflow stage.',
    'invalid_link_snapshot': 'The enrolled link file or tool schema is invalid; ask the owner to enroll it again.',
}
logger = logging.getLogger('bob.linked_server.audit')


class LinkError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(ERRORS[code])


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def validate_url(value):
    try:
        if (not isinstance(value, str) or not value or len(value) > 2048
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)
                or any(c in value for c in ('\\', '?', '#'))):
            raise ValueError()
        p = urlsplit(value)
        if (p.scheme not in {'http', 'https'} or not p.hostname or not p.path.startswith('/')
                or p.username is not None or p.password is not None or '@' in p.netloc
                or p.port is not None and not 1 <= p.port <= 65535):
            raise ValueError()
        if p.netloc.startswith('['):
            if not re.fullmatch(r'\[[0-9A-Fa-f:.]+\](?::[0-9]+)?', p.netloc):
                raise ValueError()
        elif ':' in p.netloc:
            authority, separator, port = p.netloc.partition(':')
            if not port or not port.isascii() or not port.isdigit():
                raise ValueError()
        host = p.hostname
        if '%' in host:
            raise ValueError()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            labels = host.rstrip('.').encode('idna').decode('ascii').split('.')
            if len(host) > 253 or any(not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', x) for x in labels):
                raise ValueError()
        return value
    except (ValueError, UnicodeError):
        raise LinkError('invalid_link_url') from None


def encrypted(url):
    return urlsplit(url).scheme == 'https'


def validate_address(value):
    try:
        ip = ipaddress.ip_address(value)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if (ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified
                or ip == ipaddress.ip_address('255.255.255.255')):
            raise ValueError()
    except ValueError:
        raise LinkError('linked_destination_refused') from None
    return str(ip)


def validate_label(label):
    if not isinstance(label, str) or not 1 <= len(label) <= 60 or not all(c.isprintable() for c in label):
        raise LinkError('invalid_link_label')
    return label


def validate_names(names):
    if (not isinstance(names, list) or not 1 <= len(names) <= MAX_TOOLS
            or any(not isinstance(n, str) or not TOOL_NAME.fullmatch(n) for n in names)
            or len(set(names)) != len(names)):
        raise LinkError('invalid_link_tools')
    return names


def validate_schema(schema):
    if not isinstance(schema, dict) or schema.get('type') != 'object':
        raise LinkError('invalid_link_snapshot')
    # Never retrieve a reference URL supplied by the other server, even for validation.
    def local_refs(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {'$ref', '$dynamicRef', '$recursiveRef'} and (not isinstance(child, str) or not child.startswith('#')):
                    raise LinkError('invalid_link_snapshot')
                if key == '$id' and isinstance(child, str) and not child.startswith('#'):
                    raise LinkError('invalid_link_snapshot')
                local_refs(child)
        elif isinstance(value, list):
            for child in value:
                local_refs(child)
    try:
        local_refs(schema)
        validator_for(schema).check_schema(schema)
    except LinkError:
        raise
    except Exception:
        raise LinkError('invalid_link_snapshot') from None
    return schema


def validate_snapshot(value):
    try:
        if value['version'] != 1 or value['auth'] != {'kind': 'none'}:
            raise ValueError()
        validate_url(value['url'])
        validate_label(value['label'])
        validate_names([t['name'] for t in value['tools']])
        for tool in value['tools']:
            if not isinstance(tool['description'], str):
                raise ValueError()
            validate_schema(tool['inputSchema'])
        if not all(isinstance(value['server'][k], str) for k in ('name', 'version')):
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise LinkError('invalid_link_snapshot') from None
    return value


def link_path(lane):
    if not LANE_NAME.fullmatch(lane):
        raise LinkError('invalid_link_snapshot')
    return LINKS / (lane + '.json')


def read_snapshot(path):
    # The directory is root-owned; no symlinks, nonregular files or writable grants.
    for parent in (path.parent, *path.parent.parents):
        info = parent.lstat()
        if stat.S_ISLNK(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise LinkError('invalid_link_snapshot')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o640 or info.st_size > 4 * 1024 * 1024
                or os.geteuid() != 0 and info.st_gid != os.getegid()):
            raise LinkError('invalid_link_snapshot')
        with os.fdopen(fd, 'r', encoding='utf-8', closefd=False) as stream:
            return validate_snapshot(json.load(stream))
    finally:
        os.close(fd)


def current_snapshot():
    from core.worker import mode
    from core.lane_config import configured_mode
    if mode() != 'worker' or not configured_mode():
        return None
    try:
        # Match the service working directory without loading any provider keys.
        root = Path(os.environ.get('BOB_LANE_ROOT') or Path.cwd()).resolve()
        path = link_path(root.parent.name)
        if not path.parent.exists():
            return None
        return read_snapshot(path)
    except (OSError, ValueError, TypeError):
        # A damaged enrollment never grants a tool or breaks an ordinary turn.
        return None


class PinnedBackend(AnyIOBackend):
    """Resolve immediately before each TCP connection; connect only to a checked literal.

    The original HTTP origin stays intact for Host, TLS SNI and certificate checks.
    The injected validator is a test seam, never a runtime setting.
    """
    def __init__(self, validator=validate_address):
        self.validator = validator

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        async with asyncio.timeout(min(timeout or CONNECT_SECONDS, CONNECT_SECONDS)):
            infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
            addresses = list(dict.fromkeys(info[4][0] for info in infos))
            if not addresses:
                raise OSError('no address')
            for address in addresses:
                self.validator(address)
            last = None
            for address in addresses:
                try:
                    return await super().connect_tcp(address, port, timeout, local_address, socket_options)
                except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                    last = exc
            raise last


async def refuse_redirect(response):
    # The SDK supplies follow_redirects=True on individual requests, overriding
    # the client default. A response hook runs before httpx follows any hop.
    if 300 <= response.status_code < 400:
        raise LinkError('linked_server_unreachable')


def http_client(*, validator=validate_address):
    transport = httpx.AsyncHTTPTransport(verify=True, trust_env=False, retries=0)
    # httpx has no public network-backend parameter. Replace its unused pool
    # with httpcore's public backend extension, preserving httpx error mapping.
    if not isinstance(getattr(transport, '_pool', None), httpcore.AsyncConnectionPool):
        # An httpx that keeps its pool elsewhere would ignore the replacement and
        # connect without the destination check. Refuse instead of connecting.
        raise LinkError('linked_server_unreachable')
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=ssl.create_default_context(), network_backend=PinnedBackend(validator), retries=0)
    return httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
                            event_hooks={'response': [refuse_redirect]},
                            timeout=httpx.Timeout(CALL_SECONDS, connect=CONNECT_SECONDS))


@asynccontextmanager
async def session(url, *, validator=validate_address):
    validate_url(url)
    async with http_client(validator=validator) as client:
        async with streamable_http_client(url, http_client=client) as (reader, writer, _):
            async with ClientSession(reader, writer) as connection:
                identity = await connection.initialize()
                yield connection, identity


async def list_snapshot(connection):
    tools, cursor, seen = [], None, set()
    while True:
        listing = await connection.list_tools(cursor=cursor)
        tools.extend({'name': t.name, 'description': t.description or '', 'inputSchema': t.inputSchema}
                     for t in listing.tools)
        cursor = listing.nextCursor
        if len(tools) > 4096 or cursor and cursor in seen:
            raise LinkError('linked_result_invalid')
        if not cursor:
            break
        seen.add(cursor)
    if len({t['name'] for t in tools}) != len(tools):
        raise LinkError('linked_result_invalid')
    return tools


def error_code(exc):
    # anyio/MCP may wrap a transport failure in one or more task groups.
    if isinstance(exc, BaseExceptionGroup):
        codes = [error_code(e) for e in exc.exceptions]
        for code in ('linked_server_timeout', 'linked_destination_refused', 'linked_tool_missing', 'linked_result_invalid'):
            if code in codes:
                return code
        return codes[0]
    if isinstance(exc, LinkError):
        return exc.code
    if isinstance(exc, (TimeoutError, httpx.TimeoutException, httpcore.TimeoutException)):
        return 'linked_server_timeout'
    from mcp.shared.exceptions import McpError
    from pydantic import ValidationError
    if isinstance(exc, (ValidationError, ValueError, TypeError, RuntimeError)):
        return 'linked_result_invalid'
    if isinstance(exc, McpError):
        return 'linked_result_invalid'
    return 'linked_server_unreachable'


async def discover(url, *, validator=validate_address):
    try:
        async with asyncio.timeout(CALL_SECONDS):
            async with session(url, validator=validator) as (connection, identity):
                return {'server': {'name': identity.serverInfo.name, 'version': identity.serverInfo.version},
                        'tools': await list_snapshot(connection)}
    except Exception as exc:
        raise LinkError(error_code(exc)) from None


def enroll(url, label, live, names=None):
    validate_url(url)
    validate_label(label)
    chosen = validate_names(names if names is not None else [t['name'] for t in live['tools']])
    available = {t['name']: t for t in live['tools']}
    if any(name not in available for name in chosen):
        raise LinkError('linked_tool_missing')
    value = dict(version=1, url=url, label=label, auth={'kind': 'none'}, server=live['server'],
                 tools=[available[name] for name in chosen])
    validate_snapshot(value)
    if len(canonical(value).encode('utf-8')) > 4 * 1024 * 1024:
        raise LinkError('invalid_link_snapshot')
    return value


def compare_tools(snapshot, live):
    current = {t['name']: t for t in live['tools']}
    return [{'name': t['name'], 'state': 'missing' if t['name'] not in current else
             'unchanged' if t == current[t['name']] else 'changed'} for t in snapshot['tools']]


_semaphores = weakref.WeakKeyDictionary()


def semaphore():
    loop = asyncio.get_running_loop()
    # One core process serves one lane; every face and conversation shares four slots.
    return _semaphores.setdefault(loop, asyncio.Semaphore(MAX_IN_FLIGHT))


def bounded_text(blocks):
    pieces, size, dropped, cut = [], 0, 0, False
    for block in blocks:
        if getattr(block, 'type', None) != 'text':
            dropped += 1
            continue
        if not isinstance(block.text, str):
            raise LinkError('linked_result_invalid')
        raw = (('\n' if pieces else '') + block.text).encode('utf-8')
        remaining = MAX_RESULT_BYTES - size
        if len(raw) > remaining:
            cut = True
        part = raw[:max(0, remaining)].decode('utf-8', 'ignore')
        pieces.append(part)
        size += len(part.encode('utf-8'))
    text = ''.join(pieces)
    if cut:
        notice = TRUNCATION_NOTICE.encode('utf-8')
        text = text.encode('utf-8')[:MAX_RESULT_BYTES-len(notice)].decode('utf-8', 'ignore') + TRUNCATION_NOTICE
    return text, cut, dropped


def failure(code):
    return {'ok': False, 'status': 'refused' if code in {'tool_not_bound', 'invalid_tool_arguments'} else 'failed',
            'error': {'code': code, 'detail': ERRORS[code]}}


async def call_tool(snapshot, name, arguments, *, validator=validate_address, conversation=None, face=None):
    started = time.monotonic()
    argument_hash = hashlib.sha256(b'').hexdigest()
    result = failure('linked_result_invalid')
    problem = None
    try:
        try:
            raw = canonical(arguments).encode('utf-8')
        except (ValueError, TypeError, UnicodeError):
            raise LinkError('invalid_tool_arguments') from None
        argument_hash = hashlib.sha256(raw).hexdigest()
        from core.execution.workflow_context import current
        if current.get() is not None:
            raise LinkError('tool_not_bound')
        if not snapshot:
            raise LinkError('tool_not_bound')
        tool = next((t for t in snapshot['tools'] if t['name'] == name), None)
        if tool is None:
            raise LinkError('tool_not_bound')
        if not isinstance(arguments, dict) or len(raw) > MAX_ARGUMENT_BYTES:
            raise LinkError('invalid_tool_arguments')
        try:
            validator_for(tool['inputSchema'])(tool['inputSchema']).validate(arguments)
        except Exception as exc:
            # Say which argument is wrong, so the model can correct the call.
            # This goes back to the model only; the audit record stays content-free.
            problem = str(getattr(exc, 'message', '') or '')[:300] or None
            raise LinkError('invalid_tool_arguments') from None
        async with asyncio.timeout(CALL_SECONDS):
            async with semaphore():
                async with session(snapshot['url'], validator=validator) as (connection, _):
                    # Check presence, but never adopt the live schema or description.
                    if name not in {t['name'] for t in await list_snapshot(connection)}:
                        raise LinkError('linked_tool_missing')
                    response = await connection.call_tool(name, arguments)
                    text, cut, dropped = bounded_text(response.content)
                    result = {'ok': not response.isError, 'server_label': snapshot['label'], 'tool': name,
                              'untrusted': True, 'content_role': 'untrusted_data', 'text': text,
                              'truncated': cut, 'dropped_content_blocks': dropped}
                    if response.isError:
                        result.update(status='failed', error={'code': 'linked_tool_error', 'detail': ERRORS['linked_tool_error']})
    except Exception as exc:
        code = error_code(exc)
        result = failure(code)
        if code == 'invalid_tool_arguments' and problem:
            result['problem'] = problem
    finally:
        if conversation is None or face is None:
            from core.tools.projects import _current_conversation_id
            from core.tools.registry import _skill_face_id
            conversation = conversation or _current_conversation_id.get()
            face = face or _skill_face_id.get()
        receipt = dict(event='linked_tool_call', time=datetime.now(timezone.utc).isoformat(),
                       conversation=conversation, face=face, tool='linked__' + name,
                       arguments_sha256=argument_hash, result_bytes=len(result.get('text', '').encode('utf-8')),
                       outcome_code=result.get('error', {}).get('code', 'ok'),
                       duration_ms=round((time.monotonic()-started)*1000))
        logger.info(canonical(receipt))
    return canonical(result)


def linked_tools(snapshot=None):
    from core.execution.workflow_context import current
    if current.get() is not None:
        return []
    snapshot = snapshot if snapshot is not None else current_snapshot()
    if not snapshot:
        return []
    from langchain_core.tools import BaseTool
    from pydantic import BaseModel

    class LinkedTool(BaseTool):
        # A dict args_schema prevents LangChain from coercing or dropping fields.
        # Validation and refusal happen inside call_tool against the exact snapshot.
        snapshot: dict
        remote_name: str

        def get_input_schema(self, config=None):
            schema = self.args_schema
            class SnapshotSchema(BaseModel):
                @classmethod
                def model_json_schema(cls, *args, **kwargs):
                    return schema
            return SnapshotSchema

        def _run(self, *args, **kwargs):
            raise RuntimeError('Linked tools require the asynchronous core turn path.')

        async def ainvoke(self, input, config=None, **kwargs):
            # The core loop passes raw JSON arguments. Do not let LangChain
            # reinterpret a remote argument named type as a ToolCall envelope.
            return await call_tool(self.snapshot, self.remote_name, input)

        async def _arun(self, *args, **kwargs):
            return await call_tool(self.snapshot, self.remote_name, kwargs if not args else args[0])

    return [LinkedTool(name='linked__' + t['name'], remote_name=t['name'], snapshot=snapshot,
                       description=('[' + snapshot['label'] + ', a linked Bob server] ' + t['description'])[:2000],
                       args_schema=t['inputSchema']) for t in snapshot['tools']]
