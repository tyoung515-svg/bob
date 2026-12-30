"""Fixed Codex turn invocation (FB F4): `codex exec` with Bob's tools over the turn bridge.

Same wire contract and MCP relay as CC2 Claude turns. Bob's tools reach Codex
as one stdio MCP server named "bob", pre-approved on the Codex side because
Bob's own tool loop decides and audits every call. Codex keeps its built-in
tools, confined read-only to the empty turn directory: project and PC work goes
through Bob's tools. No session file is kept; Bob sends the whole history.
"""
import json
import math
import re

from .claude_turn_contract import SHIM, HISTORY_WARNING, start_bytes
from .contract import MAX_REQUEST
from core.model_choices import CODEX_EFFORTS

EXECUTABLE = '/usr/local/bin/codex'
PYTHON = '/opt/bob/.venv/bin/python'
FIELDS = {'version', 'cli', 'model', 'profile', 'system', 'history', 'tools', 'timeout', 'network_proxy'}


def validate_start(value):
    if not isinstance(value, dict) or set(value) - {'effort'} != FIELDS or value.get('cli') != 'codex':
        raise ValueError('invalid Codex turn fields')
    if 'effort' in value and value['effort'] not in CODEX_EFFORTS:
        raise ValueError('invalid Codex reasoning effort')
    if type(value['version']) is not int or value['version'] != 1:
        raise ValueError('invalid Codex turn version')
    if not isinstance(value['model'], str) or (value['model'] and not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', value['model'])):
        raise ValueError('invalid Codex model')
    if not isinstance(value['profile'], str) or not re.fullmatch(r'[a-z][a-z0-9-]{0,31}', value['profile']):
        raise ValueError('invalid Codex profile')
    if (not isinstance(value['system'], str) or len(value['system'].encode('utf-8', 'replace')) > 65536
            or not isinstance(value['history'], list) or not value['history']):
        raise ValueError('invalid Codex history')
    for message in value['history']:
        if (not isinstance(message, dict) or set(message) != {'role', 'content'}
                or message['role'] not in {'user', 'assistant'} or not isinstance(message['content'], str)):
            raise ValueError('invalid Codex history message')
    if not isinstance(value['tools'], list) or len(value['tools']) > 256:
        raise ValueError('invalid Codex tools')
    names = set()
    for tool in value['tools']:
        if (not isinstance(tool, dict) or set(tool) != {'name', 'description', 'inputSchema'}
                or not isinstance(tool['name'], str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', tool['name'])
                or tool['name'] in names or not isinstance(tool['description'], str)
                or not isinstance(tool['inputSchema'], dict)):
            raise ValueError('invalid Codex tool schema')
        names.add(tool['name'])
    if type(value['timeout']) not in (float, int) or not math.isfinite(value['timeout']) or not 1 <= value['timeout'] <= 86400:
        raise ValueError('invalid Codex timeout')
    if len(start_bytes(value)) > MAX_REQUEST:
        raise ValueError('Codex turn too large')
    return value


def profile_words(profile):
    # Current Codex refuses `-p gpt` beside the [profiles.gpt] table in the lane's
    # config.toml. That table only names the provider, so name it directly.
    return ['-c', 'model_provider="openai"'] if profile == 'gpt' else ['-p', profile]


def invocation(value, requests, responses, temporary):
    # -c values are TOML; JSON strings and string arrays are valid TOML.
    server = 'mcp_servers.bob.'
    return [EXECUTABLE, 'exec', '--json', '--skip-git-repo-check', '--ephemeral',
            *profile_words(value['profile']), *(['-m', value['model']] if value['model'] else []),
            '-s', 'read-only', '-C', str(temporary),
            '-c', server + 'command=' + json.dumps(PYTHON),
            '-c', server + 'args=' + json.dumps(['-I', SHIM, str(requests), str(responses)]),
            '-c', server + 'startup_timeout_sec=30',
            '-c', server + 'tool_timeout_sec=86400',
            # Bob answers one bridge call at a time and decides each one itself.
            '-c', server + 'supports_parallel_tool_calls=false',
            '-c', server + 'default_tools_approval_mode="approve"',
            *(['-c', 'model_reasoning_effort=' + json.dumps(value['effort'])] if 'effort' in value else []),
            '-']


def turn_environment(config, temporary, proxy):
    from .contract import child_env
    return {**child_env(config, str(temporary), codex=True), **proxy}


def input_text(system, history):
    # Codex exec has no separate system argument; the prompt carries both.
    return ('Bob instructions (system):\n' + system + '\n\n'
            "Bob's tools are in the mcp__bob namespace.\n"
            + HISTORY_WARNING + json.dumps(history, ensure_ascii=False) + '\n')
