"""Regression cases from the security review; all sources are temporary."""
import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.asgi_util import http, websocket
from tests.test_api_phase1 import build_db
from vibeobservatory import paths, quota, security, server, settings, sqlite_reader, tail
from vibeobservatory.config import CONFIG, load_config
from vibeobservatory.db import init_db


def test_windows_long_paths_and_unc():
    # Patch only the tail module's OS interface, keeping pathlib's platform intact on POSIX.
    with patch.object(tail, 'os') as win:
        win.name = 'nt'
        win.path.abspath.side_effect = lambda p: p
        for original, expected in [(r'C:\work\file', r'\\?\C:\work\file'),
                                   (r'\\server\share\file', r'\\?\UNC\server\share\file')]:
            assert tail.long_path(original) == expected
            assert tail.long_path(expected) == expected


@pytest.mark.parametrize('original', [r'C:\work\file.jsonl', r'\\server\share\file.jsonl',
                                      r'\\wsl.localhost\Demo\home\demo\.claude\projects\p\s.jsonl', r'\\wsl$\Demo\x'])
def test_long_path_round_trip_keeps_unc_and_wsl_absolute(original):
    with patch.object(tail, 'os') as win:
        win.name = 'nt'
        win.path.abspath.side_effect = lambda p: p
        long = tail.long_path(original)
    # A bare cut of four characters turned \\?\UNC\wsl.localhost\... into the relative path UNC\wsl.localhost\...
    assert paths.strip_long(long) == original
    assert sqlite_reader.sqlite_uri(long).startswith('file:') and 'UNC' not in sqlite_reader.sqlite_uri(long)


def test_claude_discover_keeps_unc_transcript_paths(monkeypatch):
    from vibeobservatory import ingest_claude
    unc = r'\\wsl.localhost\Demo\home\demo\.claude'
    walked = [(r'\\?\UNC\wsl.localhost\Demo\home\demo\.claude\projects\p', [], ['s.jsonl'])]
    monkeypatch.setattr(CONFIG, 'claude_profiles', {'wsl': Path(unc)})
    monkeypatch.setattr(ingest_claude, 'long_path', lambda p: '\\\\?\\UNC\\' + p[2:])
    monkeypatch.setattr(ingest_claude.os.path, 'isdir', lambda p: True)
    monkeypatch.setattr(ingest_claude.os, 'walk', lambda root: iter(walked))
    monkeypatch.setattr(ingest_claude.os.path, 'join', lambda *parts: '\\'.join(parts))
    assert ingest_claude.discover() == [('wsl', unc + r'\projects\p\s.jsonl')]


@pytest.mark.parametrize('explicit', [False, True])
def test_cli_loads_dotenv_before_serve_defaults(tmp_path, monkeypatch, explicit):
    from vibeobservatory.__main__ import main
    (tmp_path / '.env').write_text('OBSERVATORY_HOST=0.0.0.0\nOBSERVATORY_PORT=9876\n'
                                 'OBSERVATORY_ALLOW_UNAUTHENTICATED=true\nOBSERVATORY_LOG_LEVEL=DEBUG\n', encoding='utf-8')
    (tmp_path / 'config.json').write_text('{"discovery": {"t3": false, "standalone": false, "env": false}}', encoding='utf-8')
    argv = ['vibeobservatory', *(['--data-dir', str(tmp_path)] if explicit else []), 'serve']
    monkeypatch.setattr('sys.argv', argv)
    with patch.dict(os.environ):
        for name in ('HOST', 'PORT', 'ALLOW_UNAUTHENTICATED', 'LOG_LEVEL', 'ACCESS_TOKEN'):
            os.environ.pop('OBSERVATORY_' + name, None)
        os.environ['OBSERVATORY_DATA_DIR'] = str(tmp_path / 'unused' if explicit else tmp_path)
        os.environ['OBSERVATORY_LOG_FILE'] = '0'
        with patch('uvicorn.run') as run, patch('logging.basicConfig') as logging_config, \
             patch('vibeobservatory.config.reload_config'):
            main()
        assert run.call_args.kwargs['host'] == '0.0.0.0'
        assert run.call_args.kwargs['port'] == 9876
        assert logging_config.call_args.kwargs['level'] == 10


@pytest.mark.parametrize('path', ['/api/sessions?limit=0', '/api/sessions?limit=501',
                                 '/api/sessions?offset=-1', '/api/sessions/demo?limit=0',
                                 '/api/sessions/demo?limit=10001', '/api/activity?' + '&'.join(['k=x'] * 201)])
def test_api_rejects_unbounded_queries(path, monkeypatch):
    monkeypatch.delenv('OBSERVATORY_ACCESS_TOKEN', raising=False)
    with patch.object(server, 'db') as db:
        assert http(server.app, 'GET', path, {'host': '127.0.0.1'})[0] == 422
        db.assert_not_called()


