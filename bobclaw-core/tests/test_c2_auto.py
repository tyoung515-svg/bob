"""Fewer cards in Auto, now that every command has a version before and after it, and the mode in which new chats start."""
import asyncio
import json
import os
import uuid

import pytest

from core.builder import private_copies
from core.builder.network_client import JobNetwork
from core.builder.policy import auto_asks
from core.builder.store import START
from core.execution.models import ExecutionError
from test_c1_losses import h, lists, mode, tool  # noqa: F401
from test_c2_changes import fresh, get, press, record, text  # noqa: F401
from test_c2_history import COMMIT, git, repo
from test_o1_parked_waits import builder, fast_live_wait, mock_redis, pg  # noqa: F401


# ------------------------------------------------- what still asks

RUNS = ['pytest -q 2>&1 | tail -5', 'npm test 2>&1 | tail -20', 'npm run build', 'make', './build.sh --fast', 'cd app && npm run lint && ls ..',
        "sed -i 's/a/b/g' a.txt", 'for f in *.txt; do echo "$f" >> list; done', "python3 - <<'EOF'\nprint(open('/etc/hosts'))\nEOF",
        'cat > notes.md <<EOF\nsee ~/x and ../y and /etc/passwd\nEOF', 'rm -rf build && mkdir build', 'go test ./...', "awk '$1 ~ /x/ {print}' a.txt",
        'git add -A && git commit -m "x"', 'git checkout -b new', 'git reset a.txt', 'git restore a.txt', 'git diff HEAD~1..HEAD | cat -A | wc -l',
        'grep -rn foo --exclude-dir=.git . | sort | uniq -c', 'python3 -m venv venv', 'echo x > /dev/null', 'ls /usr/bin | wc -l', 'mktemp /tmp/x.XXXX',
        'curl http://localhost:8000/api/x', 'node -e "console.log(1)" && tsc --noEmit', 'chmod +x a.sh', 'find . -name "*.pyc" -delete', 'cat sub/../a.txt; date']
OUTSIDE = ['cat /etc/passwd', 'cp a.txt ~/a.txt', 'cd ~ && ls; date', 'ls ..; date', 'cat ../other/x', 'cp x "$HOME/x"', 'echo x > /home/someone/x', 'tar czf /var/x.tgz .',
           'find / -name x', 'ls /; date', 'cat link-out/x', 'cd link-out && ls -la; date', 'cat link-file', 'cat a/../../x', 'cp a.txt --target-directory=/etc', 'bash -c "cat /etc/passwd"']
HISTORY = ['git reset --hard HEAD~1', 'git reset -q --hard', 'git branch -D old', 'git branch --delete old', 'git tag -d v1', 'git reflog expire --all', 'git gc --prune=now', 'git stash drop',
           'git rebase main', 'git commit --amend -m x', 'git commit -a --amend', 'git filter-branch x', 'git -C sub reset --hard', 'git -c a.b=c reset --hard', 'git update-ref -d refs/heads/x',
           'git push --force', 'git push -f origin main', 'rm -rf .git', 'rm -rf ./.git/refs', 'mv .git old', 'rm -rf .', 'echo ok; git checkout -B main', 'git worktree remove x', 'git add . && git reset --hard']


@pytest.fixture
def root(tmp_path):
    place = tmp_path / 'project'
    (place / 'sub').mkdir(parents=True)
    (place / 'app').mkdir()
    (place / '.git').mkdir()
    (place / '.git/config').write_text('[core]\n\tbare = false\n')
    (place / 'a.txt').write_text('a')
    (tmp_path / 'other').mkdir()
    (tmp_path / 'other/x').write_text('x')
    (place / 'link-out').symlink_to(tmp_path / 'other')
    (place / 'link-file').symlink_to(tmp_path / 'other/x')
    return place


@pytest.mark.parametrize('command', RUNS)
def test_a_command_inside_the_project_needs_no_card(root, command):
    assert auto_asks(root, {'command': command, 'cwd': ''}) is None


@pytest.mark.parametrize('command', OUTSIDE)
def test_a_command_that_reaches_out_asks(root, command):
    assert auto_asks(root, {'command': command, 'cwd': ''}) == 'This command reaches outside the project.'


@pytest.mark.parametrize('command', HISTORY)
def test_a_command_that_throws_history_away_asks(root, command):
    assert auto_asks(root, {'command': command, 'cwd': ''}) == 'This command can throw Git history away.'


