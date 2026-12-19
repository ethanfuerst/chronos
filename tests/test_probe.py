import importlib.util
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

spec = importlib.util.spec_from_file_location(
    'probe', Path(__file__).parents[1] / 'deploy' / 'probe.py'
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


@pytest.fixture
def checks(monkeypatch):
    statuses = [
        dict(daemonType=name, required=True, healthy=True, lastHeartbeatTime=999)
        for name in probe.DAEMONS
    ]
    entries = [
        dict(
            name=name,
            loadStatus='LOADED',
            locationOrLoadError={'repositories': [{'name': 'production'}]},
        )
        for name in probe.LOCATIONS
    ]
    payload = {
        'data': {
            'instance': {'daemonHealth': {'allDaemonStatuses': statuses}},
            'workspaceOrError': {'locationEntries': entries},
        }
    }
    ping = Mock()
    monkeypatch.setattr(probe.time, 'time', lambda: 1000)
    monkeypatch.setattr(probe, 'request', Mock(return_value=payload))
    monkeypatch.setattr(
        probe,
        'docker',
        Mock(
            side_effect=lambda operation, *_: (
                'healthy' if operation == 'inspect' else '1'
            )
        ),
    )
    monkeypatch.setattr(probe, 'heartbeat', ping)
    monkeypatch.setattr(probe, 'diagnostics', Mock())
    return statuses, entries, ping


def test_all_required_dependencies_send_one_ping(checks):
    _, _, ping = checks
    assert probe.main() == 0
    ping.assert_called_once_with()


@pytest.mark.parametrize(
    'fault', ['stale', 'daemon', 'missing', 'load', 'grpc', 'postgres', 'timeout']
)
def test_fault_withholds_success(checks, fault):
    statuses, entries, ping = checks
    if fault == 'stale':
        statuses[0]['lastHeartbeatTime'] = 800
    elif fault == 'daemon':
        statuses.pop()
    elif fault == 'missing':
        entries.pop()
    elif fault == 'load':
        entries[0]['locationOrLoadError'] = {}
    elif fault == 'grpc':
        probe.docker.side_effect = ['unhealthy']
    elif fault == 'postgres':
        probe.docker.side_effect = ['healthy'] * 3 + ['']
    else:
        probe.request.side_effect = subprocess.TimeoutExpired('private argument', 1)
    assert probe.main() == 1
    ping.assert_not_called()


def test_missing_or_invalid_secret_is_redacted(checks, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(probe, 'heartbeat', real_heartbeat)
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(tmp_path))
    assert probe.main() == 1
    secret = 'https://example.com/private-token'
    (tmp_path / 'heartbeat-url').write_text(secret)
    assert probe.main() == 1
    output = capsys.readouterr().err
    assert 'credential invalid' in output
    assert secret not in output


real_heartbeat = probe.heartbeat


@pytest.mark.parametrize('body', [b'OK', b'not found', b'rate limited'])
def test_heartbeat_requires_provider_acceptance(monkeypatch, tmp_path, body):
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(tmp_path))
    (tmp_path / 'heartbeat-url').write_text(
        'https://hc-ping.com/00000000-0000-0000-0000-000000000000'
    )
    connection = Mock()
    response = connection.getresponse.return_value
    response.status = 200
    response.read.return_value = body
    monkeypatch.setattr(
        probe.http.client, 'HTTPSConnection', Mock(return_value=connection)
    )
    if body == b'OK':
        probe.heartbeat()
    else:
        with pytest.raises(OSError):
            probe.heartbeat()
    connection.close.assert_called_once_with()


@pytest.mark.parametrize('locations', [[], ['e4nf6']])
def test_deployment_accepts_candidate_without_daemon_heartbeats(
    checks, tmp_path, locations
):
    pins = tmp_path / 'images.env'
    pins.write_text(''.join(f'{name.upper()}_IMAGE=fixture\n' for name in locations))
    probe.docker.side_effect = None
    probe.docker.return_value = '["production"]'
    probe.request.return_value = {
        'data': {
            'workspaceOrError': {
                'locationEntries': [
                    entry for entry in checks[1] if entry['name'] in locations
                ]
            }
        }
    }
    probe.deployment_workspace(pins)
    checks[2].assert_not_called()


def test_deployment_rejects_stale_loaded_repositories(checks, monkeypatch, tmp_path):
    _, entries, _ = checks
    pins = tmp_path / 'images.env'
    pins.write_text('E4NF6_IMAGE=fixture\n')
    entries[:] = [entry for entry in entries if entry['name'] == 'e4nf6']
    old_workspace = probe.request.return_value
    probe.request.side_effect = [
        {
            'data': {
                'reloadRepositoryLocation': {'__typename': 'WorkspaceLocationEntry'}
            }
        },
        old_workspace,
    ]
    probe.docker.side_effect = None
    probe.docker.return_value = '["fresh"]'
    clock = iter([0, 45])
    monkeypatch.setattr(probe.time, 'monotonic', lambda: next(clock))
    with pytest.raises(probe.ProbeFailure, match='did not converge'):
        probe.deployment_workspace(pins, 'e4nf6')