def test_hub_push_after_loop_closed():
    hub = server.Hub()
    hub.loop = asyncio.new_event_loop()
    hub.queue = asyncio.Queue()
    hub.loop.close()
    hub.push({'type': 'test'})
    assert hub.queue.empty()


def test_settings_error_is_logged_but_not_disclosed(monkeypatch, caplog):
    monkeypatch.delenv('OBSERVATORY_ACCESS_TOKEN', raising=False)
    with patch.object(settings, 'save', side_effect=OSError('/internal/location/config.json')):
        status, _, body = http(server.app, 'PUT', '/api/settings',
                               {'host': '127.0.0.1', 'origin': 'http://127.0.0.1',
                                'content-type': 'application/json'}, b'{}')
    assert status == 500
    assert json.loads(body)['detail'] == 'config.json not written'
    assert b'/internal/location' not in body
    assert '/internal/location' in caplog.text


def test_defensive_headers_on_guard_rejection(monkeypatch):
    monkeypatch.setenv('OBSERVATORY_ACCESS_TOKEN', 'test-access-token-only')
    for path, host in [('/healthz', '127.0.0.1'), ('/api/config', '127.0.0.1'), ('/', 'evil.test')]:
        _, headers, _ = http(server.app, 'GET', path, {'host': host})
        assert headers['x-content-type-options'] == 'nosniff'
        assert headers['x-frame-options'] == 'DENY'
        assert headers['referrer-policy'] == 'same-origin'


def test_split_cookie_headers_authenticate_in_both_positions(monkeypatch):
    token = 'test-access-token-only'
    monkeypatch.setenv('OBSERVATORY_ACCESS_TOKEN', token)

    async def exercise(cookies):
        called = []

        async def endpoint(scope, receive, send):
            called.append(True)

        async def unused(*args):
            pass

        app = security.TokenGuard(security.OriginGuard(endpoint, hosts=['localhost']))
        await app({'type': 'http', 'path': '/api/config', 'method': 'GET',
                   'headers': [(b'host', b'localhost'), *[(b'cookie', c) for c in cookies]]}, unused, unused)
        assert called

    cookie = f'{security.COOKIE_NAME}={security.session_value(token)}'.encode()
    for cookies in ([cookie, b'other=1'], [b'other=1', cookie]):
        asyncio.run(exercise(cookies))


def test_wildcard_requires_nonempty_subdomain():
    assert security.host_matches('app.example.com', ['*.example.com'])
    assert not security.host_matches('.example.com', ['*.example.com'])
    assert not security.host_matches('example.com', ['*.example.com'])


def test_settings_concurrent_updates_keep_both_fields(tmp_path):
    (tmp_path / 'config.json').write_text('{"discovery": {"t3": false, "standalone": false, "env": false}}', encoding='utf-8')
    cfg = load_config(tmp_path, discover=False)
    bodies = [settings.SettingsIn(vault_roots=['/srv/notes']), settings.SettingsIn(secrets_visible=False)]
    with ThreadPoolExecutor(max_workers=2) as pool, patch.object(settings, 'discover_agents', return_value=[]):
        list(pool.map(lambda body: settings.save(tmp_path, body, cfg), bodies))
    doc = json.loads((tmp_path / 'config.json').read_text(encoding='utf-8'))
    assert doc['vault_roots'] == ['/srv/notes']
    assert doc['secrets_visible'] is False
    assert (tmp_path / 'config.json.bak').is_file()
    assert not list(tmp_path.glob('.config.json.*.tmp'))


def test_task_reference_does_not_hide_main_session(tmp_path):
    path = tmp_path / 'db.sqlite'
    build_db(path)
    con = init_db(path)
    con.execute("INSERT INTO t3_subagents (child_thread,parent_thread,native_task_id,status) "
                "VALUES ('t1','parent','task-ref','completed')")
    con.commit()
    con.close()
    with patch.object(CONFIG, 'db_path', path):
        thread = next(t for t in server.agents(minutes=30)['agents'] if t['thread_id'] == 't1')
        assert thread['session']['session_key'] == 'claude:p'


def test_nonloopback_startup_requires_token(monkeypatch, tmp_path):
    from vibeobservatory.__main__ import main
    monkeypatch.delenv('OBSERVATORY_ACCESS_TOKEN', raising=False)
    monkeypatch.delenv('OBSERVATORY_ALLOW_UNAUTHENTICATED', raising=False)
    monkeypatch.setenv('OBSERVATORY_LOG_FILE', '0')
    monkeypatch.setattr('sys.argv', ['vibeobservatory', 'serve', '--host', '0.0.0.0'])
    with patch('uvicorn.run') as run, pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    run.assert_not_called()


