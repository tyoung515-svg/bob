"""Text helpers for Builder file tools (FB F3): numbered line views and tolerant edits.

An edit is resolved when it is proposed: a tolerant match is turned into the
exact text of the file, so the approval card, the stored payload and the
worker all apply one exact, unique replacement (the worker re-checks it).
"""
from __future__ import annotations

from core.execution.models import ExecutionError

MAX_LINES = 2000
LINE_CHARS = 2000


def numbered(text: str, line: int, lines: int) -> dict:
    """Lines *line*..*line+lines-1* as ``N|text`` (1-based)."""
    if type(line) is not int or line < 1 or type(lines) is not int or not 1 <= lines <= MAX_LINES:
        raise ExecutionError('invalid_line_range', 400)
    rows = text.split('\n')
    if rows and rows[-1] == '' and text.endswith('\n'):
        rows.pop()
    chunk = [r.rstrip('\r') for r in rows[line - 1: line - 1 + lines]]
    body = '\n'.join(f'{n}|' + (r if len(r) <= LINE_CHARS else r[:LINE_CHARS] + f' …[+{len(r) - LINE_CHARS} chars]')
                     for n, r in enumerate(chunk, line))
    end = line - 1 + len(chunk)
    return {'content': body, 'total_lines': len(rows), 'first_line': line, 'last_line': end,
            'next_line': end + 1 if end < len(rows) else None}


def _lines(text):
    return text.splitlines(keepends=True)


def _windows(file_lines, old_lines, same):
    n = len(old_lines)
    return [i for i in range(len(file_lines) - n + 1)
            if all(same(file_lines[i + k], old_lines[k]) for k in range(n))]


def _indent(line):
    return line[:len(line) - len(line.lstrip(' \t'))]


def resolve_edit(text: str, old: str, new: str) -> tuple[str, str, str]:
    """Return (exact_old, new, strategy) for one unique replacement in *text*."""
    if not old:
        raise ExecutionError('edit_match_not_unique', 409, 'The text to replace is empty.')
    count = text.count(old)
    if count == 1:
        return old, new, 'exact'
    if count > 1:
        raise ExecutionError('edit_match_not_unique', 409,
                             f'The text to replace occurs {count} times; include more surrounding lines.')
    crlf = '\r\n' in text
    if crlf:
        old_n = old.replace('\r\n', '\n').replace('\n', '\r\n')
        new_n = new.replace('\r\n', '\n').replace('\n', '\r\n')
        if text.count(old_n) == 1:
            return old_n, new_n, 'line_endings'
    else:
        old_n, new_n = old.replace('\r\n', '\n'), new.replace('\r\n', '\n')
        if text.count(old_n) == 1:
            return old_n, new_n, 'line_endings'
    file_lines = _lines(text)
    old_lines = [line.rstrip('\r\n') for line in old.replace('\r\n', '\n').split('\n')]
    while len(old_lines) > 1 and old_lines[-1] == '':
        old_lines.pop()
    eol = '\r\n' if crlf else '\n'
    for strategy, same in (('trailing_whitespace', lambda a, b: a.rstrip() == b.rstrip()),
                           ('indentation', lambda a, b: a.strip() == b.strip())):
        hits = _windows(file_lines, old_lines, same)
        if len(hits) > 1:
            raise ExecutionError('edit_match_not_unique', 409,
                                 f'The text to replace matches {len(hits)} places when {strategy.replace("_", " ")} is ignored; include more surrounding lines.')
        if len(hits) == 1:
            i = hits[0]
            span = file_lines[i:i + len(old_lines)]
            exact = ''.join(span)
            if not old.endswith('\n') and exact.endswith('\n'):
                exact = exact[:-2] if exact.endswith('\r\n') else exact[:-1]
            body = new.replace('\r\n', '\n')
            if strategy == 'indentation':
                first = next((k for k, line in enumerate(old_lines) if line.strip()), 0)
                have, want = _indent(old_lines[first]), _indent(span[first])
                if have != want:
                    body = '\n'.join(want + line[len(have):] if line.startswith(have) and line.strip() else line
                                     for line in body.split('\n'))
            return exact, body.replace('\n', eol), strategy
    raise ExecutionError('edit_match_not_unique', 409,
                         'The text to replace was not found, even ignoring line endings, trailing spaces and indentation. Read the file again.')
