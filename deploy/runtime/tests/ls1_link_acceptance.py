#!/opt/bob/.venv/bin/python
"""Root-only, temporary read-only linked-server acceptance check."""
from contextlib import nullcontext
import json
from pathlib import Path
import sys
from types import SimpleNamespace

if __name__ == '__main__':
    # Only a direct run names the installed copies. A test that loads this file
    # keeps its own import path, so installed modules never shadow a checkout.
    sys.path[:0] = ['/usr/local/lib/bob_runtime', '/opt/bob/bobclaw-core']
from link import (Parser, CommandError, command_failure, execute, lane_info, link_path,
                  load, locked, require_root, as_core)


def main(argv=None):
    step, dirty = 'arguments', False
    try:
        require_root()
        parser = Parser()
        parser.add_argument('--lane', required=True)
        parser.add_argument('--url', required=True)
        parser.add_argument('--tool', required=True)
        parser.add_argument('--arguments', default='{}')
        args = parser.parse_args(argv)
        arguments = json.loads(args.arguments)
        root, ids = lane_info(args.lane)
        # Hold the same allocation/link locks throughout; no enrollment can race
        # the initial empty check or be accidentally removed by our cleanup.
        with locked(args.lane):
            step = 'precondition'
            if load(link_path(args.lane)) is not None:
                raise CommandError('link_already_enrolled')
            def command(name):
                return execute(SimpleNamespace(command=name, lane=args.lane, url=args.url,
                               label='Acceptance check', tools=args.tool, all_tools=False),
                               guard=lambda _: nullcontext())
            try:
                for step in ('probe', 'set', 'status'):
                    if step == 'set':
                        dirty = True
                    result = command(step)
                    if not result['ok'] or step != 'probe' and result['reachable'] is not True:
                        raise RuntimeError('The link check did not succeed.')
                    print(json.dumps({'step': step, 'result': result}), flush=True)
                step = 'call'
                result = as_core(root, ids, {'op': 'call', 'tool': args.tool, 'arguments': arguments})
                # Do not print potentially private returned content.
                if not result['ok']:
                    print(json.dumps({'step': step, 'error': result.get('error')}), flush=True)
                    raise RuntimeError('The linked tool call failed.')
                print(json.dumps({'step': step, 'ok': True, 'truncated': result['truncated']}), flush=True)
            finally:
                if dirty:
                    try:
                        result = command('clear')
                        print(json.dumps({'step': 'clear', 'result': result}), flush=True)
                    except Exception:
                        step = 'clear'
                        raise
        print('PASS', flush=True)
        return 0
    except Exception as exc:
        error = command_failure(exc.code)['error'] if hasattr(exc, 'code') else {'detail': 'The acceptance step failed.'}
        print(json.dumps({'result': 'FAIL', 'step': step, 'error': error}), flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
