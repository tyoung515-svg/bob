"""What a Builder command finds around itself (core/worker/builder_env.py)."""
from pathlib import Path

import pytest

from core.builder.policy import command_scope_reason, decide
from core.execution.attention import describe
from core.worker import builder_env

BASE = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': '/tmp/job', 'GIT_CONFIG_NOSYSTEM': '1', 'NO_PROXY': '*', 'https_proxy': 'untrusted'}


def test_the_workshop_comes_first_and_the_projects_programs_last(tmp_path):
    env, note = builder_env.environment(BASE, tmp_path, 'pytest')
    assert env['PATH'].split(':') == ['/opt/bob/.venv/workshop/bin', '/usr/local/bin', '/usr/bin', '/bin', f'{tmp_path}/.venv/bin', f'{tmp_path}/node_modules/.bin']
    assert note == '' and BASE['NO_PROXY'] == '*' and not [key for key in env if key.lower().endswith('_proxy')]


def test_only_local_names_go_around_the_filter(tmp_path):
    proxy = 'http://bob:' + 'a' * 64 + '@127.0.0.1:21004'
    env, _ = builder_env.environment(BASE, tmp_path, 'npm install', proxy)
    assert env['https_proxy'] == env['HTTP_PROXY'] == env['ALL_PROXY'] == proxy and env['NODE_USE_ENV_PROXY'] == '1'
    assert env['NO_PROXY'] == env['no_proxy'] == 'localhost,127.0.0.1,::1'


def test_git_settings_only_when_they_are_there(monkeypatch, tmp_path):
    monkeypatch.setattr(builder_env, 'WORKSHOP', tmp_path)
    env, _ = builder_env.environment(BASE, tmp_path, 'git status')
    assert env['GIT_CONFIG_NOSYSTEM'] == '1' and 'GIT_CONFIG_SYSTEM' not in env
    (tmp_path / 'etc').mkdir()
    (tmp_path / 'etc/gitconfig').write_text('')
    env, _ = builder_env.environment(BASE, tmp_path, 'git status')
    assert env['GIT_CONFIG_SYSTEM'] == str(tmp_path / 'etc/gitconfig') and 'GIT_CONFIG_NOSYSTEM' not in env
    assert (env['GIT_CONFIG_COUNT'], env['GIT_CONFIG_KEY_0'], env['GIT_CONFIG_VALUE_0']) == ('4', 'core.fsmonitor', 'false')
    assert 'gc.autoDetach' not in env.values()
    env, _ = builder_env.environment(BASE, tmp_path, 'git commit -m x')  # Tidied up before the command ends, not cut off after it.
    assert {k: v for k, v in env.items() if k.startswith('GIT_CONFIG_KEY')}['GIT_CONFIG_KEY_1'] == 'gc.autoDetach' and env['GIT_CONFIG_VALUE_1'] == 'false'
    text = (Path(__file__).parents[2] / 'deploy/runtime/workshop/etc/gitconfig').read_text()
    assert 'directory = *' in text and 'name = Bob' in text and 'email = ' in text


@pytest.mark.parametrize('command,names', [
    ('cargo test', 'Rust is'), ('cd api && GOFLAGS=-v go build ./...', 'Go is'), ('cargo build; dotnet test', 'Rust and .NET are'),
    ('echo "go away"', ''), ('grep -r cargo .', ''), ('python app.py', ''), ('./go', '')])
def test_a_missing_language_is_said_plainly(tmp_path, command, names):
    note = builder_env.missing(command, str(tmp_path))
    assert note.startswith(names + " not installed in Bob's workshop.") if names else note == ''


def test_a_language_that_is_there_is_not_called_missing(tmp_path):
    (tmp_path / 'cargo').write_text('#!/bin/sh\n')
    (tmp_path / 'cargo').chmod(0o755)
    assert builder_env.missing('cargo test', str(tmp_path)) == ''


# ------------------------------------------------- a command without a card only looks

def git(folder, *words, **env):
    import os
    import subprocess
    return subprocess.run(['git', *words], cwd=folder, capture_output=True, text=True, check=True,
                          env={**os.environ, 'GIT_CONFIG_GLOBAL': '/dev/null', **env}).stdout


@pytest.fixture
def repository(tmp_path):
    git(tmp_path, 'init', '-q')
    (tmp_path / 'a.txt').write_text('one\n')
    git(tmp_path, 'add', '-A')
    git(tmp_path, '-c', 'user.name=x', '-c', 'user.email=x@example.org', 'commit', '-qm', 'one')
    (tmp_path / 'a.txt').write_text('two\n')
    return tmp_path


def asks(root, command='git status --short', cwd=''):
    detail = {'command': command, 'cwd': cwd, 'network': False, 'workspace': str(root)}
    if reason := command_scope_reason(root, detail):
        detail['exact_only_reason'] = reason
    return decide('approve', 'command', detail) == 'ask'


