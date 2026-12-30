"""Marks for errors in a code file that a person looks at in the Workspace.

The file may come from anywhere, so a process of its own reads it: no files, no network, no secrets,
three seconds. The Builder's worker is not used for this. It does one thing at a time, and a long command
would keep the file from opening.
"""
import base64
from collections import OrderedDict
import json
from pathlib import PurePosixPath
import subprocess
import sys
import tempfile

from .syntax import GRAMMARS, READERS, errors

SECONDS, SHOWN, LARGEST = 3, 50, 2 * 1024 * 1024
KNOWN = OrderedDict()  # (kind of file, sha256): the answer


def marks(path, text):
    """[{line, column, end_line, end_column, message}] as an editor counts them (UTF-16), or None."""
    found = errors(path, text)
    if found is None:
        return None
    rows = text.split('\n')

    def units(line, column):
        return len(rows[line - 1][:column - 1].encode('utf-16-le', 'surrogatepass')) // 2 + 1
    result = []
    for line, message, *place in found[:SHOWN]:
        column, last, end = (*place, None, None, None)[:3]
        line = max(1, min(line, len(rows)))
        last = max(line, min(last or line, len(rows)))
        # Without a known end the mark goes to the end of the line.
        start, stop = units(line, max(1, column or 1)), units(last, end if end and end > 0 else len(rows[last - 1]) + 1)
        result.append({'line': line, 'column': start, 'end_line': last,
                       'end_column': max(stop, start + 1) if last == line else stop, 'message': message[:300]})
    return result


def main():
    """The child: load the readers, close every door, then look at the text."""
    import importlib
    import resource
    given = json.load(sys.stdin)
    'x'.encode('utf-16-le')  # Python loads this from a file, and later there is none.
    if given['end'] in GRAMMARS:
        importlib.import_module('tree_sitter')
        importlib.import_module('tree_sitter_' + GRAMMARS[given['end']][0])
    elif given['end'] in READERS:
        errors('x' + given['end'], '')
    from core.worker import landlock, restrict
    # The folder it was started in is empty. A script needs the shell to read it, and nothing else.
    landlock.install('.', '.', runtime=('/usr', '/etc/ld.so.cache') if given['end'] in ('.sh', '.bash') else ())
    restrict.install(network=False)
    resource.setrlimit(resource.RLIMIT_CPU, (SECONDS, SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
    print(json.dumps(marks('x' + given['end'], given['text'])))


def of_preview(told):
    """{'marks': [...]} for a code file that can be read, else {}. A fault here never costs the person the file."""
    from .syntax import LOOSE_JSON
    path, end = told.get('path') or '', PurePosixPath(told.get('path') or '').suffix.lower()
    if (end not in READERS and end not in GRAMMARS or end in ('.html', '.htm') or not told.get('bytes_b64')
            or not 0 < told.get('size', 0) <= LARGEST or end == '.json' and LOOSE_JSON.search(path)):
        return {}
    key = end, told['provenance']['sha256']
    if key in KNOWN:
        found = KNOWN[key]
    else:
        try:
            text = base64.b64decode(told['bytes_b64']).decode('utf-8')
            code = f'import sys; sys.path[:] = {sys.path!r}; from core.builder.marks import main; main()'
            with tempfile.TemporaryDirectory() as empty:
                done = subprocess.run([sys.executable, '-I', '-c', code], input=json.dumps({'end': end, 'text': text}).encode(),
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=empty,
                                      env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8'}, timeout=SECONDS)
            found = json.loads(done.stdout) if not done.returncode else None
        except OSError:
            return {}  # Bob's own trouble, not the file's. Try again next time.
        except (ValueError, subprocess.SubprocessError):
            found = None
        KNOWN[key] = found
        if len(KNOWN) > 200:
            KNOWN.popitem(last=False)
    return {} if found is None else {'marks': found}