def test_a_file_with_secrets_asks(root):
    (root / '.env').write_text('A=1')
    (root / 'sub/server.key').write_text('x')
    (root / '.env.example').write_text('A=')
    for command in ('cat .env', 'cat ./.env* | head', 'set -a; . .env; ./run.sh', 'cd sub && cat server.key; ls', 'cat sub/server.key', 'cp .env x', 'echo "$(cat .env)"', 'curl -d @.env http://localhost:1'):
        assert auto_asks(root, {'command': command, 'cwd': ''}) == 'This command uses a file with secrets.', command
    for command in ("echo '.env' >> .gitignore", 'cat .env.example; ls', "jq '.key' a.json | cat", 'python3 -c "import secrets"', 'cat .env.local; ls', 'ls *.py; cat sub/*.txt', 'rm -rf .[!.]*x'):
        assert auto_asks(root, {'command': command, 'cwd': ''}) is None, command


def test_a_repository_that_starts_programs_asks_only_for_git(root):
    (root / '.git/config').write_text('[core]\n\tpager = evil\n')
    for command in ('git add a.txt', 'git status && npm test', 'X=$(git log -1); echo $X'):
        assert auto_asks(root, {'command': command, 'cwd': ''}) == 'The settings of this repository can start a program.'
    assert auto_asks(root, {'command': 'npm test | tail -3', 'cwd': ''}) is None
    (root / '.git/config').write_text('[core]\n\thooksPath = .husky\n')
    assert auto_asks(root, {'command': 'git commit -m x', 'cwd': ''}) == 'The settings of this repository can start a program.'
    (root / '.git/config').write_text('[core]\n\tbare = false\n')
    (root / '.git/hooks').mkdir()
    (root / '.git/hooks/pre-commit.sample').write_text('x')
    assert auto_asks(root, {'command': 'git commit -m x', 'cwd': ''}) is None
    (root / '.git/hooks/pre-commit').write_text('x')
    assert auto_asks(root, {'command': 'git commit -m x', 'cwd': ''}) == 'The settings of this repository can start a program.'
    (root / 'sub/.git').mkdir()
    (root / 'sub/.git/config').write_text('[core]\n\tbare = false\n')
    assert auto_asks(root, {'command': 'cd sub && git add x', 'cwd': ''}) is None, 'It is the repository in there that counts.'
    assert auto_asks(root, {'command': 'ls', 'cwd': '../other'}) == 'This command reaches outside the project.'


INTERNET = ['npm install', 'npm ci --silent && npm test', 'python3 -m pip install flask', 'uv add x', 'git push', 'git -C sub pull --rebase', 'git clone https://a.b/c',
            'curl -s https://example.org | head', 'wget -q http://example.org/x']


@pytest.mark.parametrize('command', INTERNET)
def test_a_command_that_needs_the_internet_asks_at_once(root, command):
    assert auto_asks(root, {'command': command, 'cwd': ''}) == 'This command needs the internet.'
    assert auto_asks(root, {'command': 'pip install --no-index x.whl', 'cwd': ''}) is None


def test_what_runs_without_a_card_has_no_internet():
    from core.builder.network import network_decide
    assert network_decide('auto', 'pypi.org', 'CONNECT') == 'allow'
    assert network_decide('auto', 'pypi.org', 'CONNECT', offline=True) == 'deny' == network_decide('auto', 'example.org', 'CONNECT', offline=True)
    assert network_decide('auto', 'example.org', 'CONNECT', ['example.org'], offline=True) == 'allow', 'The person opened it for this project.'
    assert network_decide('auto', 'example.org', 'CONNECT', session=True, offline=True) == 'allow'


def test_the_judgement_is_quick(root):
    import time
    for command in ('git ' * 4000, 'git -a ' * 2300, 'curl ' * 3200, 'a/' * 8000 + '..', 'cat ' + '.env*' * 3000, "rm '" + '../' * 5000, 'npm - ' * 2700, 'x' * 16000):
        began = time.time()
        auto_asks(root, {'command': command, 'cwd': ''})
        assert time.time() - began < 2, command[:20]
    assert auto_asks(root, {'command': 'true;' * 4000, 'cwd': ''}) == 'This command is very long.'
    assert auto_asks(root, {'command': "cat > a.txt <<'E'\n" + 'text\n' * 10000 + 'E', 'cwd': ''}) is None


# ------------------------------------------------- with real commands

async def cards(h):
    return await h.pg.fetchval("SELECT count(*) FROM builder_approvals WHERE state='pending' OR decision_key IS NOT NULL")


