"""Owner-facing descriptions only. No decision, execution or external lookups."""
import re
import shlex

from core.builder.policy import read_only_command
from core.inspection import redact
from core.permissions import task_requires_approval

UNKNOWN = ('risky', 'Bob could not tell what this does.')
READ = ('low', 'This only reads information.')
TEST = ('low', 'This runs the project tests.')
CHANGE = ('risky', 'This can replace existing work.')
DELETE = ('risky', 'This can permanently delete files.')
OUTSIDE = ('risky', 'This sends information outside your workspace.')
NETWORK = ('risky', 'This opens network access and can send data to another computer.')
INSTALL = ('risky', 'This installs software that can run on your computer.')
ADMIN = ('risky', 'This runs with administrator rights.')
FORCE = ('risky', 'A force-push can overwrite other people’s work.')
DELETE_BRANCH = ('risky', 'This can delete branches on another computer.')
MAIN = ('risky', 'This updates the main branch on another computer.')
BRANCH = ('low', 'This pushes a separate branch without forcing an overwrite.')
CREDENTIAL = ('risky', 'This touches credentials or sign-in information.')
_PRIORITY = {READ: 0, TEST: 1, BRANCH: 2, UNKNOWN: 3, CHANGE: 4, INSTALL: 5,
             CREDENTIAL: 6, NETWORK: 7, OUTSIDE: 7, MAIN: 7,
             FORCE: 8, DELETE_BRANCH: 8, DELETE: 8, ADMIN: 9}
MONEY = ('risky', 'This can spend money or increase the spending limit.')
ACCESS = ('risky', 'This lets the agent do more on your PC without asking first.')
SHORT = '… (shortened)'
_SENSITIVE = re.compile(
    r'(?i)(?:\.env\b|\.ssh\b|\.netrc\b|\.aws\b|\.npmrc\b|\.p(?:em|12|fx)\b|\.key\b|'
    r'id_(?:rsa|ed25519)|password|passwd|credentials?|api[_-]?key|secret|token|bearer\s|'
    r'oauth|auth\.json|cookie|sign[-_ ]?in|\blogin(?:[./\\\s]|$)|/etc/shadow|://[^/\s]+@)')
_SECRET_KEY = r'(?:api[_-]?key|token|password|passwd|secret|authorization|cookie)'
_ASSIGNMENT = re.compile(
    rf"""(?ix)({_SECRET_KEY}["']?\s*[:=]\s*|(?<!\S)--?(?:[\w-]+[-_])?{_SECRET_KEY}\s+)"""
    r"""(?:"[^"]*"|'[^']*'|[^\s,;&]+)""")


def _text(value, limit=300, *, multiline=False, middle=False):
    if type(value) not in (str, int, float):
        return ''
    # Redact before shortening so a partial token cannot slip through.
    value = redact(str(value))
    value = re.sub(r'(?i)\bbasic\s+[a-z0-9+/=]{12,}', 'Basic [redacted]', value)
    value = _ASSIGNMENT.sub(r'\1[redacted]', value)
    value = re.sub(r'(://)[^/\s@]+@', r'\1[redacted]@', value)
    if multiline:
        value = value.replace('\r\n', '\n').replace('\r', '\n')
    value = re.sub(r'[\x00-\x1f\x7f\u2028-\u202e\u2066-\u2069\ud800-\udfff]',
                   lambda m: '\n' if multiline and m[0] == '\n' else ascii(m[0])[1:-1], value)
    if len(value) <= limit:
        return value
    if middle:  # A command often does its real work at the end, so keep both ends.
        tail = limit // 2
        return value[:limit-tail-len(SHORT)-1] + SHORT + ' ' + value[-tail:]
    return value[:limit-len(SHORT)] + SHORT


def _card(title, assessment=UNKNOWN, *facts, raw=True):
    risk, reason = assessment
    return {'v': 1, 'title': _text(title, 120),
            'facts': [{'label': label, 'value': text} for label, value in facts
                      if (text := _text(value, middle=True))][:6],
            'risk': risk, 'risk_reason': reason, 'raw': raw}


