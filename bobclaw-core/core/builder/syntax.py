"""After a change: does the file still read as its language, and which tests belong to it.

A hint for the next step, never a refusal. Only errors that were not there before are named.
It runs in the isolated worker, after the file is written, and has one second.
"""
import ast
from collections import Counter
from html.parser import HTMLParser
import importlib
import json
import os
from pathlib import PurePosixPath
import re
import select
import shutil
import signal
import subprocess
import threading
import time
import warnings

SECONDS = 1.0
NAMED = 3  # errors in one answer
GRAMMARS = {
    **dict.fromkeys(('.js', '.mjs', '.cjs', '.jsx'), ('javascript', 'language')),
    **dict.fromkeys(('.ts', '.mts', '.cts'), ('typescript', 'language_typescript')), '.tsx': ('typescript', 'language_tsx'),
    '.rs': ('rust', 'language'), '.go': ('go', 'language'), '.java': ('java', 'language'),
}
# These hold comments although they end in .json.
LOOSE_JSON = re.compile(r'(?:[tj]sconfig[^/]*|devcontainer|\.?eslintrc|launch|settings|tasks|extensions)\.json$')


def python(text):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            compile(text, 'file', 'exec', ast.PyCF_ONLY_AST, dont_inherit=True)
    except SyntaxError as exc:
        return [(exc.lineno or 1, exc.msg, exc.offset, exc.end_lineno, exc.end_offset)]
    except ValueError as exc:
        return [(1, str(exc))]
    return []


def data(text):
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:
        return [(exc.lineno, exc.msg, exc.colno)]
    return []


def toml(text):
    import tomllib
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        place = re.search(r'line (\d+), column (\d+)', str(exc))
        return [(int(place[1]) if place else text.count('\n') + 1, str(exc).split(' (at ')[0], int(place[2]) if place else None)]
    return []


def yaml(text):
    import yaml as library
    try:
        for _ in library.parse(text, Loader=getattr(library, 'CSafeLoader', library.SafeLoader)):
            pass
    except library.YAMLError as exc:
        mark = getattr(exc, 'problem_mark', None)
        return [(mark.line + 1 if mark else 1, getattr(exc, 'problem', None) or 'not valid YAML', mark.column + 1 if mark else None)]
    return []


def shell(text):
    """The shell reads the script and runs none of it."""
    program = shutil.which('bash', path='/usr/bin:/bin')
    if not program or re.match(r'#!.*\b(?:zsh|fish|ksh|python\d*|node)\b', text):
        return None
    done = subprocess.run([program, '--norc', '--noprofile', '-n'], input=text.encode('utf-8', 'replace'), env={'LC_ALL': 'C'},
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=SECONDS)
    found = re.findall(r'line (\d+): (.+)', done.stderr.decode('utf-8', 'replace')) if done.returncode else []
    return [(int(line), message) for line, message in found[:1]]


def grammar(module, language, text):
    try:
        from tree_sitter import Language, Parser
        parser = Parser(Language(getattr(importlib.import_module('tree_sitter_' + module), language)()))
    except (ImportError, AttributeError, ValueError):
        return None  # No reader for this language here. That is no error of the file.
    raw = text.encode('utf-8', 'replace')
    rows, found, waiting = raw.split(b'\n'), [], [parser.parse(raw).root_node]

    def place(node):
        # The reader counts bytes, a person and an editor count characters.
        (line, start), (last, end) = node.start_point, node.end_point
        return (len(rows[line][:start].decode('utf-8', 'replace')) + 1, last + 1, len(rows[last][:end].decode('utf-8', 'replace')) + 1)
    while waiting and len(found) < 50:
        node = waiting.pop()
        if node.is_missing:
            found.append((node.start_point[0] + 1, f'{node.type} is missing', *place(node)))
        elif node.type == 'ERROR':
            piece = ' '.join(raw[node.start_byte:node.end_byte].decode('utf-8', 'replace').split())
            if piece.startswith('&') and language in ('language', 'language_tsx') and node.parent and node.parent.type.startswith('jsx'):
                continue  # A bare & in the text of a page. The reader is stricter than the language.
            found.append((node.start_point[0] + 1, 'cannot be read: ' + (piece if len(piece) <= 60 else piece[:60] + '...'), *place(node)))
        elif node.has_error:
            waiting.extend(reversed(node.children))
    return found


