"""Server-owned Builder decisions and bounded, versioned session scopes."""
import os
import re
import shlex
import time

MODES = frozenset({'suggest', 'approve', 'auto', 'yolo'})
KINDS = frozenset({'write', 'edit', 'command', 'network', 'workspace'})
YOLO_NOTICE = ('May delete or overwrite workspace files, run arbitrary code, download '
               'packages, use network and spend model calls; mistakes are possible.')


def workspace_path(path, *, empty=False):
    from core.portal_resources import relative_parts, ResourceError
    try:
        relative_parts(path, empty=empty)
        return True
    except ResourceError:
        return False


def file_path(path):
    from .files import file_parts
    from core.execution.models import ExecutionError
    from core.portal_resources import ResourceError
    try:
        file_parts(path)
        return True
    except (ResourceError, ExecutionError):
        return False


def command_segments(command):
    """Deliberately incomplete shell grammar. None means exact approval only.

    Quoted punctuation may conservatively fail parsing, but never confers scope.
    No shell interpretation or subprocess is used for policy decisions.
    """
    if (not isinstance(command, str) or not command.strip() or
            any(c in command for c in '`$\\\x00\r(){}#') or '<<' in command):
        return None
    lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|<>')
    lexer.whitespace = ' \t'
    lexer.commenters = ''
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    segments, words, writes = [], [], False
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in {';', '&&', '||', '|', '\n'}:
            if not words:
                if token == '\n':
                    i += 1
                    continue
                return None
            segments.append((words, writes))
            words, writes = [], False
        elif token in {'>', '>>', '<', '>&', '<&'}:
            if words and words[-1].isdigit():
                words.pop()
            i += 1
            if i >= len(tokens):
                return None
            target = tokens[i]
            if token in {'>&', '<&'}:
                if target not in {'0', '1', '2'}:
                    return None
            elif target != '/dev/null' and (any(c in target for c in ';&|<>\n') or not workspace_path(target)):
                return None
            writes |= token in {'>', '>>'}
        elif any(c in token for c in '\n;&|<>'):
            return None
        else:
            operand = token.split('=', 1)[-1] if '=' in token else token
            if operand != '.' and (operand.startswith(('/', '~')) or
                    '..' in operand.split('/') or
                    ('/' in operand or operand.startswith('.')) and
                    not workspace_path(operand.removeprefix('./'))):
                return None
            words.append(token)
        i += 1
    if words:
        segments.append((words, writes))
    elif tokens and next((t for t in reversed(tokens) if t != '\n'), ';') in {'&&', '||', '|'}:
        return None
    if not segments:
        return None
    forbidden = {'eval', 'exec', 'source', 'sh', 'bash', 'dash', 'zsh', 'env', 'command', 'xargs',
                 'if', 'then', 'else', 'elif', 'fi', 'for', 'while', 'until', 'do', 'done',
                 'case', 'esac', 'in', 'function', 'time', 'coproc', 'select', 'cd', 'export',
                 'unset', 'set', 'trap', 'alias', 'unalias', 'readonly', 'return', 'break',
                 'continue', 'wait', 'bg', 'fg', 'kill', 'ulimit', 'umask', 'read'}
    if any(not re.fullmatch(r'[A-Za-z0-9_-]+', w[0]) or w[0] in forbidden for w, _ in segments):
        return None
    return segments


def program(words):
    if words[0] in {'git', 'npm', 'pnpm', 'yarn'}:
        if len(words) < 2 or words[1].startswith('-'):
            return None
        if words[1] == 'run':
            return words[:3] if len(words) > 2 and not words[2].startswith('-') else None
        return words[:2]
    if words[0] in {'python', 'python3'} and words[1:2] == ['-m']:
        return words[:3] if len(words) > 2 and not words[2].startswith('-') else None
    return words[:1]


