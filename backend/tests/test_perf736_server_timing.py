"""Disposable benchmark ASGI timing captures complete responses without secrets."""
import asyncio
import pytest


def test_funded_admission_child_request_is_timed_as_submit():
    from gpu_marketplace.api.perf736_timing import Perf736TimingMiddleware
    rows = []
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 201, "headers": []})
        await send({"type": "http.response.body", "body": b""})
    async def send(message):
        pass
    asyncio.run(Perf736TimingMiddleware(app, rows.append)(
        {"type": "http", "method": "POST", "path": "/api/v1/escrow-intents/11111111-1111-4111-8111-111111111111/admit",
         "headers": [(b"x-perf736-request-id", b"perf736-SCA-1X-1-1-0-r2"), (b"x-perf736-operation", b"submit")]},
        None, send))
    assert len(rows) == 1
    assert rows[0]["request_id"] == "perf736-SCA-1X-1-1-0-r2"
    assert rows[0]["operation"] == "submit" and rows[0]["status"] == 201

def test_timing_records_only_valid_benchmark_headers_after_final_response():
    from gpu_marketplace.api.perf736_timing import Perf736TimingMiddleware
    rows=[]
    async def app(scope, receive, send):
        await send({"type":"http.response.start","status":200,"headers":[]})
        assert not rows
        await send({"type":"http.response.body","body":b"secret-response","more_body":True})
        assert not rows
        await send({"type":"http.response.body","body":b"tail","more_body":False})
    async def scenario():
        times=iter([100.0,100.5])
        wrapped=Perf736TimingMiddleware(app,rows.append,clock=lambda:next(times),wall_clock=lambda:123.0)
        messages=[]
        async def send(message): messages.append(message)
        await wrapped({"type":"http","method":"GET","path":"/api/v1/jobs","headers":[(b"x-perf736-request-id",b"perf736-SCA-1X-1-1-0"),(b"x-perf736-operation",b"read"),(b"authorization",b"secret-token")]},lambda:None,send)
        assert rows == [{"request_id":"perf736-SCA-1X-1-1-0","timestamp_ms":123000,"duration_ms":500.0,"operation":"read","status":200}]
        assert "secret" not in repr(rows)
    asyncio.run(scenario())

@pytest.mark.parametrize("headers",[[],[(b"x-perf736-request-id",b"bad"),(b"x-perf736-operation",b"read")],[(b"x-perf736-request-id",b"perf736-SCA-1X-1-1-0"),(b"x-perf736-operation",b"invalid")]])
def test_invalid_or_absent_benchmark_identity_is_not_recorded(headers):
    from gpu_marketplace.api.perf736_timing import Perf736TimingMiddleware
    rows=[]
    async def app(scope,receive,send): await send({"type":"http.response.body","body":b"","more_body":False})
    async def scenario():
        async def send(message): pass
        await Perf736TimingMiddleware(app,rows.append)({"type":"http","headers":headers},lambda:None,send)
        assert not rows
    asyncio.run(scenario())

def test_bounded_timing_sink_fails_closed_on_overflow():
    from gpu_marketplace.api.perf736_timing import BoundedTimingSink
    sink = BoundedTimingSink(1)
    sink({'request_id': 'first'})
    with pytest.raises(OverflowError):
        sink({'request_id': 'second'})
    assert sink.overflowed
    assert sink.records == ({'request_id': 'first'},)

@pytest.mark.parametrize('capacity', [0, -1, True, 1.5])
def test_bounded_timing_sink_requires_explicit_positive_integer_capacity(capacity):
    from gpu_marketplace.api.perf736_timing import BoundedTimingSink
    with pytest.raises((TypeError, ValueError)):
        BoundedTimingSink(capacity)

