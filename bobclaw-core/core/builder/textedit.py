"""Text helpers for Builder file tools (FB F3): numbered line views and tolerant edits.

An edit is resolved when it is proposed: a tolerant match is turned into the
exact text of the file, so the approval card, the stored payload and the
worker all apply one exact, unique replacement (the worker re-checks it).
"""
from __future__ import annotations

import difflib
import re

from core.execution.models import ExecutionError

MAX_LINES = 2000
LINE_CHARS = 2000
MAX_EDITS = 200  # of one file in one call
SHOWN = 3000  # characters of the file in one refusal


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


# ---- a long file at a glance -------------------------------------------------------

_JS = (r'\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?(?:function|class|interface|enum|namespace)\b'
       r'|(?:export\s+)?(?:const|let|var|type)\s+\w+')
_CSS, _C = r'[^\s}/][^{;]*\{', r'(?:class|struct|enum|union|namespace|template|typedef|#define)\b|[A-Za-z_][\w\s*&:<>,~]*\([^;]*$'
_NAMES = r'\s*(?:(?:public|private|protected|internal|static|final|abstract|open|override|suspend|data|sealed|inline|partial|async|companion|@\w+)\s+)*'
_MARKS = {
    'py pyi': r'\s*(?:async\s+)?(?:def|class)\s', 'js mjs cjs jsx ts mts cts tsx': _JS, 'css scss less': _CSS,
    'rs': r'\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+|unsafe\s+|const\s+)*(?:fn|struct|enum|trait|impl|mod|macro_rules!)\b',
    'go': r'(?:func|type)\s', 'java kt kts cs swift': _NAMES + r'(?:class|interface|object|enum|record|struct|fun|func|void)\b',
    'c h cc cpp cxx hpp': _C, 'md markdown': r'#{1,6}\s', 'rst': r'[=\-~^]{4,}$', 'sh bash': r'\s*(?:function\s+[\w-]+|[\w-]+\s*\(\))',
    'toml ini cfg conf': r'\[', 'yaml yml': r'[\w"\'-][^#]*:', 'sql': r'(?i)create\s', 'rb': r'\s*(?:def|class|module)\s',
    'php': _NAMES + r'(?:class|interface|trait|function)\b', 'lua': r'\s*(?:local\s+)?function\b',
    'html htm xml svg vue svelte': r'\s*<(?:h[1-6]|head|body|main|header|footer|nav|section|article|script|style|template|form|table)\b',
}
_OUTLINE = {end: re.compile(mark) for ends, mark in _MARKS.items() for end in ends.split()}


def outline(path, text, entries=200, chars=8000):
    """Functions, classes and headings with their line numbers, the outer ones first when there are too many."""
    mark = _OUTLINE.get(path.rsplit('/', 1)[-1].rsplit('.', 1)[-1].lower())
    found = [(n, row.rstrip()) for n, row in enumerate(text.split('\n'), 1) if mark.match(row)] if mark else []
    total = len(found)
    if total > entries:
        depth = sorted(len(_indent(row)) for _, row in found)[entries - 1]
        found = [row for row in found if len(_indent(row[1])) <= depth]
        if len(found) > entries:
            found = ([row for row in found if len(_indent(row[1])) < depth] or found)[:entries]
    shown, used = [], 0
    for n, row in found:
        used += min(len(row), 120) + 8
        if used > chars:
            break
        shown.append(f'{n}|{row[:120]}')
    if len(shown) < total:
        shown.append(f'[{total - len(shown)} more are not shown]')
    return '\n'.join(shown)


