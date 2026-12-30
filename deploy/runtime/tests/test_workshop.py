"""The workshop's tools: pinned downloads, starters, local ports, the memory setting. The real thing is tried by workshop_acceptance.py."""
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
RUNTIME = ROOT / 'deploy/runtime'
WORKSHOP = RUNTIME / 'workshop'
sys.path[:0] = [str(RUNTIME / 'lib'), str(ROOT / 'bobclaw-core')]
IDS = {'lane': 'anna', 'lane_id': 'aaa', 'worker_uid': 61001, 'worker_gid': 992, 'egress_port': 21004}


def test_every_download_has_a_version_a_checksum_a_licence_and_a_secure_address():
    rows = [line.split() for line in (WORKSHOP / 'pins.txt').read_text().splitlines() if line and not line.startswith('#')]
    assert {'node', 'typescript', 'ripgrep', 'make'} <= {row[0] for row in rows} and len({row[0] for row in rows}) == len(rows)
    for name, version, sha, licence, address in rows:
        assert re.fullmatch('[0-9a-f]{64}', sha) and licence and address.startswith('https://'), name
        assert version.split(':')[-1] in address.replace('%2b', '+'), name
    locked = (WORKSHOP / 'python.lock').read_text()
    for wanted in re.findall(r'^\w+==\S+$', (WORKSHOP / 'requirements.txt').read_text(), re.M):
        assert wanted + ' \\\n' in locked
    assert locked.count('==') <= locked.count('--hash=sha256:')


def test_the_tools_travel_inside_bobs_own_folder():
    text = (RUNTIME / 'Containerfile').read_text()
    assert 'COPY --from=workshop /opt/bob/.venv/workshop/ /opt/bob/.venv/workshop/' in text
    assert 'uv pip install --python /opt/bob/.venv/workshop/python/bin/python --require-hashes' in re.sub(r'\s*\\\n\s*', ' ', text)


def test_local_ports_are_checked_at_both_ends_and_bobs_ports_stay_closed():
    import worker
    text = worker.local_port_rules(IDS, {7835, 8902, 12345})
    chain = text.split('chain local {', 1)[1].split('}\n}', 1)[0]
    accepts = [line for line in chain.splitlines() if line.endswith('accept')]
    assert accepts and all('meta skuid 61001 meta skgid 992' in line for line in accepts)
    opening = [line for line in accepts if 'ct mark set' in line]
    assert len(opening) == 2 and all(('ip daddr 127.0.0.1 ' in line or 'ip6 daddr ::1 ' in line) for line in opening)
    closed = re.search(r'tcp dport != \{ (.*?) \}', opening[0])[1].split(', ')
    for port in (5432, 6353, 6354, 6379, 7835, 8902, 12345, 21004, 25000, 58081):
        assert any(int(low) <= port <= int(high or low) for low, _, high in (row.partition('-') for row in closed)), port
    for answer in ('meta skuid != 61001 reject', 'meta skgid != 992 reject', '(syn | ack) == (syn | ack) reject'):
        assert answer in chain
    # The jump comes before the worker's own chain, which itself stays what the update checks.
    assert text.rstrip().endswith('insert rule inet bob_w_aaa output oifname "lo" meta l4proto tcp jump local')
    assert 'jump local' not in worker.nft_rules(IDS)


def test_what_shares_the_workers_account_opens_no_local_port():
    turn = (RUNTIME / 'systemd/bob-claude-turn@.service').read_text()
    assert 'SystemCallFilter=~listen\n' in turn and 'SystemCallErrorNumber=EPERM' in turn
    model = (RUNTIME / 'lib/model.py').read_text()
    setup = model.split('def claude_setup_options', 1)[1].split('\ndef ', 1)[0]
    assert "'group': NOGROUP" in setup and 'with claude_setup_options(' in model.split('def claude_login_process', 1)[1].split('\ndef ', 1)[0]


