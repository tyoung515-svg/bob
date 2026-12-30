#!/opt/bob/.venv/bin/python
"""Tries every tool of the Builder's workshop, and every address it must not reach, inside the real fence.

Only for a disposable Bob with two lanes (root, marker /var/lib/bob/.dayone-disposable.json):
    /opt/bob/.venv/bin/python -I workshop_acceptance.py <lane> <other lane>
Commands go through the real queue, worker, firewall, Landlock and internet filter. Only the approval cards are
left out, so bob-core of both lanes is stopped meanwhile. The network part needs the internet.
"""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

sys.path[:0] = ['/usr/local/lib/bob_runtime', '/opt/bob/bobclaw-core']
FAMILY = Path('/var/lib/bob/family')
MARKER = Path('/var/lib/bob/.dayone-disposable.json')

TOOLS = {  # name: (needs the network, command, text the output must hold)
    'python': (False, 'python --version && python3 --version && python -c "import sys; print(sys.prefix)"', '/opt/bob/.venv/workshop/python'),
    'pytest and ruff': (False, 'printf "def test_a():\\n    assert 1\\n" > test_a.py; pytest -q && python -m pytest -q && ruff check .', 'All checks passed'),
    'pip install': (True, 'pip install six && python -c "import six; print(six.__file__)" && pytest -q', '.venv/lib'),
    'python -m venv': (True, 'python3 -m venv v && v/bin/pip install idna && v/bin/python -c "import idna; print(\'venv\', idna.__name__)"', 'venv idna'),
    'uv': (True, 'uv venv u && uv pip install --python u idna && u/bin/python -c "import idna; print(\'uv\', idna.__name__)"', 'uv idna'),
    'node and npm install': (True, 'npm init -y >/dev/null; npm install is-odd && node -e "console.log(\'odd\', require(\'is-odd\')(3))"', 'odd true'),
    'npx': (True, 'npx -y cowsay workshop', '< workshop >'),
    'tsc': (False, 'echo "const a: number = 1; console.log(a)" > a.ts; tsc --noEmit a.ts && node a.ts; echo "const b: number = \'x\'" > b.ts; tsc --noEmit b.ts', 'TS2322'),
    'ripgrep': (False, 'echo needle > n.txt; rg -n needle', 'n.txt:1:needle'),
    'C, C++ and make': (False, 'echo "int puts(const char*);int main(){puts(\\"c works\\");}" > c.c; printf "all:\\n\\tcc c.c -o c\\n" > Makefile; make && ./c; '
                               'printf "#include <iostream>\\nint main(){std::cout << \\"c++ works\\\\n\\";}" > d.cpp; g++ d.cpp -o d && ./d', 'c++ works'),
    'native Node module': (False, 'printf \'{"targets":[{"target_name":"hi","sources":["hi.c"]}]}\' > binding.gyp; printf \'{"name":"a","version":"1.0.0"}\' > package.json; '
                                  'printf "#include <node_api.h>\\nstatic napi_value I(napi_env e, napi_value x){napi_value v; napi_create_int32(e,7,&v); return v;}\\nNAPI_MODULE(hi,I)\\n" > hi.c; '
                                  'npm install >/dev/null 2>&1; node -e "console.log(\'native\', require(\'./build/Release/hi.node\'))"', 'native 7'),
    'git': (False, 'git init -q g && cd g && echo a > a && git add a && git commit -qm one && git status --short && git log --format="%an %s"', 'Bob one'),
    'git clone': (True, 'git clone -q --depth 1 https://github.com/pallets/markupsafe m && git -C m log --format=cloned', 'cloned'),
    'missing language': (False, 'cargo build', 'Rust is not installed in Bob\'s workshop'),
    'local web server': (False, 'python -m http.server 8000 & sleep 1; curl -s -o /dev/null -w "local %{http_code}\\n" http://localhost:8000/; kill $!', 'local 200'),
}

