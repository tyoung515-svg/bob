"""Which Claude Code and Codex this runtime runs, and the model names that come with them.

The image's program is described by deploy/runtime/cli-pins.json. A newer one that
root installed with `bob-runtime cli` lies in its own folder with its own card.
"""
from functools import lru_cache
import json
from pathlib import Path
import re

from .contract import WorkerUnavailable, root_json

PINS = Path(__file__).resolve().parents[3] / 'deploy/runtime/cli-pins.json'
STORE = Path('/usr/local/lib/bob-cli')
LABELS = {'claude': 'Claude Code', 'codex': 'Codex'}


@lru_cache
def pinned(name):
    return json.loads(PINS.read_text(encoding='utf-8'))[name]


def installed(name):
    """The card of the program in use. An unknown program has no version, never a guess."""
    pin = pinned(name)
    try:
        path = Path(pin['path']).resolve(strict=True)
        if path.is_relative_to(STORE / name):
            return root_json(path.with_name('program.json'))
        size = path.stat().st_size
    except FileNotFoundError:
        return pin
    except (OSError, ValueError, WorkerUnavailable):
        size = None
    return pin if size == pin['bytes'] else {**pin, 'version': None}


def readable(model):
    """claude-opus-5-6 -> Opus 5.6; an unusual name stays as it is."""
    found = re.fullmatch(r'claude-([a-z]+)-(\d{1,2})(?:-(\d{1,2}))?(?:-\d{8})?', model)
    return (found[1].capitalize() + ' ' + '.'.join(filter(None, found.groups()[1:]))) if found else model


def claude_names():
    card = installed('claude')
    return tuple(dict.fromkeys([*card['names'], *card['exact']]))


def claude_choices(models=None, observed=None):
    """Each name with its label and the exact version it stands for, when that is known.

    An exact name that a real answer reported wins over the program's own list.
    """
    card = installed('claude')
    known = card['names'] if card['version'] else {}
    observed = observed or {}
    result = []
    for model in models if models is not None else [*card['names'], *card['exact']]:
        short = model in card['names']
        exact = observed.get(model) or (known.get(model) if short else model)
        label = ('Account default' if model == 'default' else model.capitalize() if short else readable(model))
        if exact and exact != model:
            label += ' (now ' + readable(exact) + ')'
        result.append({'model': model, 'label': label, **({'exact': exact} if exact else {})})
    return result