@pytest.mark.parametrize('value,good', [('4G', '4G'), (' 1500m ', '1500M'), ('512M', '512M'), ('100M', None), ('0G', None),
                                        ('4', None), ('4G; reboot', None), ('infinity', None), ('9999999M', None)])
def test_memory_size(value, good):
    import worker
    if good:
        assert worker.memory_size(value) == good
    else:
        with pytest.raises(ValueError, match='at least 512M'):
            worker.memory_size(value)


@pytest.mark.parametrize('text,expected', [('', '2G'), ('BOB_WORKSHOP_MEMORY="4G"\n', '4G'), ('BOB_WORKSHOP_MEMORY=lots\n', '2G')])
def test_the_memory_setting_reaches_the_workers_unit(monkeypatch, tmp_path, text, expected):
    import common
    import worker
    monkeypatch.setattr(common, 'DATA', tmp_path)
    file = tmp_path / 'family/anna/bob-memory/lane.env'
    file.parent.mkdir(parents=True)
    file.write_text(text)
    calls = []
    monkeypatch.setattr(worker.subprocess, 'run', lambda argv, **_: calls.append(argv))
    assert worker.memory_limit(IDS) == expected
    assert calls == [['systemctl', 'set-property', '--runtime', 'bob-worker@aaa.service', 'MemoryMax=' + expected]]
    assert 'MemoryMax=' + worker.MEMORY in (RUNTIME / 'systemd/bob-worker@.service').read_text().splitlines()


@pytest.fixture
def workshop(tmp_path):
    """The starters with this Python in the place of the installed one."""
    folder = tmp_path / 'workshop'
    (folder / 'bin').mkdir(parents=True)
    (folder / 'python/bin').mkdir(parents=True)
    (folder / 'python/bin/python').write_text('#!/bin/sh\necho "own python: $*"\nif [ "$2" = venv ]; then for t; do :; done; '
                                              'mkdir -p "$t/bin" "$t/lib/python3.13/site-packages"; cp "$0" "$t/bin/python"; fi\n')
    (folder / 'python/bin/python').chmod(0o755)
    for name in ('python', 'pip', 'pytest'):
        (folder / 'bin' / name).write_text((WORKSHOP / 'bin' / name).read_text().replace('/opt/bob/.venv/workshop', str(folder)))
        (folder / 'bin' / name).chmod(0o755)
    project = tmp_path / 'project'
    project.mkdir()

    def run(*argv, cwd=project):
        env = {'PATH': f'{folder}/bin:/usr/bin:/bin', 'BOB_PROJECT': str(project)}
        return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True).stdout
    run.project, run.folder = project, folder
    return run


@pytest.mark.skipif(os.name == 'nt', reason='shell starters')
def test_python_and_pip_belong_to_the_project(workshop):
    assert workshop('python', 'x.py') == 'own python: x.py\n'
    assert '-m pip list' in workshop('pip', 'list') and not (workshop.project / '.venv').exists()
    out = workshop('python', '-m', 'pip', 'install', 'six')
    target = workshop.project / '.venv'
    assert f'-m venv --without-pip {target}' in out and f'-m pip --python {target}/bin/python install six' in out
    assert (target / 'lib/python3.13/site-packages/bob-workshop.pth').read_text() == f'{workshop.folder}/python/lib/python3.13/site-packages\n'
    (target / 'bin/python').write_text('#!/bin/sh\necho "project python: $*"\n')
    (workshop.project / 'sub').mkdir()
    for cwd in (workshop.project, workshop.project / 'sub'):
        assert workshop('python', 'x.py', cwd=cwd) == 'project python: x.py\n'
        assert workshop('pytest', '-q', cwd=cwd) == f'project python: {workshop.folder}/etc/pytest-start -q\n'
        assert f'--python {target}/bin/python install idna' in workshop('pip', 'install', 'idna', cwd=cwd)