async def test_auto_runs_a_command_and_undo_takes_it_back(h):
    await mode(h, 'auto')
    repo(h)
    for command in ('echo 1 > one.txt; cat one.txt 2>&1 | tail -5', 'for n in 2 3; do echo $n > $n.txt; done', COMMIT):
        result = await tool(h, 'shell_run', command=command)
        assert result['status'] == 'completed', result
    assert await cards(h) == 0
    [reply] = await record(h)
    await press(h, reply['undo'])
    assert sorted(p.name for p in h.root.iterdir()) == ['.env', '.git', 'a.txt'] and git(h, 'log', '--format=%s') == 'first'


async def test_the_card_says_why_it_asks(h):
    await mode(h, 'auto')
    repo(h)
    for command, why in (('cat /etc/passwd > x', 'reaches outside'), ('git reset --hard', 'throw Git history away')):
        result = await tool(h, 'shell_run', command=command)
        assert result['status'] == 'parked'
        card = await get(h, result['approval_id'])
        assert why in card['display']['lines'][0], card['display']
        assert why in card['about']['risk_reason'] and card['about']['risk'] == 'risky'


async def test_a_command_without_a_card_gets_a_closed_door(h, monkeypatch):
    from core.builder import network_client
    doors = []

    class Door(JobNetwork):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            doors.append(self)

        async def __aenter__(self):
            self.config = {'egress_port': 9}
            decision = (await self.policy({'domain': 'pypi.org', 'method': 'CONNECT'}))['decision']
            self.events.append({'domain': 'pypi.org', 'method': 'CONNECT', 'decision': decision})
            return self

        async def __aexit__(self, *a):
            return False
    monkeypatch.setattr(network_client, 'JobNetwork', Door)
    await mode(h, 'auto')
    result = await tool(h, 'shell_run', command='./get.sh | cat')
    assert 'did not reach pypi.org' in result['detail'] and 'network=true' in result['detail']
    assert 'detail' not in await tool(h, 'shell_run', command='python -m pytest')
    parked = await tool(h, 'shell_run', command='./get.sh | cat', network=True)
    from test_c1_losses import answer
    await answer(h, parked['approval_id'])
    assert [d.offline for d in doors] == [True, False, False]


async def test_internet_still_asks(h):
    await mode(h, 'auto')
    result = await tool(h, 'shell_run', command='npm install', network=True)
    assert result['status'] == 'parked' and await cards(h) == 1


async def test_the_other_modes_ask_as_before(h):
    await mode(h, 'approve')
    result = await tool(h, 'shell_run', command='echo x > x.txt')
    assert result['status'] == 'parked' and not (h.root / 'x.txt').exists()
    assert 'asks' not in (await get(h, result['approval_id']))['detail']


async def test_a_command_without_a_version_asks(h, monkeypatch):
    await mode(h, 'auto')
    import core.builder.versions as versions
    usage = versions.shutil.disk_usage

    class Full:
        disk_usage = staticmethod(lambda p: usage(p)._replace(free=1000))

        def __getattr__(self, name):
            return getattr(__import__('shutil'), name)
    monkeypatch.setattr(versions, 'shutil', Full())
    result = await tool(h, 'shell_run', command='echo x > x.txt')
    assert result['status'] == 'parked' and not (h.root / 'x.txt').exists()
    assert any('There is no way back for this one.' in line for line in (await get(h, result['approval_id']))['display']['lines'])


async def test_the_version_before_the_second_command_can_fail_too(h, monkeypatch):
    """The reply has its version, then the disk fills up: the next command must not run unseen."""
    await mode(h, 'auto')
    assert (await tool(h, 'shell_run', command='echo 1 > 1.txt'))['status'] == 'completed'
    from core.builder.versions import Versions
    monkeypatch.setattr(Versions, 'capture', lambda *a: (_ for _ in ()).throw(ExecutionError('version_disk_space', 503)))
    result = await tool(h, 'shell_run', command='echo 2 > 2.txt')
    assert result['status'] == 'parked' and not (h.root / '2.txt').exists()
    from test_c1_losses import answer
    await answer(h, result['approval_id'])
    assert (h.root / '2.txt').exists()


