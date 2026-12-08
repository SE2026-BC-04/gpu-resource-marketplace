"""Disposable Compose assembly keeps real readiness and original smoke checks."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('manager_compose_profile_smoke', ROOT / 'tools/compose_smoke.py')
assert SPEC is not None and SPEC.loader is not None
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)


def test_disposable_profile_is_complete_and_override_preserves_health_and_topology():
    from gpu_marketplace.manager.runtime_profile import load_runtime_profile
    profile = load_runtime_profile(ROOT / 'docs/development/handoffs/phase2/manifests/manager.test-profile.json')
    assert profile.profile == 'TEST_PROFILE'
    assert profile.migration_directory == '/app/migrations'
    override = yaml.safe_load((ROOT / 'compose.manager-test.yaml').read_text(encoding='utf-8'))
    assert set(override['services']) == {'manager', 'simulator'}
    manager = override['services']['manager']
    assert set(manager) == {'environment', 'volumes'}
    assert manager['environment']['GPU_MARKETPLACE_MANAGER_DISPOSABLE_TEST_PROFILE'] == '1'
    assert manager['environment']['GPU_MARKETPLACE_MANAGER_RUNTIME_PROFILE'] == '/run/manager/test-profile.json'
    assert 'read_only' in manager['volumes'][0] and manager['volumes'][0]['read_only'] is True
    assert set(override['services']['simulator']) == {'environment'}


def test_smoke_uses_override_only_for_disposable_projects(tmp_path, monkeypatch):
    env_file = tmp_path / 'test.env'
    env_file.write_text('POSTGRES_HOST_PORT=45678\n', encoding='utf-8')
    commands = []
    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, '', '')
    monkeypatch.setattr(smoke.subprocess, 'run', run)
    smoke.compose(env_file, 'gpu-marketplace-smoke-isolated', 'config')
    smoke.compose(env_file, smoke.LOCAL_PROJECT, 'ps')
    assert 'compose.manager-test.yaml' in commands[0]
    assert 'compose.manager-test.yaml' not in commands[1]


def test_smoke_generates_ephemeral_canonical_dispatch_token(tmp_path, monkeypatch):
    from gpu_marketplace.manager.config import ManagerPhase2Config
    monkeypatch.setattr(smoke.tempfile, 'tempdir', str(tmp_path))
    paths = [smoke.make_smoke_env_file({}) for _ in range(2)]
    try:
        tokens = [smoke.read_env_values(path)['GPU_MARKETPLACE_MANAGER_DISPATCH_TOKEN'] for path in paths]
        assert tokens[0] != tokens[1]
        for token in tokens:
            assert len(token) == 43
            ManagerPhase2Config(dispatch_token=token, database_url='postgresql+psycopg://gpm_manager_app:isolated@postgres/test')
        assert all(token not in smoke.sanitize_diagnostics(token, smoke.read_env_values(path))
            for path, token in zip(paths, tokens))
    finally:
        for path in paths:
            path.unlink()


def test_standalone_provisions_real_schema_before_manager_and_uses_restricted_login(tmp_path, monkeypatch):
    monkeypatch.setattr(smoke.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(smoke, 'docker_image_refs', set)
    monkeypatch.setattr(smoke, 'docker_resource_ids', lambda _: ((), (), ()))
    calls = []
    runtime_values = {}
    def provision_purge(values, port, password):
        assert values['POSTGRES_DB'] == 'gpu_marketplace_manager_smoke'
        assert port == int(values['POSTGRES_HOST_PORT'])
        assert len(password) == 64
        calls.append(('provision-purge-login',))
    def compose(env_file, project, *args, process_env=None):
        calls.append(args)
        runtime_values.update(smoke.read_env_values(env_file))
        output = ''
        if args[0] == 'ps':
            output = json.dumps([{'Service': name, 'State': 'running', 'Health': 'healthy'} for name in ('manager', 'postgres')])
        if args[:3] == ('exec', '--no-TTY', 'manager') and 'runtime_role_ok' in args[-1]:
            output = 'runtime_role_ok\n'
        return subprocess.CompletedProcess(args, 0, output, '')
    monkeypatch.setattr(smoke, 'compose', compose)
    monkeypatch.setattr(smoke, 'provision_disposable_purge_login', provision_purge)
    smoke.verify_standalone_manager(set())
    bootstrap = next(index for index, args in enumerate(calls) if 'gpu_marketplace.common.db_roles' in args)
    migration = next(index for index, args in enumerate(calls) if 'alembic' in args)
    purge_login = calls.index(('provision-purge-login',))
    startup = next(index for index, args in enumerate(calls) if args[0] == 'up' and args[-1] == 'manager')
    assert bootstrap < migration < purge_login < startup
    assert 'gpm_manager_app:' in runtime_values['GPU_MARKETPLACE_MANAGER_DATABASE_URL']
    assert 'gpm_api_app:' in runtime_values['GPU_MARKETPLACE_API_DATABASE_URL']
    from gpu_marketplace.common.config import Settings
    Settings.validate_cors_origins(json.loads(runtime_values['GPU_MARKETPLACE_CORS_ORIGINS']))
    assert any(args[0] == 'up' and args[-1] == 'postgres' for args in calls)
    assert calls[-1] == ('down', '--volumes', '--remove-orphans')