def test_a_look_finds_no_program_of_the_project(tmp_path):
    for command in ('file a.txt', 'git status', 'ls | head -5'):
        env, _ = builder_env.environment(BASE, tmp_path, command)
        assert str(tmp_path) not in env['PATH'] and env['PATH'].startswith('/opt/bob/.venv/workshop/bin:')
    for command in ('npm test', 'tsc -p .', 'ls && tsc'):
        env, _ = builder_env.environment(BASE, tmp_path, command)
        assert env['PATH'].endswith(f'{tmp_path}/.venv/bin:{tmp_path}/node_modules/.bin') and 'GIT_OPTIONAL_LOCKS' not in env


def test_an_ordinary_repository_is_looked_at_without_a_card(repository):
    git(repository, 'remote', 'add', 'origin', 'https://example.org/x.git')
    git(repository, 'config', 'branch.main.merge', 'refs/heads/main')
    git(repository, 'config', 'user.name', 'A "quoted" name; and # more')
    git(repository, 'config', 'core.hooksPath', '.husky')
    (repository / 'src').mkdir()
    for command in ('git status --short', 'git diff', 'git log -p', 'git show', 'ls && git status'):
        assert not asks(repository, command) and not asks(repository, command, 'src')
    assert not asks(repository / 'src', 'git status')  # No repository of its own: git says so, or finds nothing.


@pytest.mark.parametrize('name,value', [
    ('filter.x.clean', 'sh f.sh'), ('diff.external', 'sh f.sh'), ('diff.x.textconv', 'sh f.sh'), ('gpg.program', 'sh f.sh'),
    ('include.path', '../more'), ('includeIf.gitdir:**.path', '../more'), ('core.sshCommand', 'sh f.sh'), ('core.worktree', '../..'),
    ('remote.origin.uploadpack', 'sh f.sh'), ('remote.origin.promisor', 'true'), ('extensions.worktreeConfig', 'true'), ('submodule.x.url', './x')])
def test_a_repository_that_names_a_program_is_asked_about(repository, name, value):
    assert not asks(repository)
    git(repository, 'config', name, value)
    detail = {'command': 'git status', 'cwd': ''}
    card = describe('builder', {'payload': {'operation': 'shell_run', 'args': detail}, 'detail': {
        **detail, 'exact_only_reason': command_scope_reason(repository, detail)}})
    assert card['risk'] == 'risky' and card['risk_reason'] == 'The settings of this repository can start a program.'
    assert asks(repository) and asks(repository, 'ls && git diff') and not asks(repository, 'ls')


def test_a_repository_that_lies_elsewhere_or_can_not_be_read_is_asked_about(repository):
    config = repository / '.git/config'
    text = config.read_text()
    for more in ('[filter "x"] clean = sh f.sh\n', '[FILTER "x"]\nclean = sh f.sh\n', '[user]\nname = a \\\n[filter "x"]\n', '[core] ; x\nfoo\n', '[filter.x]\nclean=sh f.sh\n'):
        config.write_text(text + more)
        assert asks(repository), more
    config.write_text(text)
    (repository / '.gitmodules').write_text('[submodule "x"]\n\tpath = x\n')
    assert asks(repository)
    (repository / '.gitmodules').unlink()
    (repository / 'inner').mkdir()
    (repository / 'inner/.git').write_text('gitdir: ../other')
    assert asks(repository, cwd='inner') and not asks(repository)
    config.unlink()
    assert asks(repository)


def test_a_look_with_git_starts_no_hook_and_no_repository_inside_a_folder(repository):
    ran = repository / 'ran.log'
    hook = repository / '.git/hooks/post-index-change'
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f'#!/bin/sh\necho hook >> {ran}\n')
    hook.chmod(0o755)
    inner = repository / 'inner'
    inner.mkdir()
    git(inner, 'init', '-q')
    (inner / 'b.txt').write_text('one\n')
    git(inner, 'add', '-A')
    git(inner, '-c', 'user.name=x', '-c', 'user.email=x@example.org', 'commit', '-qm', 'one')
    git(repository, 'add', 'inner')
    git(inner, 'config', 'core.fsmonitor', f'sh -c "echo inner >> {ran}"')
    bare = repository / 'bare'
    bare.mkdir()
    git(bare, 'init', '-q', '--bare')
    ran.unlink(missing_ok=True)
    env, _ = builder_env.environment({'PATH': BASE['PATH'], 'HOME': str(repository)}, repository, 'git status')
    (repository / 'a.txt').write_text('one\n')
    assert 'inner' in git(repository, 'status', '--short', **env) and not ran.exists()
    with pytest.raises(Exception):
        git(bare, 'log', **env)