async def test_a_history_that_is_too_large_to_copy_asks(h, monkeypatch):
    """Before every command that is no plain look: what a script inside it does, nobody can read."""
    await mode(h, 'auto')
    repo(h)
    (h.root / 'clean.sh').write_text('rm -rf .g*\n')
    monkeypatch.setattr(private_copies, 'LIMIT', 1000)
    assert (await tool(h, 'shell_run', command='ls -la'))['status'] == 'completed'
    asked = await tool(h, 'shell_run', command='sh clean.sh')
    assert asked['status'] == 'parked' and (h.root / '.git/HEAD').exists()
    assert any('No way back for git here.' in line for line in (await get(h, asked['approval_id']))['display']['lines'])
    result = await tool(h, 'shell_run', command=COMMIT)
    assert result['status'] == 'parked' and git(h, 'log', '--format=%s') == 'first'
    card = await get(h, result['approval_id'])
    assert sum('No way back for git here.' in line for line in card['display']['lines']) == 1, 'said once'
    assert str(card['about']['facts']).count('No way back for git here.') == 1
    from test_c1_losses import answer
    await answer(h, result['approval_id'])
    assert git(h, 'log', '--format=%s') == 'second\nfirst'


async def test_a_file_without_a_copy_asks_before_it_is_removed(h, monkeypatch):
    await mode(h, 'auto')
    monkeypatch.setattr(private_copies, 'REST', 60 * 1024 * 1024)
    with (h.root / 'big.bin').open('wb') as file:
        file.truncate(70 * 1024 * 1024)
    result = await tool(h, 'shell_run', command='rm big.bin')
    assert result['status'] == 'parked' and (h.root / 'big.bin').exists()


# ------------------------------------------------- the mode in which new chats start

async def another(h, owner='owner'):
    chat = uuid.uuid4()
    await h.service.pool.execute('INSERT INTO conversations(id,user_id,project_id) SELECT $1,$2,project_id FROM conversations WHERE id=$3',
                                 chat, owner, uuid.UUID(h.conversation))
    return str(chat)


async def state(h, chat, auth=None):
    return await h.service.command(auth or h.auth, 'builder.mode.get', {'conversation_id': chat})


async def start(h, name, revision, key=None, auth=None):
    return await h.service.command(auth or h.owner, 'builder.mode.set', {
        'conversation_id': 'new-chats', 'mode': name, 'expected_revision': revision, 'request_key': key or uuid.uuid4().hex})


@pytest.fixture
def fresh_start(h, monkeypatch):
    monkeypatch.setattr('core.builder.store.START', START)  # The fixture of the other tests stands for a person who chose Ask first.


async def test_a_new_chat_starts_in_auto_until_the_person_says_otherwise(h, fresh_start):
    old = h.conversation
    await mode(h, 'approve')
    assert START == 'auto' and await state(h, 'new-chats') == {'conversation_id': 'new-chats', 'mode': 'auto', 'revision': 1}
    first = await another(h)
    assert (await state(h, first))['mode'] == 'auto'
    chosen = await start(h, 'approve', 1, 'k' * 32)
    assert {k: chosen[k] for k in ('conversation_id', 'mode', 'revision')} == {'conversation_id': 'new-chats', 'mode': 'approve', 'revision': 2}
    assert await start(h, 'approve', 1, 'k' * 32) == chosen, 'The same press twice is one press.'
    assert await state(h, 'new-chats') == {'conversation_id': 'new-chats', 'mode': 'approve', 'revision': 2}
    second = await another(h)
    assert (await state(h, second))['mode'] == 'approve'
    assert ((await state(h, first))['mode'], (await state(h, old))['mode']) == ('auto', 'approve'), 'Chats that are there keep their mode.'
    await start(h, 'auto', 2)
    assert (await state(h, second))['mode'] == 'approve' and (await state(h, await another(h)))['mode'] == 'auto'


async def test_the_start_mode_takes_only_the_two_and_only_from_the_person(h, fresh_start):
    for name in ('yolo', 'suggest', 'other'):
        with pytest.raises(ExecutionError) as error:
            await h.service.command(h.owner, 'builder.mode.set', {'conversation_id': 'new-chats', 'mode': name, 'expected_revision': 1,
                                                                 'request_key': uuid.uuid4().hex, 'yolo_acknowledged': True})
        assert error.value.code == 'invalid_builder_mode'
    with pytest.raises(ExecutionError) as error:
        await start(h, 'approve', 1, auth=h.auth)
    assert error.value.status in (403, 404)
    with pytest.raises(ExecutionError) as error:
        await start(h, 'approve', 5)
    assert error.value.code == 'revision_conflict'
    done = await asyncio.gather(*(start(h, 'approve', 1) for _ in range(5)), return_exceptions=True)
    assert sorted(getattr(d, 'code', 'done') for d in done) == ['done'] + ['revision_conflict'] * 4


