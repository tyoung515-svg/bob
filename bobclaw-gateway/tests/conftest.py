"""Existing gateway tests exercise the explicit deployment fixture."""
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

os.environ.setdefault("BOB_ROSTER_FILE", str(Path(__file__).resolve().parents[2] / "bobclaw-core/tests/fixtures/deployment/roster.yaml"))

# Explicit synthetic deployment values for legacy regression contracts.
os.environ.setdefault("BOB_FAMILY_ROOT", "/var/lib/example/family")
os.environ.setdefault("BOB_DEFAULT_OWNER", "dad")
os.environ.setdefault("BOB_MEMORY_OWNERS", "dad,robin,sam,alex,shared")
os.environ.setdefault("BOB_SPS_LANE_ROOT", "/var/lib/example/work")

_KNOWN_FAILURES = frozenset(
    Path(__file__).with_name("known_failures.txt").read_text(encoding="utf-8").splitlines())


def pytest_collection_modifyitems(items):
    """Mark the tests listed in ``known_failures.txt`` as expected failures."""
    known = pytest.mark.xfail(reason="listed in tests/known_failures.txt", strict=False)
    for item in items:
        if item.nodeid in _KNOWN_FAILURES:
            item.add_marker(known)


@pytest.fixture(autouse=True)
def pc_app_on_this_machine(monkeypatch):
    """The older PC tests cover Bob and the PC app on one machine. Tests of the server connection undo this."""
    from core.execution import pc_link
    monkeypatch.setattr(pc_link, 'server_install', lambda: False)
    pc_link.LIVE.clear()
    yield
    pc_link.LIVE.clear()


@pytest.fixture
def channel_control(tmp_path, monkeypatch):
    """Publish test controls with a chosen POSIX owner, without requiring chown."""
    from core import channel_state

    monkeypatch.setattr(channel_state, 'CONTROLS', tmp_path)
    owners = {}

    def fstat(fd):
        info = os.fstat(fd)
        key = (info.st_dev, info.st_ino)
        if key not in owners:
            return info
        fields = list(info)
        fields[stat.ST_UID] = owners[key]
        return os.stat_result(fields)

    if os.name == 'posix':
        # Keep the override local to channel_state and the files published below.
        monkeypatch.setattr(channel_state, 'os', SimpleNamespace(
            name=os.name, environ=os.environ, fstat=fstat))

    def publish(kind, generation, approvals='decide', *, uid=0):
        path = channel_state.control_path('owner', kind)
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({'enrolled': True, 'generation': generation,
                                    'approvals': approvals}), encoding='utf-8')
        if os.name == 'posix':
            path.chmod(0o600)
            info = path.stat()
            owners[info.st_dev, info.st_ino] = uid
        return path

    return publish


@pytest.fixture(params=['telegram', 'discord'])
def claims(channel_control, monkeypatch, request):
    import auth
    import channel_auth
    from core import credential_state

    kind = request.param
    monkeypatch.setenv('BOB_DEFAULT_OWNER', 'owner')
    monkeypatch.setenv('BOB_OWNER_WORK_APPROVAL', 'signed_in_user')
    monkeypatch.setattr(credential_state, 'enabled', lambda: False)
    monkeypatch.setattr(credential_state, 'require_loaded', lambda: None)
    path = channel_control(kind, 'generation')
    token = channel_auth.create_channel_token('owner', {'may_touch': [], 'may_not_touch': []}, kind, 'decide', 'generation')
    return token, auth.decode_access_token(token), path.parent
