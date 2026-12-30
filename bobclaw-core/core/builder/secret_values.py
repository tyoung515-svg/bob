"""The secret values of a project's .env files, so that the output of a command does not show them.

A command that names such a file asks the person first. A search through all files or a script
prints them without naming one. This covers what is printed as it stands in the file, no more.
"""
import os
import re
import time

from core.execution.workspaces import DEPENDENCY_DIRS, ENV_EXAMPLES

SHOWN = '[secret]'
TOLD = 'A value from a .env file is shown as [secret].'
LINE = re.compile(r'^\s*(?:export\s+)?([A-Za-z_][\w.]*)\s*=\s*(.*?)\s*$', re.M)
SECRET = re.compile(r'key|token|secret|pass|pwd|auth|credential|private|cookie|salt|dsn|webhook|database_url|connection', re.I)
KNOWN = re.compile(r'(?:sk|pk|rk|ghp|gho|github_pat|xox[abprs]|AKIA|glpat|hf)[-_A-Z0-9]')
IN_ADDRESS = re.compile(r'://[^:/@\s]*:([^@/\s]+)@')


def plain(value):
    """Too short or too much of a common word to be left out: "true" or "postgres" would vanish from every output."""
    return len(value) < 6 or value.isdigit() and len(value) < 8 or value.isalpha() and value.islower() and len(value) < 14


def of_text(text):
    found = set()
    for name, value in LINE.findall(text):
        quoted = re.match(r'''(["'])(.*?)\1''', value)
        value = quoted[2] if quoted else re.split(r'\s#', value)[0].strip()
        found.update(part for part in IN_ADDRESS.findall(value) if not plain(part))
        if (SECRET.search(name) or KNOWN.match(value)) and not plain(value) and not re.match(r'https?://[^@]*$', value):
            found.add(value)
    return found


def values(root, seconds=.5):
    """The values in the .env files of this project, the longest first."""
    found, looked, end = set(), 0, time.monotonic() + seconds
    for folder, folders, files in os.walk(root):
        folders[:] = [name for name in folders if name.casefold() not in DEPENDENCY_DIRS and name.casefold() != 'venv']
        for name in files:
            lower = name.casefold()
            if (lower.startswith('.env') or lower.endswith('.env')) and lower not in ENV_EXAMPLES:
                path = os.path.join(folder, name)
                try:
                    if not os.path.islink(path) and os.path.getsize(path) <= 256 * 1024:
                        with open(path, encoding='utf-8', errors='replace') as file:
                            found |= of_text(file.read())
                except OSError:
                    continue
        looked += len(files) + len(folders)
        if looked > 50000 or time.monotonic() > end or len(found) > 500:
            break
    return sorted(found, key=len, reverse=True)