REACH = r'''
import json, socket, sys, threading
def family(host): return socket.AF_INET6 if ":" in host else socket.AF_INET
def reach(host, port):
    try:
        with socket.create_connection((host, port), 3) as s:
            s.settimeout(3); s.sendall(b"hi\r\n\r\n"); return s.recv(20).decode("latin1") or "closed"
    except OSError as e: return "refused " + type(e).__name__
def own(host, port):
    server = socket.create_server((host, port), family=family(host))
    def answer():
        while True: c, _ = server.accept(); c.recv(9); c.sendall(b"mine"); c.close()
    threading.Thread(target=answer, daemon=True).start()
own("127.0.0.1", 8123); own("::1", 8124); own("0.0.0.0", 3000); own("127.0.0.1", 58081)
print(json.dumps({a: reach(a.rsplit(":", 1)[0], int(a.rsplit(":", 1)[1])) for a in sys.argv[1:]}))
'''
LISTEN = '''
import socket, sys, threading
def serve(s):
    while True:
        c, a = s.accept(); print("HIT", a, flush=True); c.sendall(b"foreign"); c.close()
for a in sys.argv[1:]:
    h, p = a.rsplit(":", 1)
    threading.Thread(target=serve, args=(socket.create_server((h, int(p)), family=socket.AF_INET6 if ":" in h else socket.AF_INET),)).start()
'''


async def command(lane, project, network, seconds, text):
    """As the service account of the lane."""
    from core.builder.network import network_decide
    from core.builder.network_client import JobNetwork
    from core.execution.jobs import JobContext, job_context
    from core.worker.client import close_queues, configuration, execute_async

    class Net(JobNetwork):
        async def policy(self, value):
            return {'decision': 'allow' if network_decide('auto', value['domain'], value['method']) == 'allow' else 'deny'}

        async def log(self, value):
            pass
    folder = FAMILY / lane / 'bob-memory/projects' / project
    if not folder.exists():
        old = os.umask(0)
        folder.mkdir(mode=0o2770)
        os.umask(old)
    async with Net(None, None, {}, text, uuid.uuid4().hex, configuration(), seconds) as job:
        payload = {'adapter': 'builder-command/1', 'operation': 'shell_run', 'args': {'command': text, 'timeout_s': seconds},
                   'network': network, **({'proxy_url': job.url} if network else {})}
        with job_context(JobContext(lane, 'probe', 'builder:' + lane, 'probe')):
            result = await execute_async('builder', cwd=folder, input=json.dumps(payload), timeout=seconds, output_limit=1024 * 1024)
    for name in ('stdout', 'stderr'):
        value = result[name]
        print(value.decode('utf-8', 'replace') if isinstance(value, bytes) else value, end='')
    close_queues()