def test_nonloopback_explicit_override(monkeypatch):
    from vibeobservatory.__main__ import main
    monkeypatch.delenv('OBSERVATORY_ACCESS_TOKEN', raising=False)
    monkeypatch.setenv('OBSERVATORY_LOG_FILE', '0')
    monkeypatch.setattr('sys.argv', ['vibeobservatory', 'serve', '--host', '0.0.0.0', '--allow-unauthenticated'])
    with patch('uvicorn.run') as run:
        main()
    assert run.call_args.kwargs['host'] == '0.0.0.0'


def test_explicit_origin_for_tls_proxy_and_vite(monkeypatch):
    monkeypatch.setenv('OBSERVATORY_ALLOWED_ORIGINS', 'https://dashboard.example.com,http://localhost:5173')
    hosts = security.allowed_hosts(extra='')
    assert security.origin_allowed('https://dashboard.example.com', hosts, '127.0.0.1:8799')
    assert security.origin_allowed('http://localhost:5173', hosts, '127.0.0.1:8799')
    assert not security.origin_allowed('http://localhost:5174', hosts, '127.0.0.1:8799')
    for origin, host in [('https://localhost', 'localhost:443'), ('http://[::1]:80', '[::1]')]:
        assert security.origin_allowed(origin, hosts, host)
    assert not security.origin_allowed('http://localhost:bad', hosts, 'localhost')


def test_forwarding_headers_log_rejection_or_require_token(monkeypatch, caplog):
    monkeypatch.delenv('OBSERVATORY_ACCESS_TOKEN', raising=False)
    for name in ('forwarded', 'x-forwarded-for', 'x-real-ip'):
        headers = {'host': '127.0.0.1:8765', name: '192.0.2.1'}
        assert http(server.app, 'GET', '/healthz', headers)[0] == 403
        assert websocket(server.app, '/ws', headers) == 'rejected'
    assert caplog.text.count('Proxy headers rejected') == 6
    monkeypatch.setenv('OBSERVATORY_ACCESS_TOKEN', 'test-' + 'access-value-only')
    headers['authorization'] = 'Bearer test-' + 'access-value-only'
    assert http(server.app, 'GET', '/healthz', headers)[0] == 200
    assert websocket(server.app, '/ws', headers) == 'accepted'


def test_quota_directory_removed_during_walk(tmp_path):
    year = tmp_path / 'sessions' / '2026'
    year.mkdir(parents=True)
    original = Path.iterdir

    def disappearing(path):
        if path == year:
            raise FileNotFoundError('removed')
        return original(path)

    with patch.object(Path, 'iterdir', disappearing):
        assert quota.CodexRolloutSource._newest(tmp_path) == []


def test_quota_file_removed_before_stat(tmp_path):
    folder = tmp_path / 'sessions' / '2026' / '01' / '01'
    folder.mkdir(parents=True)
    missing = folder / 'rollout-gone.jsonl'
    missing.touch()
    original = Path.stat

    def disappearing(path, *args, **kwargs):
        if path == missing:
            raise FileNotFoundError('removed')
        return original(path, *args, **kwargs)

    with patch.object(Path, 'stat', disappearing):
        assert quota.CodexRolloutSource._newest(tmp_path) == []


def test_history_includes_previous_utc_date_at_local_midnight(tmp_path):
    path = tmp_path / 'db.sqlite'
    build_db(path)
    con = init_db(path)
    con.execute("UPDATE sessions SET last_at='2026-06-01T22:30:00.000Z'")
    con.commit()
    con.close()
    with patch.object(CONFIG, 'db_path', path), patch('vibeobservatory.periods.system_offset', lambda dt: 120):
        assert server.sessions(day='2026-06-02')['sessions']
        assert not server.sessions(day='2026-06-01')['sessions']


@pytest.mark.parametrize('day,hours', [('2026-03-29', 23), ('2026-10-25', 25)])
def test_history_local_day_bounds(day, hours):
    def madrid_offset(dt):
        spring = datetime(2026, 3, 29, 1, tzinfo=timezone.utc)
        autumn = datetime(2026, 10, 25, 1, tzinfo=timezone.utc)
        return 120 if spring <= dt < autumn else 60

    with patch('vibeobservatory.periods.system_offset', madrid_offset):
        start, end = server.history_day_bounds(day)
    a = datetime.fromisoformat(start.replace('Z', '+00:00'))
    b = datetime.fromisoformat(end.replace('Z', '+00:00'))
    assert (b - a).total_seconds() == hours * 3600
    assert a.hour in (22, 23)
