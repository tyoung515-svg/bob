"""Server installs that use the host's embedder on 127.0.0.1:58081 (bob-embedder external)."""
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

RUNTIME = Path(__file__).resolve().parents[1]
ROOT = RUNTIME.parents[1]
sys.path.insert(0, str(RUNTIME / 'lib'))
sys.path.insert(0, str(ROOT / 'bobclaw-core'))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def helper(tmp_path, monkeypatch):
    module = load('ex_embedder', RUNTIME / 'lib/embedder.py')
    (tmp_path / 'etc').mkdir()
    for name, value in dict(CONFIG=tmp_path / 'etc', DATA=tmp_path / 'data', STATE=tmp_path / 'state',
                            DROPIN=tmp_path / 'unit/selection.conf',
                            EXTERNAL=tmp_path / 'etc/embedder-external').items():
        monkeypatch.setattr(module, name, value)
    calls = []
    monkeypatch.setattr(module, 'run', lambda *a, **kw: calls.append(a) or SimpleNamespace(returncode=0, stdout='inactive'))
    monkeypatch.setattr(module, 'total_ram_gb', lambda: 8)
    module.configure_build({})
    module.publish_selection('4b', module.catalog()['4b'])
    module.calls = calls
    return module


def serve(monkeypatch, module, *, health='ok', dims=2560):
    def http_json(path, *, port=6353):
        assert port == 58081 and path == '/health'
        if health is None:
            raise OSError('refused')
        return {'status': health}

    class Response:
        def __init__(self, body): self.body = body
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): return self.body

    class Opener:
        def open(self, request, timeout):
            assert request.full_url == 'http://127.0.0.1:58081/v1/embeddings'
            assert json.loads(request.data)['model'] == 'qwen3-embedding-4b'
            return Response(json.dumps({'data': [{'embedding': [0.0] * dims}]}).encode())

    monkeypatch.setattr(module, 'http_json', http_json)
    monkeypatch.setattr(module, 'build_opener', lambda *a: Opener())


def test_external_on_requires_a_matching_server_then_marks_and_stops_the_unit(helper, monkeypatch):
    m = helper
    serve(monkeypatch, m, dims=1024)
    with pytest.raises(m.SetupError, match='2560 dimensions'):
        m.set_external(True)
    assert not m.external()
    serve(monkeypatch, m)
    result = m.set_external(True)
    assert m.external() and result['ready'] and result['external']
    assert ('systemctl', 'stop', 'bob-embedder.service') in m.calls
    assert json.loads(m.EXTERNAL.read_text())['model'] == '4b'


def test_status_reports_the_external_server_not_the_packaged_unit(helper, monkeypatch):
    m = helper
    serve(monkeypatch, m)
    m.set_external(True)
    assert m.status()['ready'] is True
    serve(monkeypatch, m, health=None)
    assert m.status()['ready'] is False
    m.set_external(False)
    assert not m.external()


def test_packaged_unit_is_skipped_while_external():
    unit = (RUNTIME / 'systemd/bob-embedder.service').read_text()
    assert 'ConditionPathExistsGlob=!/etc/bob/embedder-external' in unit
    # selection.conf resets ConditionPathExists=; the external guard must use another condition type.
    assert 'ConditionPathExists=!/etc/bob/embedder-external' not in unit


def test_health_reports_external_ready_and_failed(helper, monkeypatch):
    health = load('ex_health', RUNTIME / 'lib/health.py')
    monkeypatch.setitem(sys.modules, 'embedder', helper)
    serve(monkeypatch, helper)
    helper.set_external(True)
    ready = health.embedder_status({'ActiveState': 'inactive', 'query_ok': True})
    assert ready['ready'] and ready['status'] == 'ready' and ready['external']
    serve(monkeypatch, helper, dims=1024)
    failed = health.embedder_status({'ActiveState': 'inactive', 'query_ok': True})
    assert not failed['ready'] and failed['status'] == 'failed'
