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
            side_effect=lambda operation, *_: 'healthy'
            if operation == 'inspect'
            else '1'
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