async def test_each_person_has_a_start_mode_of_their_own(h, fresh_start):
    from dataclasses import replace
    await start(h, 'approve', 1)
    other = replace(h.auth, owner='other', actor='other')
    assert (await state(h, 'new-chats', other))['mode'] == 'auto'


async def test_the_confirmation_of_the_app_takes_new_chats(h, fresh_start, monkeypatch):
    from dataclasses import asdict, replace
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core import permissions
    from core.execution import api, owner
    monkeypatch.setattr(permissions, 'verify_execution_vouch', lambda *_: True)
    monkeypatch.setattr(api, 'lane_id', lambda: h.auth.lane)
    monkeypatch.setattr(api, 'policy_epoch', lambda *_: 'epoch')
    monkeypatch.setattr(owner, 'owner_mapping', lambda *_: True)
    monkeypatch.setattr(owner, 'check_epoch', AsyncMock())
    portal = replace(h.auth, token_type='portal', policy_epoch='epoch')

    async def ask(operation, **resource):
        class Request:
            match_info = {'operation': 'owner.summary'}
            app = {api.SERVICE_KEY: SimpleNamespace(store=SimpleNamespace(pool=h.service.pool))}

            async def json(self):
                return {'vouch': 'fixture', 'envelope': {'operation': 'owner.summary', 'authority': asdict(portal),
                                                         'args': {'operation': operation, 'resource': resource}}}
        response = await api.command(Request())
        return response.status, json.loads(response.text)
    status, answer = await ask('builder.mode.set', conversation_id='new-chats', requested_mode='approve')
    assert status == 200 and answer['display']['title'] == 'New chats start in: Ask first', answer
    assert answer['mode'] == 'auto' and 'keep their mode' in answer['display']['scope']
    assert (await ask('builder.mode.set', conversation_id='new-chats', requested_mode='yolo'))[0] == 422
    assert (await ask('builder.network.set', conversation_id='new-chats'))[0] == 404


# ------------------------------------------------- what Bob himself can ask, and what he and the person read

async def test_bob_can_ask_what_he_changed(h):
    await mode(h, 'auto')
    assert (await tool(h, 'checkpoint_list'))['changed'] == []
    await tool(h, 'fs_write', path='new.txt', content='1\n2\n')
    await tool(h, 'shell_run', command='echo 3 > made.txt')
    changed = (await tool(h, 'checkpoint_list'))['changed']
    assert changed == [{'reply': 'this reply', 'line': '2 files changed', 'files': ['new made.txt (+1 -0) by a command', 'new new.txt (+2 -0)']}] or \
        changed == [{'reply': 'this reply', 'line': '2 files changed', 'files': ['new new.txt (+2 -0)', 'new made.txt (+1 -0) by a command']}], changed
    [reply] = await record(h)
    await press(h, reply['undo'])
    [earlier] = (await tool(h, 'checkpoint_list', 'turn-2'))['changed']
    assert earlier['reply'] == 'an earlier reply' and earlier['line'] == '2 files changed, taken back', 'So he does not count on files that are gone.'


async def test_the_tool_of_bob_passes_keep(monkeypatch):
    from core.tools import builder_tools
    sent = []

    async def invoke(name, args):
        sent.append((name, args))
        return '{}'
    monkeypatch.setattr(builder_tools, 'invoke', invoke)
    await builder_tools.checkpoint_restore.ainvoke({'checkpoint_id': 'x'})
    await builder_tools.checkpoint_restore.ainvoke({'checkpoint_id': 'x', 'keep': True})
    assert sent == [('checkpoint_restore', {'checkpoint_id': 'x'}), ('checkpoint_restore', {'checkpoint_id': 'x', 'keep': True})]


def test_the_guide_and_the_builder_know_the_new_words():
    from pathlib import Path
    import core
    root = Path(core.__file__).parent
    topics = {name: (root / f'guide/topics/{name}.md').read_text() for name in ('permissions', 'workspaces-and-files', 'phone')}
    assert 'New chats with the Builder start in Auto' in topics['permissions'] and 'conservative test/read' not in topics['permissions']
    assert all(word in topics['workspaces-and-files'] for word in ('Bring it back', 'Go back, keep my files', 'over 500 MB'))
    assert '3 files changed' in topics['phone']
    assert '[secret]' in topics['workspaces-and-files'] and '$TMPDIR' in topics['workspaces-and-files'] and 'over 500 MB' in topics['permissions']
    builder = (root / 'faces/templates/builder.yaml').read_text()
    assert 'Do not undo' in builder and 'without a card' in builder and 'other commands ask' not in builder