def read_only_command(command):
    segments = command_segments(command)
    if not segments:
        return False
    options = {
        'pwd': {'-L', '-P'}, 'ls': {'--all', '--long', '--human-readable'},
        'cat': {'-n', '-b', '-s', '-A'}, 'head': {'-n', '-c'}, 'tail': {'-n', '-c'},
        'wc': {'-l', '-w', '-c', '-m', '-L'}, 'echo': {'-n', '-e', '-E'},
        'grep': {'-n', '-r', '-R', '-i', '-l', '-v', '-E', '-F', '-e', '-q', '-c', '-w'},
        'rg': {'-n', '-i', '-l', '-v', '-e', '-q', '-c', '-w', '--files', '--glob', '-g', '--fixed-strings'},
        'find': {'-name', '-iname', '-path', '-type', '-maxdepth', '-mindepth', '-print', '-print0', '-size', '-mtime', '-o', '-a', '-not'},
        'stat': {'-c', '--format', '-f'}, 'file': {'-b', '-i', '--mime', '--mime-type'},
        'diff': {'-u', '-r', '-q', '-s', '-w', '-b', '--stat'},
    }
    for words, writes in segments:
        if writes:
            return False
        name, args = words[0], words[1:]
        if name == 'git':
            if args[:1] not in (['status'], ['log'], ['diff'], ['show']):
                return False
            args = args[1:]
            allowed = {'--short', '--stat', '--name-only', '--cached', '--no-ext-diff', '--no-textconv', '--oneline', '--all', '--patch', '-p'}
        elif name in options:
            allowed = options[name]
        else:
            return False
        for arg in args:
            if name == 'echo' or not arg.startswith('-') or arg == '--' or arg in allowed:
                continue
            if name == 'ls' and re.fullmatch(r'-[alhnrtSdF]+', arg):
                continue
            if name in {'head', 'tail', 'git'} and re.fullmatch(r'-[0-9]+', arg):
                continue
            return False
    return True


def checked(words):
    """The program that really runs: "python -m pytest -q" and "uv run pytest" are both pytest. "make test" is not "make"."""
    for start in (['python','-m'],['python3','-m'],['uv','run'],['npm','exec'],['npx'],['uvx']):
        if words[:len(start)] == start and words[len(start):] and not words[len(start)].startswith('-'):
            words = words[len(start):]
            break
    return words if words[0] in {'python','python3','node','make','uv','npx','uvx','cargo','go','deno','bun'} else program(words)


def check_key(command):
    """The same check, run again: "cd app && npm test" and "npm test | tail" are both npm test. None: only a look."""
    if read_only_command(command):
        return None
    segments = command_segments(re.sub(r'^\s*cd\s+[\w./-]+\s*&&', '', command)) or []
    programs = [checked(words) for words, _ in segments]
    if not programs or not all(programs):
        return command
    return ' '.join(' '.join(p) for p in programs if p[0] not in {'cat','echo','grep','head','rg','tail','tee'}) or command


# Settings of a repository that name no program and no other place. Everything else is asked about.
PLAIN_GIT = re.compile(r"""core\.(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|precomposeunicode|symlinks
    |autocrlf|safecrlf|eol|quotepath|abbrev|compression|whitespace|untrackedcache|preloadindex|longpaths|hookspath|fsmonitor)
    |remote\.(url|pushurl|fetch|tagopt|prune) | (branch|user|author|committer|init|color|advice|pull|push|status)\.[a-z0-9-]+""", re.X)


GIT_ASKS = 'The settings of this repository can start a program; only this exact command is covered.'