def brackets(text):
    """For Kotlin, C, C++ and style sheets. Their free readers stumble over good files; an open bracket is still seen."""
    pairs, waiting, line, at = {')': '(', ']': '[', '}': '{'}, [], 1, 0
    for part in re.finditer(r'""".*?"""|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|/\*.*?\*/|//[^\n]*|[()\[\]{}]', text, re.S):
        sign = part[0]
        if len(sign) > 1:
            continue
        line, at = line + text.count('\n', at, part.start()), part.start()
        if sign not in pairs:
            waiting.append((line, sign))
        elif not waiting or waiting.pop()[1] != pairs[sign]:
            return [(line, f"'{sign}' closes nothing")]
    return [(line, f"'{sign}' is never closed") for line, sign in waiting[-1:]]


class Scripts(HTMLParser):
    """The scripts inside a page, each with the number of its first line."""
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.found, self.kind = [], None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        kind = (values.get('type') or 'text/javascript').strip().lower()
        self.kind = None if tag != 'script' or 'src' in values else (
            '.js' if kind in ('module', 'text/javascript', 'application/javascript') else
            '.json' if kind == 'importmap' or kind.endswith('json') else None)

    def handle_data(self, text):
        if self.kind:
            self.found.append((self.kind, self.getpos()[0], text))

    def handle_endtag(self, tag):
        self.kind = None


def page(text):
    scripts = Scripts()
    scripts.feed(text)
    scripts.close()
    if not scripts.found:
        return None
    parts = [(first, errors('x' + kind, script)) for kind, first, script in scripts.found]
    return None if all(found is None for _, found in parts) else [
        (first + row[0] - 1, 'in a script: ' + row[1]) for first, found in parts for row in found or ()]


READERS = {'.py': python, '.pyi': python, '.json': data, '.toml': toml, '.yaml': yaml, '.yml': yaml, '.sh': shell, '.bash': shell,
           '.html': page, '.htm': page, **dict.fromkeys(('.css', '.kt', '.kts', '.c', '.h', '.cc', '.cpp', '.cxx', '.hpp'), brackets)}


def errors(path, text):
    """[(line, message, and when it is known: column, last line, last column)], all counted from 1.

    Empty for a good file, None when nothing here can read this language."""
    end = PurePosixPath(path).suffix.lower()
    if end == '.json' and LOOSE_JSON.search(path):
        return None
    if end in READERS:
        return READERS[end](text)
    return grammar(*GRAMMARS[end], text) if end in GRAMMARS else None