@pytest.mark.parametrize(('method', 'path', 'claimed'), [
    ('POST', '/api/v1/jobs', b'read'),
    ('GET', '/api/v1/jobs', b'submit'),
    ('DELETE', '/api/v1/jobs/1', b'write'),
    ('POST', '/api/v1/other', b'submit'),
])
def test_rejects_claimed_operation_inconsistent_with_server_request(method, path, claimed):
    from gpu_marketplace.api.perf736_timing import Perf736TimingMiddleware
    rows = []
    async def app(scope, receive, send):
        await send({'type': 'http.response.body', 'more_body': False})
    async def send(message):
        pass
    asyncio.run(Perf736TimingMiddleware(app, rows.append)(
        {'type': 'http', 'method': method, 'path': path, 'headers': [
            (b'x-perf736-request-id', b'perf736-SCA-1X-1-1-0'),
            (b'x-perf736-operation', claimed),
        ]}, None, send))
    assert not rows

def test_timing_includes_actual_response_status_for_success_filtering():
    from gpu_marketplace.api.perf736_timing import Perf736TimingMiddleware
    rows = []
    async def app(scope, receive, send):
        await send({'type': 'http.response.start', 'status': 503, 'headers': []})
        await send({'type': 'http.response.body', 'body': b''})
    async def send(message):
        pass
    asyncio.run(Perf736TimingMiddleware(app, rows.append)(
        {'type': 'http', 'method': 'GET', 'path': '/api/v1/jobs', 'headers': [
            (b'x-perf736-request-id', b'perf736-SCA-1X-1-1-0'),
            (b'x-perf736-operation', b'read'),
        ]}, None, send))
    assert rows[0]['status'] == 503

def test_bounded_collector_exports_only_window_and_rejects_overflow():
    from gpu_marketplace.api.perf736_timing import BoundedTimingSink
    sink = BoundedTimingSink(2)
    sink({'request_id': 'r1', 'timestamp_ms': 1000})
    sink({'request_id': 'r2', 'timestamp_ms': 2000})
    assert sink.evidence(1000, 2000) == {
        'schema': 'perf736.server-timing.v1', 'start_ms': 1000,
        'end_ms': 2000, 'samples': [{'request_id': 'r1', 'timestamp_ms': 1000}],
    }
    with pytest.raises(OverflowError):
        sink({'request_id': 'r3', 'timestamp_ms': 1500})
    with pytest.raises(OverflowError):
        sink.evidence(1000, 2000)

def test_timing_wraps_real_api_router_without_modifying_app_or_leaking_headers():
    from fastapi.testclient import TestClient
    from gpu_marketplace.api.app import create_app
    from gpu_marketplace.api.perf736_timing import BoundedTimingSink, Perf736TimingMiddleware
    from gpu_marketplace.common.config import Settings
    settings = Settings(_env_file=None,
        jwt_secret='api-test-jwt-secret-value-at-least-32-bytes',
        listing_cursor_secret='api-test-listing-secret-value-at-least-32-bytes',
        jobs_cursor_secret='api-test-jobs-secret-value-at-least-32-bytes')
    app = create_app(settings, database_probe=lambda: True)
    sink = BoundedTimingSink(2)
    with TestClient(Perf736TimingMiddleware(app, sink)) as client:
        response = client.get('/api/v1/auth/me', headers={
            'X-Perf736-Request-Id': 'perf736-SCA-1X-1-1-0',
            'X-Perf736-Operation': 'read',
            'Authorization': 'Bearer sensitive-invalid-test-token',
        })
    assert response.status_code == 401
    assert len(sink.records) == 1
    assert sink.records[0]['status'] == 401
    assert sink.records[0]['operation'] == 'read'
    assert 'sensitive-invalid-test-token' not in repr(sink.records)

def test_disposable_runner_exports_only_after_clean_server_shutdown(tmp_path):
    import json
    from fastapi.testclient import TestClient
    from gpu_marketplace.api.app import create_app
    from gpu_marketplace.common.config import Settings
    from benchmarks.perf736.capture_server import capture
    app = create_app(Settings(_env_file=None,
        jwt_secret='api-test-jwt-secret-value-at-least-32-bytes',
        listing_cursor_secret='api-test-listing-secret-value-at-least-32-bytes',
        jobs_cursor_secret='api-test-jobs-secret-value-at-least-32-bytes'), database_probe=lambda: True)
    output = tmp_path / 'api-evidence.json'
    def serve(wrapped):
        with TestClient(wrapped) as client:
            assert client.get('/api/v1/auth/me', headers={'X-Perf736-Request-Id':'perf736-SCA-1X-1-1-0', 'X-Perf736-Operation':'read'}).status_code == 401
        assert not output.exists()
    capture(app, serve=serve, capacity=5, start_ms=0, end_ms=4102444800000, output=output, source_revision='a' * 40, api_unit='api-1')
    report = json.loads(output.read_text())
    assert report['schema'] == 'perf736.server-timing.v1'
    assert len(report['samples']) == 1 and report['samples'][0]['status'] == 401
    with pytest.raises(FileExistsError):
        capture(app, serve=lambda _app: None, capacity=5, start_ms=0, end_ms=1, output=output, source_revision='a' * 40, api_unit='api-1')