def git_reason(root, cwd, *, hooks=False):
    """Why a look with git is no mere look here, or None. A repository may name programs that git then starts.

    `hooks`: also those that git starts by itself, for example at a commit. For a look they are switched off."""
    from pathlib import Path
    place = Path(root, cwd)
    while not os.path.lexists(place / '.git') and place != Path(root):
        place = place.parent
    git = place / '.git'
    if not os.path.lexists(git):
        return None
    if git.is_symlink() or not git.is_dir() or os.path.lexists(place / '.gitmodules') or (git / 'config').is_symlink():
        return GIT_ASKS
    try:
        if hooks and os.path.lexists(git / 'hooks') and any(not name.endswith('.sample') for name in os.listdir(git / 'hooks')):
            return GIT_ASKS
        with open(git / 'config', encoding='utf-8') as file:
            text = file.read(65536)
    except (OSError, ValueError):
        return GIT_ASKS
    section = ''
    for line in text.split('\n') if len(text) < 65536 else ['?']:
        line = line.strip()
        if header := re.match(r'\[([A-Za-z0-9-]+)(?:[ \t]+"(?:[^"\\]|\\.)*")?\]\s*', line):
            section, line = header[1].lower(), line[header.end():]
        if not line or line[0] in '#;':
            continue
        name = re.match(r'([A-Za-z][A-Za-z0-9-]*)\s*(?:=|$)', line)
        if not name or line.endswith('\\') or not PLAIN_GIT.fullmatch(f'{section}.{name[1].lower()}') or (
                hooks and (section, name[1].lower()) == ('core', 'hookspath')):
            return GIT_ASKS
    return None


# What makes commits, branches or stored work unreachable, or writes the history anew.
LOSES_HISTORY = re.compile(r"""\bgit\b(?:\s+-{1,2}[\w-]+(?:[= ][^\s;|&-][^\s;|&]*)?)*?\s+(?:
    reset\b[^;|&\n]*\s--(?:hard|merge|keep)\b | (?:branch|tag)\b[^;|&\n]*\s(?:-[a-zA-Z]*[dD]\b|--delete\b) | branch\b[^;|&\n]*\s(?:-f\b|--force\b)
    | reflog\s+(?:expire|delete)\b | gc\b[^;|&\n]*--prune | prune\b | filter-(?:branch|repo)\b | update-ref\b | symbolic-ref\b | replace\b
    | stash\s+(?:drop|clear)\b | rebase\b | commit\b[^;|&\n]*--amend\b | worktree\s+(?:remove|prune)\b
    | checkout\b[^;|&\n]*\s(?:-B\b|--orphan\b) | switch\b[^;|&\n]*\s-C\b
    | push\b[^;|&\n]*\s(?:-[a-zA-Z]*[fd]\b|--force|--delete|--mirror|--prune|\+))""", re.X)
NEEDS_INTERNET = re.compile(r"""\b(?:npm|pnpm|yarn|bun)\s+(?:-\S+\s+)*(?:i|install|ci|add|update|upgrade|create|publish|audit|outdated)\b
    | \bpip3?\s+(?:-\S+\s+)*(?:install|download)\b | \buv\s+(?:pip\s+install|add|sync|lock)\b
    | \bgit\b[^;|&\n]*?\s(?:clone|fetch|pull|push|ls-remote|submodule\s+(?:add|update))\b
    | \b(?:curl|wget)\b[^;|&\n]*\bhttps?://(?!localhost\b|127\.|0\.0\.0\.0|\[)""", re.X)
USES_GIT = re.compile(r'(?<![\w./-])git(?![\w./-])|(?<![\w-])\.git(?![\w.-])')
OUTSIDE = re.compile(r"""(?:^|(?<=[\s'"=(`:,;|&<>{]))(?:(?P<home>~(?=\s*(?:$|[;|&\n])|/)|~\w[\w-]*|\$\{?HOME\b)
    |(?P<whole>/[\w.+-]+[^\s'"`;|&<>(){},:]*)|(?P<up>(?:[\w.-]+/)*\.\.(?![\w.])(?:/[^\s'"`;|&<>(){},]*)?))""", re.X)
ALL_FILES = re.compile(r'\b(?:cd|chmod|chown|cp|du|find|grep|ls|mv|rg|rm|tar|tree)\b[^;|&\n]*\s/(?=$|[\s;|&])')
SHARED = {'bin', 'dev', 'lib', 'lib64', 'proc', 'sbin', 'tmp', 'usr'}  # Programs, and places that end with the command.