def _required(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError
    return value


def _sensitive(value):
    return isinstance(value, str) and (bool(_SENSITIVE.search(value)) or redact(value) != value)


def _push(args):
    if any(a.startswith(('--force', '+')) or re.fullmatch('-[a-zA-Z]*f[a-zA-Z]*', a) for a in args):
        return 'Force-push the branch?', FORCE
    if any(a in ('--delete', '-d', '--prune') or a.startswith(':') for a in args):
        return 'Delete remote branches?', DELETE_BRANCH
    refs = [a for a in args if a not in ('--set-upstream', '-u', '--')]
    if len(refs) == 2:
        remote, ref = refs
        dest = re.sub(r'^(?:refs/)?heads/', '', ref.split(':')[-1])
        if (re.fullmatch(r'[\w][\w.-]*', remote) and
                re.fullmatch(r'[\w][\w./-]*(?::[\w][\w./-]*)?', ref)
                and dest and not dest.startswith(('refs/', 'HEAD'))):
            title = f'Push the branch {_text(dest)} to {_text(remote)}?'
            if dest.casefold() in ('main', 'master'):
                return title, MAIN
            return title, BRANCH
    return 'Push changes to a remote repository?', OUTSIDE


def _part(words):
    name, *args = words
    name = name.lower().removesuffix('.exe')
    if name in ('sudo', 'doas', 'su', 'runas') or '-verb runas' in ' '.join(args).lower():
        return 'Run a command as administrator?', ADMIN
    if name in ('rm', 'unlink', 'rmdir', 'del', 'erase', 'remove-item', 'rd') or '-delete' in args:
        return 'Delete files or folders?', DELETE
    if name in ('mv', 'cp', 'tee', 'set-content', 'out-file', 'copy', 'move', 'dd'):
        return 'Write or replace files?', CHANGE
    if name == 'git':
        if args[:1] == ['push']:
            return _push(args[1:])
        if args[:1] in (['reset'], ['clean'], ['restore'], ['checkout']):
            return 'Replace or remove local changes?', CHANGE
        if args[:1] in (['fetch'], ['pull'], ['clone']):
            return 'Connect to a remote repository?', NETWORK
    if name in ('curl', 'wget', 'ssh', 'scp', 'rsync', 'invoke-webrequest', 'invoke-restmethod'):
        return 'Connect to another computer?', NETWORK
    if name in ('mail', 'sendmail', 'mailx', 'send-mailmessage'):
        return 'Send an email?', OUTSIDE
    if 'publish' in args or name == 'publish':
        return 'Publish the project?', OUTSIDE
    if (name in ('install', 'winget', 'msiexec') or name == 'make' and 'install' in args or
            name in ('npm', 'yarn', 'pnpm', 'pip', 'pip3', 'python', 'python3', 'uv', 'apt',
                     'apt-get', 'brew', 'cargo', 'dnf', 'pacman') and
            set(args).intersection(('install', 'i', 'add', 'ci', '-S'))):
        return 'Install software?', INSTALL
    if any(a.startswith(('--output', '--junitxml', '--junit-xml', '--log-file', '--pre=', '--exec')) for a in args):
        return 'Run this command?', UNKNOWN
    if (name in ('pytest', 'py.test') or
            name in ('python', 'python3', 'py') and args[:2] in (['-m', 'pytest'], ['-m', 'unittest']) or
            name == 'make' and args == ['test'] or
            name in ('npm', 'yarn', 'pnpm', 'cargo', 'go', 'dotnet', 'bun') and
            (args[:1] == ['test'] or args[:2] == ['run', 'test'])):
        return 'Run the project tests?', TEST
    if (words == ['true'] or read_only_command(shlex.join(words)) or
            name in ('ls', 'pwd', 'cat', 'head', 'tail', 'wc', 'echo', 'stat', 'grep', 'dir',
                     'type', 'get-content', 'get-childitem', 'get-location', 'write-output', 'cd')):
        return 'Run a read-only command?', READ
    return 'Run this command?', UNKNOWN


# Skip quoted hashes. An apostrophe inside a comment must not open a quote
# spanning the next command. A hash inside a filename does not start a comment.
_SHELL_TOKEN = re.compile(r"""\\.|'[^']*'|"(?:\\.|[^"\\])*"|(?<![^\s;&|()])#[^\n]*|#""")


def _parts(command, shell=None):
    if shell != 'cmd' and '#' in command:
        cleaned = _SHELL_TOKEN.sub(lambda m: ' ' if m[0].startswith('#') else m[0], command)
        if cleaned != command:
            yield 'Run this command?', UNKNOWN
            command = cleaned
    # shlex leaves substitutions in double quotes intact. Inspect their bodies
    # separately, including nested substitutions, before splitting the outer shell.
    while '$(' in command or '`' in command:
        match = re.search(r'\$\(([^()]*)\)|`([^`]*)`', command)
        if not match:
            raise ValueError
        yield from _parts(match[1] or match[2] or '', shell)
        # A computed branch name cannot be assumed to be a new branch.
        command = command[:match.start()] + '$value' + command[match.end():]
    lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|<>()\n')
    lexer.whitespace = ' \t\r'
    lexer.whitespace_split = True
    lexer.commenters = ''
    if shell in ('cmd', 'powershell'):
        lexer.escape = ''
        if shell == 'cmd':
            lexer.quotes = '"'
    words = []
    redirect = None
    for word in lexer:
        # shlex groups adjacent punctuation, including a newline after && or ;.
        if word.endswith('\n') and re.fullmatch(r'[;&|\n]+', word):
            word = word.rstrip('\n') or '\n'
            if word == '\n' and not words and not redirect:
                continue
        if redirect:
            if not word or re.search(r'[;&|<>()\n]', word):
                raise ValueError
            if (redirect.startswith('>') and word != '/dev/null'
                    and not (redirect == '>&' and word in ('0', '1', '2'))):
                yield 'Write command output to a file?', CHANGE
            redirect = None
        elif word in ('>', '>>', '>&', '<', '<&'):
            if words and words[-1].isdigit():
                words.pop()
            redirect = word
        elif word in (';', '&&', '||', '|', '&', '\n'):
            if not words:
                raise ValueError
            yield _part(words)
            words = []
        elif re.fullmatch(r'[;&|<>()\n]+', word):
            raise ValueError
        else:
            words.append(word)
    if redirect or not words:
        raise ValueError
    yield _part(words)


def _command_summary(command, shell=None):
    # A trailing parse error must not erase an earlier identified danger.
    parts = []
    try:
        parts.extend(_parts(command.strip(), shell))
    except ValueError:
        parts.append(('Run this command?', UNKNOWN))
    return max(parts, key=lambda part: _PRIORITY[part[1]])


def _command(args):
    command = _required(args.get('command'))
    folder = args.get('cwd') or args.get('folder')
    title, assessment = _command_summary(command, args.get('shell'))
    # A branch may be called "reset-password" without touching one.
    if assessment != BRANCH and (_sensitive(command) or _sensitive(folder)) and _PRIORITY[assessment] < _PRIORITY[CREDENTIAL]:
        assessment = CREDENTIAL
    if args.get('network') and _PRIORITY[assessment] < _PRIORITY[NETWORK]:
        assessment = NETWORK
    return _card(title, assessment, ('Command', command), ('Folder', folder),
                 ('Shell', args.get('shell')), ('Time limit in seconds', args.get('timeout_s')),
                 ('Network access', 'Requested' if args.get('network') else None))


_LOOK_PARTS = {
    'colours': {'accent', 'theme', 'colors'},
    'text': {'type', 'words'},
    'layout': {'shape', 'detail', 'wide', 'narrow', 'motion', 'mascot', 'thread', 'composer'},
    'tabs': {'tabs'}, 'home page': {'home'}, 'buttons': {'actions'}, 'pages': {'pages'},
    'agents': {'agents', 'agentOrder'}, 'notifications': {'notify'}, 'custom styles': {'css'},
}


def _look_changes(detail):
    # Use only known setting names, including overrides, never labels, CSS or values.
    patch = detail['patch']
    if not isinstance(patch, dict):
        raise ValueError
    keys = set()
    devices = patch.get('devices') or {}
    overrides = [d.get('look') for d in devices.values() if isinstance(d, dict)] if isinstance(devices, dict) else []
    for section in [patch, *overrides]:
        if not isinstance(section, dict):
            continue
        keys.update(section.keys() - {'wide', 'narrow'})
        for size in ('wide', 'narrow'):
            if size in section:
                settings = section[size]
                if isinstance(settings, dict) and 'tabs' in settings:
                    keys.add('tabs')
                    if len(settings) == 1:
                        continue
                keys.add(size)
    parts = [label for label, fields in _LOOK_PARTS.items() if keys & fields]
    return ', '.join(parts) or ('saved look' if detail.get('saved_name') else 'appearance settings')


_WORK_LABELS = {
    'agent.task': 'Task', 'agent.team': 'Team', 'agent.workflow': 'Workflow', 'agent.max_calls': 'Calls',
    'title': 'Title', 'name': 'Name', 'who': 'For', 'start': 'Start', 'zone': 'Time zone',
    'minutes': 'Minutes', 'repeat': 'Repeat', 'every': 'Every', 'until': 'Until',
    'remind': 'Minutes before', 'notes': 'Notes', 'project_id': 'Project', 'conversation_id': 'Chat',
    'done': 'Done', 'due': 'Due', 'before_id': 'Before', 'place': 'Position',
    'kind': 'Type', 'status': 'Status', 'summary': 'Summary', 'icon': 'Icon',
}


def _work_value(key, value):
    if value is None or value == '':
        return 'the end' if key == 'before_id' else 'nothing'
    if type(value) is bool:
        return 'yes' if value else 'no'
    if key == 'who':
        return 'you' if value == 'person' else 'an agent'
    return _text(value, middle=True) or 'nothing'


def _work_facts(detail):
    changes = detail.get('changes') or {}
    facts, extra = [], []
    for key, label in _WORK_LABELS.items():
        if key not in changes:
            continue
        old, new = changes[key]
        pair = (label, _work_value(key, new), _work_value(key, old) if old != new else None)
        (facts if key.startswith('agent.') else extra).append(pair)
    summary = ('Change', _text(_required(detail['summary']), middle=True), None)
    if len(extra) > 5 - len(facts):
        extra.insert(0, summary)
    else:
        facts.append(summary)

    def shorten(value, limit):
        if limit >= 30 or len(value) <= limit:
            return _text(value, limit, middle=True)
        # A tightly packed detail may have less room than the full marker.
        return value[:(limit - 1) // 2] + '…' + value[-(limit // 2):]

    def show(new, old, limit):
        if old is None:
            return shorten(new, limit)
        # Shorten each side separately so the change itself stays visible.
        size = limit - len(' (was: )')
        left = max(size // 2, size - len(old))
        right = max(size // 2, size - len(new))
        return f'{shorten(new, left)} (was: {shorten(old, right)})'

    # Keep the card's six-fact limit. Share remaining space among all labels,
    # grouping only secondary details and never truncating an entire group.
    for label, new, old in facts:
        yield label, show(new, old, 300)
    slots = 6 - len(facts)
    while extra:
        n = (len(extra) + slots - 1) // slots
        group, extra = extra[:n], extra[n:]
        slots -= 1
        if n == 1:
            label, new, old = group[0]
            yield label, show(new, old, 300)
        else:
            yield 'Details', ' · '.join(f'{label}: {show(new, old, 300 // n - len(label) - 5)}'
                                        for label, new, old in group)


def _approval(data, detail):
    action = data.get('action_type', data.get('action'))
    if action == 'work_change':
        subject = {'calendar':'calendar','app':'Library','task':'tasks','project':'board'}[detail['kind']]
        return _card('Change your '+subject+'?', ('low', 'You can undo recent changes.'),
                     *_work_facts(detail), raw=True)
    if action == 'look_change':
        return _card('Change how Bob looks?', ('low', 'You can undo this at any time.'),
                     ('Changes', _look_changes(detail)))
    if action == 'task_approval':
        if detail.get('command'):
            return _command(detail)
        task = _required(detail.get('task'))
        # This is the original user request, sometimes just its first 200
        # characters. It cannot establish that an operation is safe.
        if len(task) == 200:
            task += SHORT
        if task.startswith('[') and ']\n' in task:  # Discord room context is not part of the task.
            task = task.partition(']\n')[2]
        if task.lstrip().startswith('{'):
            task = None
        assessment = UNKNOWN
        if task and task_requires_approval(task):
            assessment = ('risky', 'The request may send information, spend money or change files.')
        return _card('Allow this task to continue?', assessment, ('Request', task))
    if action == 'shell_dangerous':
        return _command(detail)
    if action in ('email_send', 'email_reply'):
        return _card('Send an email?' if action == 'email_send' else 'Send an email reply?', OUTSIDE,
                     ('To', detail.get('to')), ('Subject', detail.get('subject')))
    if action in ('form_submit', 'post', 'publish'):
        return _card({'form_submit': 'Submit a form?', 'post': 'Post this message?',
                      'publish': 'Publish this work?'}[action], OUTSIDE, ('Destination', detail.get('url')))
    if action in ('purchase', 'budget_raise', 'budgets.set'):
        return _card('Place an order?' if action == 'purchase' else 'Change the spending limit?', MONEY,
                     ('Amount', detail.get('amount', detail.get('budget'))), ('Currency', detail.get('currency')))
    if action in ('cc_edit', 'file_delete'):
        paths = detail.get('file_paths') or detail.get('files') or [detail.get('file_path') or detail.get('path')]
        if not isinstance(paths, list):
            raise ValueError
        return _card('Apply the proposed code changes?' if action == 'cc_edit' else 'Delete these files?',
                     CHANGE if action == 'cc_edit' else DELETE, ('Files', ', '.join(paths)))
    if action == 'merge_to_main':
        return _card('Merge changes into the main branch?', CHANGE, ('Branch', detail.get('branch')))
    if action == 'worker_scope_review':
        return _card('Review work that may be outside the agreed scope.', UNKNOWN,
                     ('Task number', detail['subtask_idx'] + 1))
    if action == 'forest_experiment':
        return _card('Run a research experiment?', MONEY if detail.get('est_cost') else CHANGE,
                     ('Estimated cost in dollars', detail.get('est_cost')))
    if action == 'forest_archive':
        return _card('Archive this research project?', ('risky', 'This stops ongoing research for this project.'),
                     ('Active checks to stop', len(detail.get('stop_observers', []))))
    if action == 'forest_fork':
        if not isinstance(detail['node_ids'], list):
            raise ValueError
        return _card('Start a separate research project?', ('low', 'This keeps the original research intact.'),
                     ('Research items', len(detail['node_ids'])))
    if action == 'forest_crystallize':
        return _card('Save research results for reuse?', CHANGE, ('Documents', detail.get('doc_count')))
    return _card('Review this request.')


def _builder(data, detail):
    payload = data.get('payload', data)
    args = {**detail, **payload.get('args', {})}
    op = payload.get('operation') or args.get('operation')
    if not op:  # Older channel events contain the structured detail only.
        if args.get('domain'):
            op = 'network_request'
        elif 'command' in args:
            op = 'shell_run'
        elif args.get('action') in ('create', 'mount'):
            op = 'workspace_' + args['action']
    if op == 'shell_run':
        # The event projection has the command, folder and network flag.
        # Keep this identical across all reads, including stored approvals.
        card = _command({k: args.get(k) for k in ('command', 'cwd', 'network')})
        if detail.get('copy_warning'):
            card['facts'].append({'label':'Going back', 'value':_text(detail['copy_warning'])})
        if detail.get('no_backup'):
            card['facts'].append({'label':'Going back', 'value':detail.get('version_notice') or 'There is no way back for this one.'})
        return card
    if op == 'network_request':
        title, assessment = 'Allow network access?', NETWORK
        if args.get('command'):
            part, risk = _command_summary(args['command'])
            if _PRIORITY[risk] > _PRIORITY[NETWORK]:
                title, assessment = part, risk
        return _card(title, assessment, ('Host', args.get('domain')),
                     ('Method', args.get('method')), ('Command', args.get('command')))
    if op in ('workspace_create', 'workspace_mount'):
        return _card('Create a new workspace?' if op == 'workspace_create' else 'Switch workspaces?',
                     ('low', 'Existing files are kept and new changes need approval.'),
                     ('Workspace', _required(args.get('name') or args.get('root_label'))))
    if op == 'checkpoint_restore':
        summary = detail.get('restore', {})
        from core.builder.display import restore_lines
        facts = [('Files', line) for line in restore_lines(summary)]
        return _card('Restore a previous version of the workspace?', CHANGE, *facts)
    if op in ('fs_write', 'fs_edit', 'fs_delete'):
        from core.builder.display import file_size
        diff = args.get('diff', '').splitlines()
        added = sum(line.startswith('+') and not line.startswith('+++') for line in diff)
        removed = sum(line.startswith('-') and not line.startswith('---') for line in diff)
        return _card({'fs_write': 'Write a file?', 'fs_edit': 'Edit a file?', 'fs_delete': 'Delete a file?'}[op],
                     DELETE if op == 'fs_delete' else CHANGE, ('File', _required(args.get('path'))),
                     ('Size', file_size(args['size']) if op=='fs_delete' and 'size' in args else None),
                     ('Going back', detail.get('copy_warning')),
                     ('Lines added', added or None), ('Lines removed', removed or None))
    return _card('Review this workspace request.')


_PC_OPERATIONS = {
    'pc.info': ('Read your PC’s hardware information?', READ),
    'pc.run': ('Run a command on your PC?', UNKNOWN),
    'pc.local': ('Manage a local model on your PC?', UNKNOWN),
    'pc.read': ('Read a file on your PC?', READ), 'pc.list': ('List files on your PC?', READ),
    'pc.search': ('Search files on your PC?', READ), 'pc.write': ('Write a file on your PC?', CHANGE),
    'pc.edit': ('Edit a file on your PC?', CHANGE), 'pc.open': ('Open a file or link on your PC?', UNKNOWN),
}


def _pc(data):
    op = data.get('operation')
    args = data.get('args', data)
    if args is None:
        # Oversized requests are deliberately omitted from the phone feed.
        title, risk = _PC_OPERATIONS[op]
        return _card(title, UNKNOWN if risk == READ else risk, raw=False)
    if not isinstance(args, dict):
        raise ValueError
    if op in ('pc.mode', 'pc.mode.set') or not op and 'mode' in args:
        mode = args['mode'].lower()
        if mode == 'off':
            return _card('Turn off PC access?', ('low', 'This removes the agent’s access to your PC.'))
        if mode not in ('auto', 'yolo', 'suggest', 'approve'):
            raise ValueError
        return _card(f'Switch PC access to {mode.title()}?', ACCESS if mode in ('auto', 'yolo') else
                     ('low', 'The agent must ask before making changes.'), ('Folder', args.get('folder')))
    if op == 'pc.run':
        argv = args.get('argv')
        if argv is None:
            return _command(args)
        if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
            raise ValueError
        flags = {'cmd': (['/c'],), 'powershell': (['-command'], ['-c'], ['-noprofile', '-command'], ['-noprofile', '-c'])}
        if [a.lower() for a in argv[:-1]] in flags.get(args.get('shell'), ()):
            return _command({**args, 'command': argv[-1]})
        return _card(*_PC_OPERATIONS[op], ('Shell', args.get('shell')),
                     ('Arguments', shlex.join(argv)), ('Folder', args.get('cwd')))
    if op == 'pc.info':
        return _card(*_PC_OPERATIONS[op])
    if op == 'pc.local':
        action = args['action']
        title, assessment = {
            'status': ('Check local model status?', READ),
            'start': ('Start a local model?', ('low', 'This starts a model on your PC.')),
            'stop': ('Stop a local model?', ('risky', 'This can interrupt work in progress.')),
            'test': ('Test a local model?', ('low', 'This runs a test on your PC.')),
            'bench': ('Measure local model speed?', ('low', 'This runs a speed test on your PC.')),
            'install': ('Install local model software?', INSTALL),
            'link': ('Connect a local model plugin?', INSTALL) if args.get('plugin') else ('List local models?', READ),
        }[action]
        return _card(title, assessment, ('Engine', args.get('engine')), ('Model', args.get('model')),
                     ('Version', args.get('flavour')), ('Plugin', args.get('plugin')), ('Test', args.get('bench')))
    title, assessment = _PC_OPERATIONS[op]
    path = _required(args.get('path'))
    if op == 'pc.search':
        _required(args.get('pattern'))
    if op == 'pc.open' and re.match(r'https?://', path, re.I):
        assessment = NETWORK
    if path.startswith(('\\\\', '//')):
        assessment = NETWORK
    if any(_sensitive(args.get(k)) for k in ('path', 'pattern', 'glob')):
        assessment = CREDENTIAL
    size = args.get('size_bytes')
    if op == 'pc.write' and isinstance(args.get('content'), str):
        size = len(args['content'].encode())
    return _card(title, assessment, ('Folder' if op in ('pc.list', 'pc.search') else 'Path', path),
                 ('Search for', args.get('pattern')), ('Files', args.get('glob')),
                 ('Replace', args.get('old')), ('With', args.get('new')), ('Bytes', size),
                 ('Matches', 'Every match' if args.get('replace_all') else None))


def _job(data):
    files = data.get('files') or data.get('changes', {}).get('files')
    if not isinstance(files, list) or not files:
        raise ValueError
    labels = {'create': 'Create', 'delete': 'Delete', 'replace': 'Replace'}
    changes = [(labels[f['operation']], _required(f['path'])) for f in files]
    assessment = ('low', 'The proposal only adds new files.')
    if any(label != 'Create' for label, _ in changes):
        assessment = ('risky', 'The proposal deletes or replaces existing files.')
    if any(_sensitive(path) for _, path in changes):
        assessment = CREDENTIAL
    if len(changes) > 6:
        changes = changes[:5] + [('Other changes', f'{len(changes)-5} more files in the full proposal')]
    return _card('Approve these proposed file changes?', assessment, *changes)


_RUN_TITLES = {
    'accepted': 'The work was accepted.', 'queued': 'The work is queued.',
    'running': 'Work is in progress.', 'recovering': 'Bob is trying to recover the work.',
    'needs_you': 'The run needs your input.', 'paused': 'The run is paused.',
    'unknown': 'Bob could not confirm the outcome.', 'blocked': 'The run is blocked.',
    'completed': 'The run finished.', 'failed': 'The run failed.', 'stopped': 'The run stopped.',
    'cancelled': 'The run was cancelled.', 'expired': 'The time for this run ran out.',
}
_REASONS = {
    'worker_outcome_unknown': 'The worker stopped responding.',
    'owner_stopped': 'You stopped the run.', 'owner_rejected': 'You declined the request.',
    'unit_blocked': 'A planned step could not finish.', 'test_failed': 'Tests failed.',
    'check_failed': 'A check failed.', 'budget_exhausted': 'The run used its budget.',
    'wall_time_expired': 'The run reached its time limit.',
    'owner_ceiling': 'The run reached the limit you set.',
    'policy_narrowed': 'Permissions changed during the run.',
    'unknown_provider_result': 'Bob could not confirm the model’s response.',
    'guided_retry_failed': 'The retry with guidance failed.',
    'effect_unknown': 'Bob could not confirm whether the action took effect.',
    'effect_applied': 'The action took effect before the failure.',
    'failure_episode_exhausted': 'There are no retries left.',
    'invalid_audit': 'Bob could not use the review result.',
    'second_eye_unavailable': 'A second reviewer was unavailable.',
    'audit_requested_pause': 'The reviewer asked to pause.',
}


def _reason(value):
    if isinstance(value, str):
        from core.backends.provider_failure import SENTENCES, stop_code
        if code := stop_code(value):
            return SENTENCES[code]
        return _REASONS.get(value, value.replace('_', ' '))


def gate_facts(stages):
    from core.builder.versions import label, listed
    groups = {'replace': 'Changed', 'create': 'Added', 'delete': 'Deleted'}
    return {title: listed(names) for op,title in groups.items()
            if (names := list(dict.fromkeys(label(f['path']) for s in stages
                    for f in s.get('changed_files', []) if f['operation'] == op)))}


def _describe(kind, data, detail):
    if kind == 'approval':
        return _approval(data, detail)
    if kind == 'builder':
        return _builder(data, detail)
    if kind == 'pc':
        return _pc(data)
    if kind == 'question':
        if data.get('choices') is not None and not isinstance(data['choices'], list):
            raise ValueError
        return _card('Bob has a question for you.', ('low', 'This asks for your answer.'),
                     ('Choices', len(data['choices']) if data.get('choices') else None))
    if kind == 'gate':
        changes = data.get('file_changes') or {}
        return _card(data.get('prompt') or 'Let the workflow continue?', ('risky', 'Check the work before you decide.'),
                     *((key, changes.get(key)) for key in ('Changed','Added','Deleted')))
    if kind == 'proposal':
        coverage = data['coverage']
        budget = coverage.get('budget') or {}
        workspace = coverage.get('workspace') or {}
        if isinstance(workspace, dict):
            workspace = workspace.get('path_label') or workspace.get('path')
        return _card('Start this workflow?', ('risky', 'This can use paid model calls and change workspace files.'),
                     ('Name', coverage['definition'].get('name')),
                     ('Steps', len(coverage['definition']['stages'])), ('Workspace', workspace),
                     ('Permission', {'auto': 'Work without asking in this workspace',
                                     'approve': 'Ask before changes'}.get(coverage.get('run_mode'))),
                     ('Model calls', budget.get('calls', budget.get('start_calls'))),
                     ('Time limit in seconds', budget.get('active_seconds')),
                     ('Checks in seconds', budget.get('job_seconds')))
    if kind in ('job', 'publish'):
        result = _job(data)
        if kind == 'publish':
            result['title'] = 'Publish these checked files?'
        return result
    if kind == 'grant':
        request = (data.get('coverage') or {}).get('request') or {}
        budget = request.get('budget') or {}
        return _card('Allow this work?', MONEY,
                     ('Scope', 'Matching tasks in this project' if data.get('coverage_kind') == 'project' else 'This task'),
                     ('Task', request.get('task')),
                     ('Starting calls', budget.get('start_calls')),
                     ('Call limit', data.get('call_ceiling')),
                     ('Time limit in seconds', data.get('job_seconds_ceiling')),
                     ('Ends', data.get('expires_at')))
    if kind == 'flag':
        return _card('Review a problem with this run.', ('risky', 'Check what happened before retrying the work.'),
                     ('Problem', _reason(data.get('cause'))))
    if kind == 'run':
        status = data['status']
        assessment = ('low', 'This status update does not authorize any work.')
        if status in ('paused', 'failed', 'blocked', 'recovering', 'needs_you', 'unknown'):
            assessment = ('risky', 'Check what happened before continuing the work.')
        waits = data.get('needs_you')
        return _card(_RUN_TITLES[status], assessment, ('Name', data.get('name')), ('Reason', _reason(data.get('reason'))),
                     ('Pending requests', len(waits) if waits else None))
    return _card('Review this request.')


def describe(kind: str, data: dict) -> dict:
    """Project trusted operation fields first. Free-form agent prose is separate."""
    try:
        if not isinstance(data, dict) or not data or not isinstance(kind, str):
            raise ValueError
        detail = data.get('details', data.get('detail', data))
        card = _describe(kind, data, detail)
        says = data.get('says') or data.get('summary')
        look_change = kind == 'approval' and data.get('action_type', data.get('action')) in ('look_change','work_change')
        if look_change:
            says = detail.get('note')
        elif kind == 'approval':
            says = detail.get('summary') or detail.get('rationale') or says
        elif kind == 'question':
            says = data.get('question') or says
            _required(says)
        elif kind == 'gate':
            says = data.get('prompt') or says
        elif kind == 'builder':
            says = detail.get('summary') or says
        if (isinstance(says, str) and says.strip() and
                (look_change or kind in ('question', 'gate', 'run') or not says.lstrip().startswith(('{', '[')))):
            if kind == 'approval' and data.get('action_type') == 'cc_edit' and len(says) == 280:
                says += SHORT  # The producer stores at most 280 characters.
            card['says'] = _text(says, 4000, multiline=True)
        return card
    except Exception:
        # An unreadable row must never hide the rest of the owner's queue.
        return _card('Review this request.', raw=bool(type(data) is dict and data))