def glance(path, text):
    """The start of a long file and where its parts are."""
    view = numbered(text, 1, 200)
    while len(view['content']) > 16000 and view['last_line'] > 1:
        view = numbered(text, 1, max(1, view['last_line'] // 2))
    parts = outline(path, text)
    return {**view, **({'outline': parts} if parts else {}), 'truncated': view['next_line'] is not None,
            'note': 'This file is long. You see its first lines' + (' and an outline with line numbers' if parts else '')
                    + '. Read the part you need with line and lines.'}


def _lines(text):
    return text.splitlines(keepends=True)


def _windows(file_lines, old_lines, same):
    n = len(old_lines)
    return [i for i in range(len(file_lines) - n + 1)
            if all(same(file_lines[i + k], old_lines[k]) for k in range(n))]


def _indent(line):
    return line[:len(line) - len(line.lstrip(' \t'))]


def _refuse(text):
    raise ExecutionError('edit_match_not_unique', 409, text + ' Nothing was changed.')


def _line_of(text, position):
    return text.count('\n', 0, position) + 1


def _places(lines):
    lines = [str(n) for n in lines]
    return ', '.join(lines[:20]) + (f' and {len(lines) - 20} more' if len(lines) > 20 else '')


def _more_context(count, lines):
    _refuse(f'The text to replace occurs {count} times, at lines {_places(lines)}. '
            'Include more surrounding lines to name one of them, or pass replace_all=true to change all of them.')


def _spots(text, piece):
    found, at = [], text.find(piece)
    while at >= 0:
        found.append(_line_of(text, at))
        at = text.find(piece, at + len(piece))
    return found


def closest(text, old):
    """The lines of the file that look most like *old*, numbered, or None."""
    rows, wanted = [r.strip() for r in text.split('\n')], [r.strip() for r in old.strip('\r\n').split('\n')]
    where, votes = {}, {}
    for n, row in enumerate(rows):
        if len(row) > 3 and len(spots := where.setdefault(row, [])) < 50:
            spots.append(n)
    for k, row in enumerate(wanted):  # Lines that are there word for word tell where the piece belongs.
        for n in where.get(row, ()):
            votes[n - k] = votes.get(n - k, 0) + 1
    if votes:
        start = max(votes, key=lambda n: (votes[n], -n))
    else:
        k, row = next(((k, r) for k, r in enumerate(wanted) if len(r) > 3), (0, ''))
        near = difflib.get_close_matches(row[:300], [r for r in list(where)[:5000] if len(r) <= 300], 1, .6) if row else []
        if not near:
            return None
        start = where[near[0]][0] - k
    view = numbered(text, max(1, start - 1), min(len(wanted), 40) + 4)
    return view['content'][:SHOWN]


def _not_found(text, old, new):
    if len(new.strip()) >= 8 and text.count(new) == 1:
        _refuse(f'The new text is there already, at line {_line_of(text, text.index(new))}, and the old text is not in the file.')
    near = closest(text, old)
    _refuse('The text to replace was not found, even ignoring line endings, trailing spaces and indentation.'
            + (f' The closest lines are:\n{near}\nCopy them without the numbers and send the edit again.' if near else ' Read the file again.'))


def resolve_edit(text: str, old: str, new: str, replace_all: bool = False) -> tuple[str, str, str]:
    """Return (exact_old, new, strategy) for one unique replacement in *text*, or for every one with replace_all."""
    if not old:
        _refuse('The text to replace is empty.')
    count = text.count(old)
    if count == 1 or count and replace_all:
        return old, new, 'exact'
    if count > 1:
        _more_context(count, _spots(text, old))
    crlf = '\r\n' in text
    if crlf:
        old_n = old.replace('\r\n', '\n').replace('\n', '\r\n')
        new_n = new.replace('\r\n', '\n').replace('\n', '\r\n')
    else:
        old_n, new_n = old.replace('\r\n', '\n'), new.replace('\r\n', '\n')
    count = text.count(old_n)
    if count == 1 or count and replace_all:
        return old_n, new_n, 'line_endings'
    if replace_all:
        _not_found(text, old, new)
    file_lines = _lines(text)
    old_lines = [line.rstrip('\r\n') for line in old.replace('\r\n', '\n').split('\n')]
    while len(old_lines) > 1 and old_lines[-1] == '':
        old_lines.pop()
    eol = '\r\n' if crlf else '\n'
    for strategy, same in (('trailing_whitespace', lambda a, b: a.rstrip() == b.rstrip()),
                           ('indentation', lambda a, b: a.strip() == b.strip())):
        hits = _windows(file_lines, old_lines, same) if any(line.strip() for line in old_lines) else []
        if len(hits) > 1:
            _refuse(f'The text to replace matches {len(hits)} places when {strategy.replace("_", " ")} is ignored, '
                    f'at lines {_places(n + 1 for n in hits)}. Include more surrounding lines.')
        if len(hits) == 1:
            i = hits[0]
            span = file_lines[i:i + len(old_lines)]
            exact = ''.join(span)
            if not old.endswith('\n') and exact.endswith('\n'):
                exact = exact[:-2] if exact.endswith('\r\n') else exact[:-1]
            if text.count(exact) != 1:  # The same words stand inside another line too.
                _more_context(text.count(exact), _spots(text, exact))
            body = new.replace('\r\n', '\n')
            if strategy == 'indentation':
                first = next((k for k, line in enumerate(old_lines) if line.strip()), 0)
                have, want = _indent(old_lines[first]), _indent(span[first])
                if have != want:
                    body = '\n'.join(want + line[len(have):] if line.startswith(have) and line.strip() else line
                                     for line in body.split('\n'))
            return exact, body.replace('\n', eol), strategy
    _not_found(text, old, new)


def resolve_edits(text, edits):
    """(the exact edits, the new text, what was guessed). One after another, and all of them or none."""
    exact, guessed = [], []
    for number, edit in enumerate(edits, 1):
        every = bool(edit.get('replace_all'))
        try:
            old, new, strategy = resolve_edit(text, edit['old'], edit['new'], every)
        except ExecutionError as exc:
            if len(edits) > 1:
                exc.detail = f'Edit {number} of {len(edits)}: {exc.detail}'
            raise
        if strategy != 'exact':
            guessed.append(strategy)
        exact.append({'old': old, 'new': new, **({'replace_all': True} if every else {})})
        text = apply_edit(text, exact[-1])
    return exact, text, guessed


def apply_edit(text, edit):
    """One exact replacement. The isolated worker uses the same."""
    old, every = edit['old'], edit.get('replace_all') is True
    if not old or not (count := text.count(old)) or count > 1 and not every:
        raise ExecutionError('edit_match_not_unique', 409)
    return text.replace(old, edit['new']) if every else text.replace(old, edit['new'], 1)


# ---- what changed ---------------------------------------------------------------

def _changes(old, new):
    """What difflib calls opcodes, for the lines between the first and the last change only."""
    head = next((n for n, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
    tail = next((n for n, (a, b) in enumerate(zip(reversed(old[head:]), reversed(new[head:]))) if a != b),
                min(len(old), len(new)) - head)
    before, after = old[head:len(old) - tail], new[head:len(new) - tail]
    same = [a == b for a, b in zip(before, after)] if len(before) == len(after) > 2000 else []
    if same.count(False) * 4 < len(same):
        # A word renamed in all of a long file: line against line, when most lines stayed.
        middle = []
        for n, equal in enumerate(same):
            tag = 'equal' if equal else 'replace'
            if middle and middle[-1][0] == tag:
                middle[-1] = (tag, middle[-1][1], n + 1, middle[-1][3], n + 1)
            else:
                middle.append((tag, n, n + 1, n, n + 1))
    else:
        middle = difflib.SequenceMatcher(None, before, after).get_opcodes()
    return [*([('equal', 0, head, 0, head)] if head else []),
            *((tag, a + head, b + head, c + head, d + head) for tag, a, b, c, d in middle),
            *([('equal', len(old) - tail, len(old), len(new) - tail, len(new))] if tail else [])]


def diff(before, after, path, *names):
    """A unified diff, quick for a long file with a small change."""
    if before == after:
        return ''
    old, new = before.splitlines(True), after.splitlines(True)
    matcher = difflib.SequenceMatcher(None, [], [])
    matcher.opcodes = _changes(old, new)
    source, target = names or ('a/' + path, 'b/' + path)
    text = [f'--- {source}\n', f'+++ {target}\n']
    place = lambda start, stop: (f'{start + 1}' if stop - start == 1 else f'{start + (stop > start)},{stop - start}')
    for group in matcher.get_grouped_opcodes(3):
        text.append(f'@@ -{place(group[0][1], group[-1][2])} +{place(group[0][3], group[-1][4])} @@\n')
        for tag, a, b, c, d in group:
            if tag == 'equal':
                text.extend(' ' + line for line in old[a:b])
                continue
            text.extend('-' + line for line in old[a:b])
            text.extend('+' + line for line in new[c:d])
    return ''.join(text)


# ---- a stand-in for code that was left out ----------------------------------------

_COMMENT = re.compile(r'^\s*(?:\{/\*|//+|#+|/\*+|<!--|--|;+|%+|\*)\s*(?P<text>\S.*)$')
_PIECE = r'(?:of|code|content|implementation|functions?|methods?|lines|styles|imports|props|fields)'
_STAND_IN = re.compile(rf"""(?ix)
    ^[\[(<{{]* \s* (?:\.\.\.|…) .* \b(?:rest|remainder|remaining|existing|unchanged|previous|omitted|(?:other|same)\s+{_PIECE})\b
  | ^[\[(<{{]* \s* (?:the\s+)? (?:rest|remainder|remaining|existing|unchanged|previous|same|omitted|other) \s+ {_PIECE} \b .* (?:\.\.\.|…)
  | ^[\[(<{{]* \s* (?:the\s+)? (?:rest|remainder|remaining) \b .* \b(?:unchanged|same|as\s+before|goes\s+here|stays?\s+here)\b
""")


def stand_in(path, old, new):
    """(line number, text) of a comment like "... rest of the code ..." that the file did not have, or None."""
    prose, known = path.lower().endswith(('.md', '.txt', '.rst', '.adoc')), None
    for number, line in enumerate(new.split('\n'), 1):
        found = _COMMENT.match(line)
        if found and _STAND_IN.search(found['text']) and not (prose and not line.lstrip().startswith('<!--')):
            known = {row.strip() for row in old.split('\n')} if known is None else known
            if line.strip() not in known:
                return number, line.strip()[:200]
    return None