def reaches_out(root, cwd, text):
    """Whether a command names a place outside the project. Only the text is read; the worker holds the command inside anyway."""
    root = os.path.realpath(root)
    inside = lambda place: place == root or place.startswith(root + os.sep)
    if ALL_FILES.search(text) or not inside(os.path.realpath(os.path.join(root, cwd))):
        return True
    for found in OUTSIDE.finditer(text):
        if found['home']:
            return True
        place = os.path.normpath(os.path.join(root, cwd, found['whole'] or found['up']))
        if found['up'] and not inside(place):
            return True
        if found['whole'] and not inside(place):
            top = place.split('/')[1]
            if top not in SHARED and os.path.lexists('/' + top):
                return True
    try:
        words = shlex.split(text.replace('\n', ' '))
    except ValueError:
        words = text.split()
    for word in {part for word in words[:2000] for part in (word, word.rpartition('=')[2])}:
        if word and word[0] not in '-/' and len(word) < 1000 and '\0' not in word:
            place = os.path.join(root, cwd, word)
            if os.path.lexists(place) and not inside(os.path.realpath(place)):
                return True  # A link that leads out.
    return False


# Keys by the name a program gives them. A version keeps them like other files, so this is only about looking inside.
KEY_FILES = frozenset({'id_rsa', 'id_ed25519', 'id_ecdsa', 'id_dsa', 'credentials.json'})


def names_secret(root, cwd, text):
    """Whether a command names a file with secrets that is there. The tools for files do not open those either."""
    from glob import escape, iglob
    from core.execution.workspaces import CREDENTIAL_NAMES
    text = re.sub(r'\b(?:echo|printf)\b[^;|&\n$`>]*', '', text)  # ".env" as words, for example for .gitignore.
    secret = lambda name: (name in CREDENTIAL_NAMES or name in KEY_FILES or name.startswith('.env') or name.endswith(
        ('.pem', '.key', '.env', '.p12', '.pfx'))) and not name.endswith(('.example', '.sample', '.template', '.dist'))
    for word in set(re.findall(r"""[^\s'"`;|&<>(){}=,:@$]+""", text)[:2000]):
        name = word.rpartition('/')[2].casefold()
        # A pattern counts by what it finds: ".e*" is .env. Only one that asks for a hidden name or an ending of keys is looked up.
        pattern = re.match(r'\.[^*?[]*[*?[]', name) or re.search(r'[*?\]][a-z0-9._-]*(?:pem|key|env|p12|pfx|rsa|ed25519)$', name) or re.match(r'(?:id_|cred)[a-z_]*[*?[]', name)
        if (pattern or secret(name)) and len(word) < 1000 and '\0' not in word:
            if any(os.path.isfile(place) and secret(os.path.basename(place).casefold()) for folder in {cwd, ''}
                   for place in iglob(os.path.join(escape(os.path.join(root, folder)), word))):
                return True
    return False


MESSAGE = re.compile(r"""(?<=\s)(-[aqsv]*m|--message)(?:\s+|=)?(?:'[^']*'|"[^"$`\\]*")""")
IDENTITY = re.compile(r"""(?<=\bgit)((?:\s+-c\s+user\.(?:name|email)=(?:'[^']*'|"[^"$`\\]*"|[\w.@+-]+))+)(?=\s)""")


def plain_commit(root, detail):
    """Only `git add` and an ordinary `git commit`, with looks in between. One Yes counts for all of these in a reply."""
    command = detail.get('command')
    if not isinstance(command, str) or len(command) > 16384 or detail.get('network') or auto_asks(root, detail):
        return False
    segments, found = command_segments(MESSAGE.sub(r'\1 text', IDENTITY.sub('', command))), False
    for words, writes in segments or [(['?'], False)]:
        options = [w for w in words[2:] if w.startswith('-')]
        if words[:2] == ['git', 'add']:
            if any(w not in {'-A', '--all', '-u', '--update', '-v', '--verbose', '--'} for w in options):
                return False
        elif words[:2] == ['git', 'commit']:
            if any(w not in {'--all', '--message', '--quiet', '--verbose', '--signoff', '--allow-empty', '--'} and not re.fullmatch('-[aqsvm]+|--message=.*', w, re.S) for w in options):
                return False
        elif writes or not read_only_command(shlex.join(words)):
            return False
        else:
            continue
        if writes:
            return False
        found = True
    return found


