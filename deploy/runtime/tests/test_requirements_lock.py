"""What runs is what was tested: one lock for the image and the tests, and no download at a core start."""
import os
from pathlib import Path
import re
import subprocess
import sys

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[3]
LOCK = ROOT / 'deploy/runtime/requirements.lock'
WANTED = ('bobclaw-core/requirements.txt', 'bobclaw-gateway/requirements.txt',
          'bobclaw-telegram/requirements-runtime.txt', 'bobclaw-phone/requirements-runtime.txt')


def name(value):
    return re.sub(r'[-_.]+', '-', value).lower()


def test_the_lock_holds_every_library_bob_asks_for_with_a_checksum():
    entries = re.findall(r'^([A-Za-z0-9_.-]+)==(\S+)((?: \\\n    --hash=sha256:[0-9a-f]{64})+)$', LOCK.read_text(), re.M)
    locked = {name(package): version for package, version, _ in entries}
    # No line is anything else: no range, no address, no package without a checksum.
    assert len(entries) == len(re.findall(r'^[^#\s]', LOCK.read_text(), re.M)) > 100
    for file in WANTED:
        for line in (ROOT / file).read_text().splitlines():
            if line := line.partition('#')[0].strip():
                wanted = Requirement(line)
                assert wanted.specifier.contains(locked[name(wanted.name)]), f'{line} in {file}: make the lock again (README.md)'


def test_the_image_installs_only_the_lock():
    image = (ROOT / 'deploy/runtime/Containerfile').read_text()
    assert [line.strip(' &\\') for line in image.splitlines() if 'pip install' in line] == [
        'uv pip install --python /opt/bob/.venv/bin/python --require-hashes -r /opt/bob/deploy/runtime/requirements.lock',
        'uv pip install --python /opt/bob/.venv/workshop/python/bin/python --require-hashes -r /opt/bob/deploy/runtime/workshop/python.lock']


def test_core_counts_words_without_internet_or_an_old_copy(tmp_path):
    env = {key: value for key, value in os.environ.items() if key not in ('TIKTOKEN_CACHE_DIR', 'DATA_GYM_CACHE_DIR')}
    code = ("import socket\n"
            "def offline(*a, **k): raise OSError('no internet')\n"
            "socket.getaddrinfo = socket.socket.connect = offline\n"
            "from core.memory.parser import _count_tokens\n"
            "print(_count_tokens('Bob starts without the internet.'))\n")
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=60,
                            env={**env, 'TMPDIR': str(tmp_path), 'PYTHONPATH': str(ROOT / 'bobclaw-core')})
    assert result.returncode == 0, result.stderr[-1500:]
    assert result.stdout.strip() == '6'
    assert not list(tmp_path.iterdir())
