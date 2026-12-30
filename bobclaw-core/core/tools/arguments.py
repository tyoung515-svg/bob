"""Arguments that a model gets nearly right: a known other word is understood, an unknown one is named.

Without this an unknown argument is dropped without a word, and the model believes that it counted.
"""
import json
from difflib import get_close_matches

from pydantic import create_model, model_validator

from core.execution.models import canonical

_PATH = dict.fromkeys(('file_path', 'filepath', 'file', 'filename', 'target_file'), 'path')
SLIPS = {
    'fs_list': {**_PATH, 'directory': 'path', 'dir': 'path', 'folder': 'path'},
    'fs_read': {**_PATH, 'start_line': 'line', 'line_start': 'line', 'line_count': 'lines', 'num_lines': 'lines'},
    'fs_search': {'query': 'pattern', 'regex': 'pattern', 'include': 'glob'},
    'fs_write': {**_PATH, 'contents': 'content', 'file_text': 'content', 'text': 'content'},
    'fs_edit': {**_PATH, 'old_string': 'old', 'old_str': 'old', 'old_text': 'old',
                'new_string': 'new', 'new_str': 'new', 'new_text': 'new', 'replaceAll': 'replace_all'},
    'fs_delete': _PATH, 'preview_file': _PATH,
    'fs_move': {**_PATH, **dict.fromkeys(('from', 'source', 'src', 'old_path'), 'path'),
                **dict.fromkeys(('destination', 'dest', 'dst', 'target', 'new_path'), 'to')},
    'shell_run': {'cmd': 'command', 'working_directory': 'cwd', 'workdir': 'cwd'},
}
# Words with another meaning here. They are not guessed.
HINTS = {('fs_read', 'limit'): 'Use line and lines.', ('fs_read', 'end_line'): 'Use line and lines.',
         ('fs_search', 'path'): 'Name the folder in glob, such as src/*.py.', ('shell_run', 'timeout'): 'Use timeout_s, in seconds.'}


def as_list(value):
    """Models often send a list as its text, or one path or one edit alone."""
    if not isinstance(value, str):
        return [value] if isinstance(value, dict) else value
    try:
        found = json.loads(value)
    except ValueError:
        found = value
    return found if isinstance(found, list) else [found if isinstance(found, dict) else value]


def right_words(name, known, given):
    """The arguments with their right names. Raises with the wrong word. In a workflow nothing is repaired:
    its scope check has read the arguments already as they came."""
    from core.execution.workflow_context import current
    slips, result, wrong = SLIPS.get(name, {}) if current.get() is None else {}, {}, []
    for word, value in given.items():
        right = word if word in known else slips.get(word)
        if right is None:
            near = get_close_matches(word, known, 1)
            hint = HINTS.get((name, word)) or (f'Did you mean {SLIPS[name][word]}?' if word in SLIPS.get(name, {}) else
                                               f'Did you mean {near[0]}?' if near else '')
            wrong.append(f'{name} does not know "{word[:60]}".' + (' ' + hint if hint else ''))
        elif right in result and result[right] != value:
            wrong.append(f'{name} got {right} twice, with different values.')
        else:
            result[right] = value
    if wrong:
        raise ValueError(' '.join([*wrong[:3], f'It takes {", ".join(known)}.']))
    return result


def told(name, exc):
    parts = []
    for row in exc.errors()[:4]:
        where = '.'.join(str(part) for part in row['loc'])
        parts.append(f'{where} is missing.' if row['type'] == 'missing' else
                     str(row['ctx']['error']) if row['type'] == 'value_error' and not where else f'{where}: {row["msg"]}.')
    return ' '.join(parts)


def careful(tool, check=None):
    """The same tool and the same schema for the model, with checked words. *check* may look at the whole."""
    base = tool.args_schema
    known = tuple(base.model_fields)

    def words(cls, given):
        if not isinstance(given, dict):
            return given
        given = right_words(tool.name, known, given)
        if check:
            check(given)
        return given

    tool.args_schema = create_model(base.__name__, __base__=base, __doc__=base.__doc__,
                                    __validators__={'right_words': model_validator(mode='before')(words)})
    tool.handle_validation_error = lambda exc: canonical({'status': 'refused', 'error': {
        'code': 'invalid_tool_arguments', 'detail': told(tool.name, exc) + ' Nothing was done.'}})
    return tool