def auto_asks(root, detail):
    """Why a command asks in Auto that no rule above lets through, or None: then it runs, without internet.

    A command runs in the isolated worker, which holds it to the project, and Undo takes back what it
    changed. A card stays for what Undo is no answer to."""
    from .versions import as_read, destructive_operands
    command, cwd = detail['command'], detail.get('cwd', '')
    text = as_read(command)
    if len(text) > 16384:
        return 'This command is very long.'  # What it writes into files does not count here.
    first = re.match(r'\s*cd\s+([\w./-]+)\s*(?:&&|;|\n)', text)
    place = os.path.normpath(os.path.join(cwd, first[1])) if first else cwd  # Where the rest of the command runs.
    if not workspace_path(cwd, empty=True) or reaches_out(root, place, text):
        return 'This command reaches outside the project.'
    try:
        operands = list(destructive_operands(text))
    except ValueError:
        operands = []
    whole = [os.path.normpath(os.path.join(cwd, folder or '', name)) for folder, name, _ in operands if name is not None]
    if LOSES_HISTORY.search(text) or any(p == '.' and os.path.lexists(os.path.join(root, '.git')) or '.git' in p.split('/') for p in whole):
        return 'This command can throw Git history away.'
    if names_secret(root, place, text):
        return 'This command uses a file with secrets.'
    if USES_GIT.search(text) and git_reason(root, place, hooks=True):
        return 'The settings of this repository can start a program.'
    if NEEDS_INTERNET.search(text) and not re.search(r'--(?:offline|no-index)\b', text):
        return 'This command needs the internet.'
    return None


def safe_command(command):
    # Preserve the existing auto test-runner safe set. All execution still
    # requires the isolated worker, including commands classified read-only.
    if read_only_command(command):
        return True
    segments = command_segments(command)
    if not segments or len(segments) != 1 or segments[0][1]:
        return False
    words = segments[0][0]
    if words[:3] in (['python', '-m', 'pytest'], ['python3', '-m', 'pytest']):
        return all(not w.startswith('-') or w in {'-q', '-v', '-vv', '-x', '--disable-warnings'} for w in words[3:])
    return words == ['npm', 'test']


def allowance_keys(kind, detail):
    from core.execution.models import digest
    context = [detail.get('workspace', ''), detail.get('cwd', ''), bool(detail.get('network'))]
    if kind in {'write', 'edit'} and file_path(detail.get('path')):
        if detail.get('operation') in {'fs_write','fs_edit','fs_move'}:
            return [task_allowance(detail.get('workspace',''))]
        # Delete/restore never inherit a task write grant.
        return [digest(['builder-scope/2', kind, detail.get('operation', kind), context[0]])]
    if kind == 'command' and not detail.get('exact_only_reason'):
        segments = command_segments(detail.get('command'))
        if segments and workspace_path(detail.get('cwd', ''), empty=True):
            programs = [program(words) for words, _ in segments]
            if all(programs):
                return [digest(['builder-scope/2', kind, p, context]) for p in programs]
    return [digest(['builder-exact/2', kind, detail])]


def allowance_key(kind, detail):
    """Compatibility helper for callers approving one simple command."""
    return allowance_keys(kind, detail)[0]


def session_allowed(kind, detail, allowances):
    if detail.get('operation') in {'fs_delete','checkpoint_restore'}:
        return False
    if kind in {'write', 'edit'} and detail.get('operation') != 'checkpoint_restore' and not (
            file_path(detail.get('path')) and (detail.get('operation') != 'fs_move' or file_path(detail.get('to')))):
        return False
    if (kind == 'command' and not detail.get('network') and not detail.get('exact_only_reason')
            and task_check(detail.get('command')) and workspace_path(detail.get('cwd',''),empty=True)
            and task_allowance(detail.get('workspace','')) in allowances):
        return True
    return all(key in allowances for key in allowance_keys(kind, detail))