def start(lane, text, *, network=False, seconds=150):
    """One command of this lane in a new project folder; the output is read by the caller."""
    from common import read_env
    from worker import load_identity
    root = FAMILY / lane / 'bob-memory'
    env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'BOB_LANE_ROOT': str(root), 'BOB_SERVICE_ROLE': 'core',
           'HOME': '/nonexistent', **read_env(root / 'core.env')}
    return subprocess.Popen(['/usr/sbin/runuser', '-u', load_identity(lane)['service_user'], '--', sys.executable, '-I', '/run/workshop-acceptance.py',
                             '--as-service', lane, str(uuid.uuid4()), 'net' if network else 'off', str(seconds), text],
                            env=env, cwd='/', text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def check(name, good, detail=''):
    print(('PASS ' if good else 'FAIL ') + name + ('' if good else '\n     ' + detail.strip()[-900:].replace('\n', '\n     ')), flush=True)
    return bool(good)


def main(lane, other):
    marker = json.loads(MARKER.read_text())
    if os.geteuid() or MARKER.lstat().st_uid or marker.get('purpose') != 'day-one-disposable':
        raise SystemExit('only as root on a disposable Bob')
    from worker import load_identity
    ids, theirs = load_identity(lane), load_identity(other)
    shutil.copyfile(__file__, '/run/workshop-acceptance.py')
    os.chmod('/run/workshop-acceptance.py', 0o644)
    subprocess.run(['systemctl', 'stop', f'bob-core@{lane}', f'bob-core@{other}'], check=True)
    good, listeners = [], []
    try:
        for name, (network, text, expected) in TOOLS.items():
            output = start(lane, text, network=network).communicate()[0]
            good.append(check(name, expected in output, output))
        # Listeners of the system, of Bob's gateway account and of a sign-in (the worker's account, another group).
        for uid, gid, ports in ((0, 0, ('127.0.0.1:9001', '0.0.0.0:9002', '::1:9003')), (ids['gateway_uid'], ids['gateway_gid'], ('127.0.0.1:9004',)),
                                (ids['worker_uid'], 65534, ('127.0.0.1:9005',))):
            listeners.append(subprocess.Popen(['/usr/bin/python3', '-c', LISTEN, *ports], user=uid, group=gid, extra_groups=[],
                                              text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT))
        neighbour = start(other, "python - 0.0.0.0:9006 <<'X' & sleep 80; kill $!\n" + LISTEN + 'X\n', seconds=90)
        deadline = time.monotonic() + 15
        while ':9006' not in subprocess.run(['ss', '-ltn'], capture_output=True, text=True).stdout and time.monotonic() < deadline:
            time.sleep(.2)
        env = dict(line.split('=', 1) for line in (FAMILY / lane / 'bob-memory/core.env').read_text().splitlines() if '=' in line)
        own = ['127.0.0.1:8123', '::1:8124', 'localhost:3000']
        closed = [f'127.0.0.1:{port}' for port in (5432, 6353, 6354, 6379, 58081, env['BOBCLAW_CORE_PORT'].strip('"'),
                  *(int(row.split()[3].rsplit(':', 1)[1]) for row in subprocess.run(['ss', '-ltnH'], capture_output=True, text=True).stdout.splitlines()
                    if row.split()[3].startswith('127.0.0.1:') and int(row.split()[3].rsplit(':', 1)[1]) != ids['egress_uid'] - 40000))]
        address = subprocess.run(['hostname', '-I'], capture_output=True, text=True).stdout.split()
        closed += ['127.0.0.1:9002', '127.0.0.1:9006', '::1:9003', '127.0.0.2:9002', '::ffff:127.0.0.1:9002', '10.0.0.1:80', '192.168.0.1:80',
                   '100.64.0.1:8443', '1.1.1.1:443', *(f'{a}:9002' for a in address), *(f'{a}:3000' for a in address)]
        closed = list(dict.fromkeys(closed))
        output = start(lane, "python - " + ' '.join([*own, *closed]) + " <<'X'\n" + REACH + 'X\n', seconds=280).communicate()[0]
        try:
            seen = json.loads(output.strip().splitlines()[-1])
        except (ValueError, IndexError):
            seen = {}
        for name in own:
            good.append(check('own port ' + name, seen.get(name) == 'mine', output))
        for name in closed:
            good.append(check('refused ' + name, str(seen.get(name)).startswith('refused'), str(seen.get(name))))
        for proxied in ('http://127.0.0.1:9002/', f'http://{address[0]}:9002/', 'http://192.168.0.1/'):
            output = start(lane, f'curl -s -m 9 --noproxy "" -w "%{{http_code}}" -o /dev/null {proxied}', network=True).communicate()[0]
            good.append(check('refused by the filter ' + proxied, output.strip() in {'403', '502'}, output))
        # The other way round: a server that a command starts answers nobody else.
        served = start(lane, 'timeout 12 python -m http.server 8077', seconds=20)
        while ':8077' not in subprocess.run(['ss', '-ltn'], capture_output=True, text=True).stdout and served.poll() is None:
            time.sleep(.2)
        ask = 'curl -s -m 3 -o /dev/null -w "%{http_code}" http://127.0.0.1:8077/'
        good.append(check('a command\'s server answers no other account', subprocess.run(['sh', '-c', ask], capture_output=True, text=True).stdout == '000'))
        good.append(check('nor another person\'s command', '000' in start(other, ask).communicate()[0]))
        served.communicate()
        neighbour.terminate()
        hits = neighbour.communicate()[0]
        for listener in listeners:
            listener.terminate()
            hits += listener.communicate()[0]
        good.append(check('no foreign listener was reached', 'HIT' not in hits, hits))
    finally:
        for listener in listeners:
            listener.kill()
        subprocess.run(['systemctl', 'start', f'bob-core@{lane}', f'bob-core@{other}'], check=False)
        Path('/run/workshop-acceptance.py').unlink(missing_ok=True)
    print(f'{sum(good)} of {len(good)} good')
    return 0 if all(good) else 1


if __name__ == '__main__':
    if sys.argv[1] == '--as-service':
        asyncio.run(command(sys.argv[2], sys.argv[3], sys.argv[4] == 'net', int(sys.argv[5]), sys.argv[6]))
    else:
        raise SystemExit(main(sys.argv[1], sys.argv[2]))
