"""FB F4: the Codex CLI in Bob's tool loop, on the CC2 turn bridge.

`codex exec --json` runs in the worker's turn service with Bob's surface-bound
tools as the MCP server "bob" (Codex shows them to the model in the `mcp__bob`
namespace). Every call crosses the bridge into Bob's `_run_tool_loop`, which
decides, runs and audits it exactly as for Claude; this class only reads
Codex's JSON events instead of Claude's stream-json.
"""
from core.backends.claude_turn import ClaudeTurn, ClaudeTurnError
from core.backends.provider_failure import codex_failure as failure, codex_reconnecting
from core.worker.contract import WorkerUnavailable


class CodexTurnError(ClaudeTurnError):
    pass


class CodexTurn(ClaudeTurn):
    backend = 'codex_code'
    network_profile = 'codex'

    def __init__(self, *, model, profile='gpt', **kwargs):
        super().__init__(model=model, **kwargs)
        self.profile = profile

    def start_value(self, system, history, schemas, proxy):
        from core.model_choices import CODEX_EFFORTS
        from core.worker.codex_turn_contract import validate_start
        value = {'version': 1, 'cli': 'codex', 'model': self.model or '', 'profile': self.profile,
                 'system': system, 'history': history, 'tools': schemas, 'timeout': 86400,
                 'network_proxy': proxy}
        if self.effort in CODEX_EFFORTS:
            value['effort'] = self.effort
        from core.context.cli import fit_turn
        value = fit_turn(value, self.backend)
        validate_start(value)
        return value

    def identify(self, reported=None):
        # Codex's JSON events name no model; its MCP call metadata does.
        if not self.actual:
            self.observe(reported if isinstance(reported, str) else self.model or 'codex-default')

    async def rpc(self, event):
        if isinstance(event, dict) and event.get('method') == 'tools/call':
            params = event.get('params')
            meta = params.get('_meta') if isinstance(params, dict) else None
            turn = meta.get('x-codex-turn-metadata') if isinstance(meta, dict) else None
            self.identify(turn.get('model') if isinstance(turn, dict) else None)
        await super().rpc(event)

    async def handle_cli(self, event):
        """One `codex exec --json` event."""
        typ = event.get('type')
        if typ in ('item.started', 'item.completed'):
            item = event.get('item') if isinstance(event.get('item'), dict) else {}
            kind, identity = item.get('type'), item.get('id')
            if kind == 'mcp_tool_call' and item.get('server') == 'bob':
                name = str(item.get('tool') or '')
                if typ == 'item.started' and identity not in self.declared_tool_ids:
                    args = item.get('arguments')
                    self.remaining_tools.append({'name': name, 'args': args if isinstance(args, dict) else {},
                                                 'id': identity, 'cli_name': 'mcp__bob__' + name})
                    if identity:
                        self.declared_tool_ids.add(identity)
                elif typ == 'item.completed' and item.get('status') == 'failed' and isinstance(identity, str):
                    error = item.get('error')
                    self.cli_tool_errors[identity] = (error.get('message') if isinstance(error, dict)
                                                      and isinstance(error.get('message'), str) else '')
            elif kind == 'agent_message' and typ == 'item.completed' and isinstance(item.get('text'), str):
                if self.all_text and not self.all_text.endswith('\n'):
                    self.visible('\n\n')
                self.visible(item['text'])
            # Codex reports warnings as items of type "error"; they never end a turn.
        elif typ == 'turn.completed':
            self.result_usage_seen = True
            self.report_unreached({})
            self.identify()
            usage = event.get('usage')
            if isinstance(usage, dict):
                cached = usage.get('cached_input_tokens', 0)
                total = usage.get('input_tokens', 0)
                output = usage.get('output_tokens', 0)
                if not all(type(v) is int and v >= 0 for v in (cached, total, output)):
                    raise WorkerUnavailable('invalid Codex usage counters')
                usage = {'input_tokens': max(total - cached, 0), 'cache_read_input_tokens': cached,
                         'cache_creation_input_tokens': 0, 'output_tokens': output}
            self.record_usage(usage)
            self.result = event
        elif typ == 'turn.failed':
            problem = failure(event)
            self.record_usage(None)
            raise CodexTurnError(problem, tools_ran=self.tools_ran)
        elif typ == 'error':
            if codex_reconnecting(event):
                # The same invocation may still succeed. Keep only a safe
                # category in case it exits without a terminal Codex event.
                self.pending_failure = failure(event)
                return
            raise CodexTurnError(failure(event), tools_ran=self.tools_ran)