def task_allowance(workspace):
    from core.execution.models import digest
    return digest(['builder-task/3',workspace,'writes-edits-checks'])


def task_check(command):
    if safe_command(command):
        return True
    segments = command_segments(command)
    if not segments or len(segments)!=1 or segments[0][1]:
        return False
    words = segments[0][0]
    if words[:3] in (['python','-m','unittest'],['python3','-m','unittest']):
        return all(not w.startswith('-') or w in {'-v','-q','-s','-p','-t','-f','-b','--failfast'} for w in words[3:])
    if words[:3] in (['python','-m','compileall'],['python3','-m','compileall']):
        return all(not w.startswith('-') or w in {'-q','-f'} for w in words[3:])
    return len(words)==3 and words[:2]==['node','--check'] and workspace_path(words[2])


def decide(mode, kind, detail, session_allowances=(), *, active_workflow=False):
    now = time.time()
    if isinstance(mode, dict):
        mode = 'auto' if mode['mode'] == 'yolo' and (mode.get('expires_at') or 0) <= now else mode['mode']
    if mode not in MODES or kind not in KINDS:
        return 'refuse'
    if mode == 'suggest':
        return 'propose'
    if kind == 'workspace':
        return 'run' if mode == 'yolo' else 'ask'
    if mode == 'yolo' or session_allowed(kind, detail, session_allowances):
        return 'run'
    # Going back would take more than Bob made in that reply. The card names the files.
    if (detail.get('restore') or {}).get('foreign_count') and not active_workflow:
        return 'ask'
    # The owner started this workflow run in auto. A command with no network runs
    # in the worker, which Landlock holds to the run's own workspace, without a card.
    if (active_workflow and mode == 'auto' and kind == 'command'
            and not detail.get('network') and not detail.get('exact_only_reason')):
        return 'run'
    if kind == 'command' and not detail.get('network') and not detail.get('exact_only_reason') and read_only_command(detail.get('command')):
        return 'run'
    if mode == 'auto' and (kind in {'write', 'edit'} or
            kind == 'command' and not detail.get('network') and not detail.get('exact_only_reason') and safe_command(detail.get('command'))):
        return 'run'
    return 'ask'


def command_scope_reason(root, detail, *, workflow_auto=False):
    """Do not inherit broad command approval through a symlink operand or cwd.

    This is conservative admission, not the execution boundary. The existing
    worker still rechecks cwd and enforces Landlock on every shell operation.
    """
    import stat
    from pathlib import Path
    cwd = detail.get('cwd', '')
    if not workspace_path(cwd, empty=True):
        return 'Working directory is outside the workspace scope.'
    command = detail.get('command')
    if workflow_auto:
        # Admission for an owner-started auto run checks where the command starts.
        # What it may touch from there is the worker's Landlock, not this text scan:
        # the scan cannot read a script (a here-document, a pipeline, a substitution)
        # and refused every real check the owner's first run made.
        paths = []
    else:
        segments = command_segments(command)
        if not segments or not all(program(words) for words, _ in segments):
            return 'Shell syntax or paths cannot be safely scoped; only this exact command is covered.'
        lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|<>')
        lexer.whitespace = ' \t'
        lexer.commenters = ''
        paths = [token.split('=', 1)[-1] for token in lexer
                 if token and token[0] not in ';&|<>\n' and token != '/dev/null']
    operands = [cwd] + [str(Path(cwd) / path) for path in paths]
    for operand in operands:
        target = Path(root)
        for part in Path(operand).parts:
            target /= part
            try:
                info = target.lstat()
            except FileNotFoundError:
                break
            except OSError:
                return 'A command path cannot be verified; only this exact command is covered.'
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                return 'A command path is a symlink; only this exact command is covered.'
    if not workflow_auto and read_only_command(command) and any(words[0] == 'git' for words, _ in segments):
        return git_reason(root, cwd)
    return None