def changed_lines(old, new):
    """First and last line of *new* that differ from *old*, counted from 1."""
    old, new = old.split('\n'), new.split('\n')
    head = next((n for n, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
    tail = next((n for n, (a, b) in enumerate(zip(reversed(old[head:]), reversed(new[head:]))) if a != b),
                min(len(old), len(new)) - head)
    return head + 1, max(head + 1, len(new) - tail)


def around(text, line, more=2):
    rows = text.split('\n')
    return '\n'.join(f'{n}|{rows[n-1].rstrip()[:200]}' for n in range(max(1, line - more), min(len(rows), line + more) + 1))


def new_errors(path, before, after):
    """What the change broke: None when it cannot be told, [] when it broke nothing."""
    now = errors(path, after)
    if now and before is not None and (old := errors(path, before)):
        # The file was broken already. An error counts when it is another one, at a place that changed.
        rows = {True: before.split('\n'), False: after.split('\n')}
        name = lambda row, was: (row[1], rows[was][min(row[0], len(rows[was])) - 1].strip())
        known, (first, last) = Counter(name(row, True) for row in old), changed_lines(before, after)
        fresh = []
        for row in now:
            if known[name(row, False)] > 0:
                known[name(row, False)] -= 1
            elif first <= row[0] <= last:
                fresh.append(row)
        now = fresh
    return now


# ---- the tests of a file --------------------------------------------------------

TEST = re.compile(r'(?:^|/)(?:test_[^/]+|[^/]+_test|[^/]+[.-](?:test|spec)|[^/]*[a-z0-9]Tests?)\.(?:py|[cm]?[jt]sx?|go|rs|java|kts?|c|cc|cpp)$')
CODE = re.compile(r'\.(?:py|[cm]?[jt]sx?|go|rs|java|kts?|c|cc|cpp|h|hpp)$')
SKIPPED = {'node_modules', '__pycache__', 'venv', 'build', 'dist', 'target', 'vendor', 'out', 'coverage'}


def tests_of(root, path, seconds=.4):
    """Tests named after this file first, then tests that import it. At most five."""
    if not CODE.search(path) or TEST.search(path):
        return []
    end, stem = time.monotonic() + seconds, PurePosixPath(path).stem
    if stem in ('__init__', 'index', 'mod', 'main', 'lib'):
        stem = PurePosixPath(path).parent.name or stem
    named, others, looked = [], [], 0
    for folder, folders, files in os.walk(root):
        folders[:] = sorted(f for f in folders if not f.startswith('.') and f.lower() not in SKIPPED)
        inside = os.path.relpath(folder, root).replace(os.sep, '/')
        for name in sorted(files):
            child = name if inside == '.' else f'{inside}/{name}'
            looked += 1
            if TEST.search(child) or re.search(r'(?:^|/)(?:tests?|__tests__)/', child) and CODE.search(child):
                bare = re.sub(r'^test_|(?:_test|[.-](?:test|spec)|Tests?)$', '', PurePosixPath(name).stem)
                (named if bare == stem else others).append(child)
        if looked > 20000 or time.monotonic() > end:
            break
    uses = re.compile(r'^[^\n]*\b(?:import|from|require|use|include)\b[^\n]*\b' + re.escape(stem) + r'\b', re.M)
    for child in others[:400]:
        if len(named) >= 5 or time.monotonic() > end:
            break
        try:
            file = os.path.join(root, child)
            if not os.path.islink(file) and os.path.getsize(file) <= 256 * 1024 and uses.search(
                    open(file, encoding='utf-8', errors='replace').read()):
                named.append(child)
        except OSError:
            continue
    return named[:5]


# ---- the answer -------------------------------------------------------------------

def facts(root, path, before, after):
    """What an edit's answer says beside "it is written"."""
    result = {}
    found = new_errors(path, before, after)
    if found:
        result['new_errors'] = [{'line': line, 'error': message, 'lines': around(after, line)} for line, message, *_ in found[:NAMED]]
        result['note'] = ('The file is written. ' + (f'{len(found)} places' if len(found) > 1 else 'One place')
                          + ' cannot be read as code since this change. Look at it before you go on.')
    elif found is not None and (old := errors(path, after)):
        line, message, *_ = old[0]
        result['old_errors'] = (f'This change broke nothing, but {"an older error is" if len(old) == 1 else f"{len(old)} older errors are"} still in this file. '
                                f'{"It is" if len(old) == 1 else "The first is"} in line {line}: {message}')
    elif found is not None:
        result['syntax'] = 'ok'
    if tests := tests_of(root, path):
        result['tests'] = tests
    return result


def look(work, seconds=SECONDS):
    """work(), or {} when it took too long or broke. A child does it, so that nothing in it can hurt the written file."""
    if os.name != 'posix' or threading.active_count() > 1:  # Only tests: the worker has one thread.
        try:
            return work()
        except Exception:
            return {}
    end, chunks = time.monotonic() + seconds, []
    receive, send = os.pipe()
    child = os.fork()
    if not child:
        try:
            os.close(receive)
            with os.fdopen(send, 'wb') as stream:
                stream.write(json.dumps(work()).encode())
        finally:
            os._exit(0)
    os.close(send)
    try:
        while (left := end - time.monotonic()) > 0 and select.select([receive], [], [], left)[0]:
            if chunk := os.read(receive, 65536):
                chunks.append(chunk)
                continue
            return json.loads(b''.join(chunks))
        return {}
    except ValueError:
        return {}
    finally:
        os.close(receive)
        os.kill(child, signal.SIGKILL)
        os.waitpid(child, 0)
