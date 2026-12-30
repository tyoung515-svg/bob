"""bob-health reads what a core says about itself, not only that it answers."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

RUNTIME = Path(__file__).resolve().parents[1]
HALF = {'status': 'starting', 'ready': False, 'waiting_for': ['storage']}


@pytest.fixture
def health(tmp_path, monkeypatch):
    (tmp_path / '.firstboot-complete').touch()
    lane = tmp_path / 'robin/core.env'
    lane.parent.mkdir()
    monkeypatch.setitem(sys.modules, 'common', SimpleNamespace(require_root=lambda: None, read_env=lambda path: {
        'BOBCLAW_CORE_PORT': '1', 'BOBCLAW_GATEWAY_PORT': '2'}))
    monkeypatch.setitem(sys.modules, 'lane', SimpleNamespace(DATA=tmp_path, lanes=lambda: [('robin', lane)], units=lambda name: []))
    spec = importlib.util.spec_from_file_location('half_start_health', RUNTIME / 'lib/health.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def answers():
    said = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(said['body']).encode())

        def log_message(self, *_):
            pass
    server = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield lambda body: said.update(body=body) or str(server.server_port)
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize('body, healthy', [({'status': 'ok'}, True), ({'status': 'ok', 'service': 'bobclaw-gateway'}, True),
                                           ([], True), (HALF, False)])
def test_only_a_half_start_counts_as_ill(health, answers, body, healthy):
    found = health.endpoint(answers(body))
    assert found['healthy'] is healthy and found['status'] == 200 and found['body'] == body


@pytest.mark.parametrize('core, code', [({'status': 'ok'}, 0), (HALF, 1)])
def test_bob_health_fails_while_one_bob_is_half_open(health, answers, monkeypatch, capsys, core, code):
    real = health.endpoint
    monkeypatch.setattr(health, 'endpoint', lambda port: real(answers(core if port == '1' else {'status': 'ok'})))
    monkeypatch.setattr(health, 'unit_status', lambda name: {'name': name, 'ActiveState': 'active', 'query_ok': True})
    monkeypatch.setattr(health, 'embedder_status', lambda unit: {'status': 'ready'})
    monkeypatch.setattr(health.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout='[]'))
    assert health.main() == code
    report = json.loads(capsys.readouterr().out)
    assert report['healthy'] is (code == 0) and report['lanes']['robin']['core']['body'] == core
