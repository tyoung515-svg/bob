"""What a Builder command finds around itself: the workshop's tools, git, local addresses.

The tools lie in Bob's own folder (deploy/runtime/workshop), which an update carries and
the fence lets a command read: among the libraries, because the updater looks for every other
file in the source. This gives no right: firewall, Landlock and the internet
filter decide as before what a command can reach.
"""
import os
from pathlib import Path
import re
import shutil

from core.builder.policy import read_only_command

WORKSHOP = Path('/opt/bob/.venv/workshop')
LOCAL = 'localhost,127.0.0.1,::1'  # The firewall allows these only between processes of one command.
LANGUAGES = {
    'Rust': 'cargo rustc rustup', 'Go': 'go gofmt', 'Java': 'java javac mvn gradle', 'Kotlin': 'kotlin kotlinc',
    'PHP': 'php composer', 'Ruby': 'ruby gem bundle rake', '.NET': 'dotnet', 'Swift': 'swift swiftc',
    'Dart': 'dart flutter', 'R': 'Rscript', 'Zig': 'zig', 'Elixir': 'elixir mix', 'Haskell': 'ghc cabal stack',
    'Deno': 'deno', 'Bun': 'bun', 'Docker': 'docker podman',
}
FIRST_WORD = re.compile(r'(?:^|[;&|(\n])\s*(?:\w+=\S*\s+)*([A-Za-z][\w.+-]*)')


def environment(env, root, command, proxy=None):
    """The environment of one command, and a plain sentence when it needs what is not here."""
    env = {key: value for key, value in env.items() if not key.lower().endswith('_proxy')}
    if proxy:
        env.update(dict.fromkeys(('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY', 'all_proxy'), proxy))
        env.update(NO_PROXY=LOCAL, no_proxy=LOCAL, NODE_USE_ENV_PROXY='1')
    root = str(root)
    # A project's own programs come last: they add names, they never replace one.
    # A look may run without a card, so it finds none of them.
    look = read_only_command(command)
    env['PATH'] = ':'.join([str(WORKSHOP / 'bin'), env.get('PATH', '/usr/local/bin:/usr/bin:/bin'),
                            *([] if look else [root + '/.venv/bin', root + '/node_modules/.bin'])])
    env.update(BOB_PROJECT=root, npm_config_audit='false', npm_config_fund='false', npm_config_update_notifier='false',
               npm_package_config_node_gyp_nodedir=str(WORKSHOP / 'node'), PIP_DISABLE_PIP_VERSION_CHECK='1', PIP_NO_INPUT='1',
               UV_LINK_MODE='copy', UV_PYTHON_INSTALL_DIR='/opt/python', UV_PYTHON_DOWNLOADS='never',
               GIT_TERMINAL_PROMPT='0')
    settings = WORKSHOP / 'etc/gitconfig'
    if settings.is_file():
        env.pop('GIT_CONFIG_NOSYSTEM', None)
        env['GIT_CONFIG_SYSTEM'] = str(settings)
    # Git trusts the project, and `git status` runs without a card: a project may not name a program for it.
    # policy.git_reason asks about the settings that can not be switched off here.
    fixed = {'core.fsmonitor': 'false'}
    if look:
        fixed.update({'core.hooksPath': '/dev/null', 'safe.bareRepository': 'explicit', 'diff.ignoreSubmodules': 'dirty'})
        env.update(GIT_OPTIONAL_LOCKS='0', GIT_NO_LAZY_FETCH='1')
    else:  # What git tidies up in the background would be cut off with the command, and leave its lock behind.
        fixed.update({'gc.autoDetach': 'false', 'maintenance.autoDetach': 'false'})
    env['GIT_CONFIG_COUNT'] = str(len(fixed))
    for number, (name, value) in enumerate(fixed.items()):
        env[f'GIT_CONFIG_KEY_{number}'], env[f'GIT_CONFIG_VALUE_{number}'] = name, value
    return env, missing(command, env['PATH'])


def missing(command, path):
    words = set(FIRST_WORD.findall(command))
    absent = [language for language, names in LANGUAGES.items()
              if any(name in words and not shutil.which(name, path=path) for name in names.split())]
    if not absent:
        return ''
    names = absent[0] if len(absent) == 1 else ', '.join(absent[:-1]) + ' and ' + absent[-1]
    return (f'{names} {"is" if len(absent) == 1 else "are"} not installed in Bob\'s workshop. It has Python, Node with npm '
            'and TypeScript, and C and C++. Code for anything else can be written here, but not run or tested.\n')