def test_disposable_runner_never_exports_when_server_fails(tmp_path):
    from benchmarks.perf736.capture_server import capture
    output = tmp_path / 'incomplete.json'
    def fail(_app):
        raise RuntimeError('server failed')
    with pytest.raises(RuntimeError, match='server failed'):
        capture(lambda *args: None, serve=fail, capacity=1, start_ms=0, end_ms=1, output=output, source_revision='a' * 40, api_unit='api-1')
    assert not output.exists()

def test_two_real_uvicorn_processes_capture_and_merge(tmp_path):
    import json
    import os
    from pathlib import Path
    import subprocess
    import sys
    import textwrap

    root = Path(__file__).resolve().parents[2]
    script = textwrap.dedent('''
        import socket, sys, threading, time, urllib.error, urllib.request
        import uvicorn
        from benchmarks.perf736.capture_server import capture
        from gpu_marketplace.api.app import create_app
        from gpu_marketplace.common.config import Settings
        settings = Settings(_env_file=None, jwt_secret='api-test-jwt-secret-value-at-least-32-bytes',
            listing_cursor_secret='api-test-listing-secret-value-at-least-32-bytes',
            jobs_cursor_secret='api-test-jobs-secret-value-at-least-32-bytes')
        def serve(app):
            sock = socket.socket()
            sock.bind(('127.0.0.1', 0))
            sock.listen(128)
            port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, log_level='error', access_log=False))
            errors = []
            def exercise():
                try:
                    for _ in range(200):
                        if server.started: break
                        time.sleep(0.05)
                    if not server.started: raise RuntimeError('server did not start')
                    request = urllib.request.Request(f'http://127.0.0.1:{port}/api/v1/auth/me', headers={
                        'X-Perf736-Request-Id': f'perf736-SCA-1X-1-{sys.argv[2]}-0', 'X-Perf736-Operation': 'read'})
                    try: urllib.request.urlopen(request, timeout=5)
                    except urllib.error.HTTPError as error:
                        if error.code != 401: raise
                    else: raise RuntimeError('expected API auth refusal')
                except Exception as error: errors.append(error)
                finally: server.should_exit = True
            thread = threading.Thread(target=exercise, daemon=True)
            thread.start()
            server.run(sockets=[sock])
            thread.join(10)
            if thread.is_alive() or errors: raise RuntimeError(f'exercise failed: {errors}')
        capture(create_app(settings, database_probe=lambda: True), serve=serve,
            capacity=4, start_ms=0, end_ms=4102444800000, output=sys.argv[1], source_revision='a' * 40, api_unit='api-' + sys.argv[2])
    ''')
    env = {**os.environ, 'PYTHONPATH': str(root / 'backend' / 'src') + os.pathsep + str(root)}
    outputs = [tmp_path / 'api1.json', tmp_path / 'api2.json']
    processes = [subprocess.Popen([sys.executable, '-c', script, str(path), str(i)], cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i, path in enumerate(outputs, 1)]
    for process in processes:
        stdout, stderr = process.communicate(timeout=30)
        assert process.returncode == 0, (stdout, stderr)
    merged = tmp_path / 'merged.json'
    result = subprocess.run(['node', str(root / 'benchmarks/perf736/merge-server.mjs'), *(f'--input={path}' for path in outputs), f'--output={merged}'], cwd=root, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    rows = json.loads(merged.read_text())['samples']
    assert {row['request_id'] for row in rows} == {'perf736-SCA-1X-1-1-0', 'perf736-SCA-1X-1-2-0'}
    assert [row['status'] for row in rows] == [401, 401]
