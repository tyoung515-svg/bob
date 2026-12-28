"""The source-only staging context must be readable under a restrictive umask."""
import os, shutil, stat, subprocess
from pathlib import Path
import pytest

RUNTIME = Path(__file__).resolve().parents[1]
FAKE_DOCKER = r'''#!/usr/bin/env bash
if [[ $1 == build ]]; then
    ctx=${@: -1}
    { stat -c '%a %n' "$ctx" "$ctx/deploy/runtime/Containerfile" "$ctx/deploy/runtime/lib/x.py" "$ctx/deploy/runtime/bin/run"; } > "$FAKE_RECORD"
    exit 7
fi
exit 0
'''


def _repo(tmp_path):
    repo = tmp_path / 'repo'
    for rel, mode in {'deploy/runtime/Containerfile': 0o644, 'deploy/runtime/lib/x.py': 0o644, 'deploy/runtime/bin/run': 0o755,
                      'bobclaw-core/a.py': 0o644, 'bobclaw-gateway/a.py': 0o644, 'portal-broker/a.py': 0o644,
                      'migrations/1.sql': 0o644, 'init.sql': 0o644, 'LICENSE': 0o644, 'NOTICE': 0o644,
                      '.secrets/bobclaw.env.example': 0o644, 'bobclaw-telegram/bobclaw_telegram/__init__.py': 0o644,
                      'bobclaw-telegram/requirements-runtime.txt': 0o644,
                      'bobclaw-phone/bobclaw_phone/__main__.py': 0o644,
                      'bobclaw-phone/requirements-runtime.txt': 0o644}.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('x\n')
        path.chmod(mode)
    shutil.copytree(RUNTIME, repo / 'deploy/runtime', dirs_exist_ok=True, ignore=shutil.ignore_patterns('tests', '__pycache__'))
    env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@x', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@x'}
    for cmd in (['init', '-q'], ['add', '-A'], ['commit', '-qm', 'x']):
        subprocess.run(['git', '-C', str(repo), *cmd], check=True, env=env)
    return repo


@pytest.mark.parametrize('mask', ['077', '022'])
def test_archive_staging_is_world_readable_public_source_under_any_umask(tmp_path, mask):
    repo = _repo(tmp_path)
    bin_dir = tmp_path / 'fakebin'
    bin_dir.mkdir()
    (bin_dir / 'docker').write_text(FAKE_DOCKER)
    (bin_dir / 'docker').chmod(0o755)
    record = tmp_path / 'record'
    env = {**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}', 'FAKE_RECORD': str(record)}
    result = subprocess.run(['bash', '-c', f'umask {mask}; exec bash "$1" test-v', 'x', str(repo / 'deploy/runtime/build.sh')],
                            env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 7, result.stderr[-500:]
    modes = {line.split(' ', 1)[1].rsplit('/', 1)[-1]: int(line.split()[0], 8) for line in record.read_text().splitlines()}
    for name, mode in modes.items():
        assert mode & stat.S_IROTH, f'{name} staged unreadable: {oct(mode)}'
    assert modes['run'] & stat.S_IXOTH
    assert not any(m & stat.S_IWOTH for m in modes.values()), 'no world-writable staging'
    # git archive's default is 0664 for every source file, kept by tar when root builds.
    assert not any(m & stat.S_IWGRP for m in modes.values()), f'group-writable staging: {modes}'


def test_the_image_does_not_trust_the_modes_of_its_build_context():
    lines = (RUNTIME / 'Containerfile').read_text().splitlines()
    copy = lines.index('COPY . /opt/bob/')
    step = next(line for line in lines[copy + 1:] if line.startswith('RUN '))
    assert 'chown -R root:root /opt/bob' in step and 'chmod -R go-w /opt/bob' in step
    assert 'tar.umask=0022' in (RUNTIME / 'build.sh').read_text()


LISTING_DOCKER = r"""#!/usr/bin/env bash
if [[ $1 == build ]]; then
    ctx=${@: -1}
    (cd "$ctx" && find . -type f | sort) > "$FAKE_RECORD"
    exit 7
fi
exit 0
"""


@pytest.mark.parametrize('worktree', ['0', '1'])
def test_the_phone_service_the_image_installs_and_runs_is_staged(tmp_path, worktree):
    """The Containerfile installs bobclaw-telegram's requirements and the two phone units run its package."""
    repo = _repo(tmp_path)
    env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@x', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@x'}
    for rel in ('bobclaw-telegram/bobclaw_telegram/__main__.py', 'bobclaw-telegram/bobclaw_telegram/phone_surface.py',
                'bobclaw-telegram/requirements-runtime.txt', 'bobclaw-telegram/requirements.txt',
                'bobclaw-telegram/README.md', 'bobclaw-telegram/tests/test_x.py', 'bobclaw-discord/bot.py'):
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('x\n')
    for cmd in (['add', '-A'], ['commit', '-qm', 'phone']):
        subprocess.run(['git', '-C', str(repo), *cmd], check=True, env=env)
    bin_dir = tmp_path / 'fakebin'
    bin_dir.mkdir()
    (bin_dir / 'docker').write_text(LISTING_DOCKER)
    (bin_dir / 'docker').chmod(0o755)
    record = tmp_path / 'record'
    result = subprocess.run(['bash', str(repo / 'deploy/runtime/build.sh'), 'test-v'], capture_output=True, text=True, timeout=60,
                            env={**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}', 'FAKE_RECORD': str(record),
                                 'BOB_RUNTIME_WORKTREE': worktree})
    assert result.returncode == 7, result.stderr[-500:]
    staged = set(record.read_text().split())
    for needed in ('./bobclaw-phone/bobclaw_phone/__main__.py', './bobclaw-phone/requirements-runtime.txt',
                   './bobclaw-telegram/bobclaw_telegram/__main__.py', './bobclaw-telegram/bobclaw_telegram/phone_surface.py',
                   './bobclaw-telegram/requirements-runtime.txt'):
        assert needed in staged, f'the image would be built without {needed}; the phone units could not start'
    for kept_out in ('./bobclaw-telegram/tests/test_x.py', './bobclaw-telegram/README.md', './bobclaw-telegram/requirements.txt',
                     './bobclaw-discord/bot.py'):
        assert kept_out not in staged, f'{kept_out} must not be shipped in the image'
    containerfile = (RUNTIME / 'Containerfile').read_text()
    for line in containerfile.splitlines():
        for word in line.split():
            if word.startswith('/opt/bob/bobclaw-') and word.endswith('.txt'):
                assert '.' + word[len('/opt/bob'):] in staged or word.split('/')[3] in {'bobclaw-core', 'bobclaw-gateway'}, \
                    f'the Containerfile installs {word}, which the build does not stage'
