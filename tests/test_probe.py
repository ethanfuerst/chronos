import http.client
import importlib.util
import io
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

spec = importlib.util.spec_from_file_location(
    'probe', Path(__file__).parents[1] / 'deploy' / 'probe.py'
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

TOKEN = 'abcd1234-0000-0000-0000-000000000001'
URL = f'https://hc-ping.com/{TOKEN}'
PRIVATE = 'private command or partial payload'
NOW = 1_800_000_000


def truncated():
    return http.client.IncompleteRead(PRIVATE.encode(), 100)


@pytest.fixture
def checks(monkeypatch, tmp_path):
    locations = ('fiscal-pipeline', 'e4nf6', 'box-office-tracking')
    statuses = [
        dict(daemonType=name, required=True, healthy=True, lastHeartbeatTime=NOW - 119)
        for name in ('SCHEDULER', 'SENSOR', 'QUEUED_RUN_COORDINATOR', 'MONITORING')
    ]
    entries = [
        dict(
            name=name,
            loadStatus='LOADED',
            locationOrLoadError={'repositories': [{'name': 'production'}]},
        )
        for name in locations
    ]
    sensor = {'status': 'RUNNING', 'ticks': [{'status': 'SUCCESS'}]}
    workspace = {'workspaceOrError': {'locationEntries': entries}}
    replies = {
        (probe.QUERY, None): {
            **workspace,
            'instance': {'daemonHealth': {'allDaemonStatuses': statuses}},
        },
        (probe.SENSOR_QUERY, None): {
            'workspaceOrError': {
                'locationEntries': [
                    {
                        'name': 'e4nf6',
                        'locationOrLoadError': {
                            'repositories': [{'sensors': [{'sensorState': sensor}]}]
                        },
                    }
                ]
            }
        },
    }
    queries = []

    def urlopen(request, *, timeout):
        assert request.full_url == 'http://127.0.0.1:3000/graphql'
        operation = json.loads(request.data)
        query, variables = operation['query'], operation['variables']
        key = (query, None if variables is None else variables['name'])
        queries.append(key)
        reply = replies[key]
        if isinstance(reply, Exception):
            response = MagicMock()
            response.__enter__.return_value = response
            response.read.side_effect = reply
            return response
        return io.BytesIO(json.dumps({'data': reply}).encode())

    inspections = {
        (
            'inspect',
            '--format',
            '{{.State.Health.Status}}',
            f'chronos-{name}-1',
        ): 'healthy'
        for name in locations
    }
    sql = (
        'exec',
        'chronos-postgres-1',
        'psql',
        '-XAtw',
        '-U',
        'dagster',
        '-c',
        'SELECT 1',
    )
    commands = {**inspections, sql: '1'}

    def check_output(args, **kwargs):
        program, *command = args
        assert program == 'docker'
        result = commands[tuple(command)]
        if isinstance(result, Exception):
            raise result
        return result

    credential = tmp_path / 'heartbeat-url'
    credential.write_text(URL)
    marker = tmp_path / 'backup-uploaded'
    marker.touch()
    os.utime(marker, (NOW - 1, NOW - 1))
    response = Mock(status=200)
    response.read.return_value = b'OK'
    connection = Mock()
    connection.getresponse.return_value = response
    https = Mock(return_value=connection)
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(tmp_path))
    monkeypatch.setattr(probe, 'BACKUP_MARKER', marker)
    monkeypatch.setattr(probe.time, 'time', lambda: NOW)
    monkeypatch.setattr(probe.urllib.request, 'urlopen', urlopen)
    monkeypatch.setattr(probe.subprocess, 'check_output', check_output)
    monkeypatch.setattr(
        probe.http.client, 'HTTPSConnection', lambda host, *args, **kwargs: https(host)
    )
    return SimpleNamespace(
        statuses=statuses,
        entries=entries,
        sensor=sensor,
        replies=replies,
        queries=queries,
        commands=commands,
        sql=sql,
        credential=credential,
        marker=marker,
        response=response,
        connection=connection,
        https=https,
    )


def assert_ping(checks):
    checks.https.assert_called_once_with('hc-ping.com')
    checks.connection.request.assert_called_once_with('GET', '/' + TOKEN)
    checks.connection.close.assert_called_once_with()


def assert_no_ping(checks):
    checks.https.assert_not_called()
    checks.connection.request.assert_not_called()


def checked_stderr(capsys):
    output = capsys.readouterr()
    assert output.out == ''
    for private in (URL, TOKEN, TOKEN.split('-')[0], PRIVATE, 'private-token'):
        assert private not in output.err
    return output.err


def test_all_required_dependencies_send_one_ping(checks, capsys):
    assert probe.main() == 0
    assert_ping(checks)
    assert checked_stderr(capsys) == ''


@pytest.mark.parametrize(
    'fault',
    [
        'boundary',
        'future',
        'daemon',
        'missing',
        'load',
        'grpc',
        'postgres',
        'timeout',
        'truncated',
    ],
)
def test_required_failure_withholds_ping(checks, capsys, fault):
    ages = {'boundary': 120, 'future': -1}
    if fault in ages:
        checks.statuses[0]['lastHeartbeatTime'] = NOW - ages[fault]
    elif fault == 'daemon':
        checks.statuses.pop()
    elif fault == 'missing':
        checks.entries.pop()
    elif fault == 'load':
        checks.entries[0]['loadStatus'] = 'FAILED'
    elif fault == 'grpc':
        checks.commands[
            ('inspect', '--format', '{{.State.Health.Status}}', 'chronos-e4nf6-1')
        ] = 'unhealthy'
    elif fault == 'postgres':
        checks.commands[checks.sql] = ''
    elif fault == 'timeout':
        checks.commands[checks.sql] = subprocess.TimeoutExpired(PRIVATE, 1)
    else:
        checks.replies[probe.QUERY, None] = truncated()

    assert probe.main() == 1
    assert_no_ping(checks)
    assert (probe.SENSOR_QUERY, None) not in checks.queries
    assert checked_stderr(capsys).startswith('Chronos probe:')


@pytest.mark.parametrize('missing', [True, False])
def test_missing_or_invalid_secret_is_redacted(checks, capsys, missing):
    if missing:
        checks.credential.unlink()
    else:
        checks.credential.write_text('https://example.com/private-token')
    assert probe.main() == 1
    assert_no_ping(checks)
    assert checked_stderr(capsys).startswith('Chronos probe:')


@pytest.mark.parametrize(
    'status, body', [(503, b'OK'), (200, b'rejected'), (200, None)]
)
def test_provider_rejection_fails_probe(checks, capsys, status, body):
    checks.response.status = status
    checks.response.read.return_value = body
    if body is None:
        checks.response.read.side_effect = truncated()
    assert probe.main() == 1
    assert_ping(checks)
    assert checked_stderr(capsys).startswith('Chronos probe:')


@pytest.mark.parametrize('accepted', [True, False])
def test_truncated_sensor_query_preserves_heartbeat_result(checks, capsys, accepted):
    if not accepted:
        checks.response.read.return_value = b'rejected'
    checks.replies[probe.SENSOR_QUERY, None] = truncated()
    assert probe.main() == (0 if accepted else 1)
    assert_ping(checks)
    stderr = checked_stderr(capsys)
    assert 'Sensor diagnostic:' in stderr
    assert ('Chronos probe:' in stderr) is not accepted


@pytest.mark.parametrize('fault', ['missing backup', 'stale backup', 'failed tick'])
def test_advisory_failure_keeps_accepted_ping(checks, capsys, fault):
    if fault == 'missing backup':
        checks.marker.unlink()
    elif fault == 'stale backup':
        timestamp = NOW - 7 * 24 * 3600
        os.utime(checks.marker, (timestamp, timestamp))
    else:
        checks.sensor['ticks'][0]['status'] = 'FAILURE'
    assert probe.main() == 0
    assert_ping(checks)
    diagnostic = 'Sensor' if fault == 'failed tick' else 'Backup'
    assert f'{diagnostic} diagnostic:' in checked_stderr(capsys)


@pytest.fixture
def deployment(checks, tmp_path):
    pins = tmp_path / 'images.env'
    pins.write_text('E4NF6_IMAGE=fixture\n')
    checks.commands[
        (
            'exec',
            'chronos-daemon-1',
            'python',
            '-c',
            probe.GRPC_REPOSITORIES,
            'e4nf6',
            'fixture',
        )
    ] = '["production"]'
    workspace_key = ('{' + probe.WORKSPACE_FIELDS + '}', None)
    candidate = {
        'workspaceOrError': {
            'locationEntries': [
                entry for entry in checks.entries if entry['name'] == 'e4nf6'
            ]
        }
    }
    checks.replies[workspace_key] = candidate
    reload_key = (probe.RELOAD, 'e4nf6')
    checks.replies[reload_key] = {
        'reloadRepositoryLocation': {'__typename': 'WorkspaceLocationEntry'}
    }
    return pins, workspace_key, reload_key


@pytest.mark.parametrize('empty', [True, False])
def test_deployment_accepts_candidate_without_daemon_heartbeats(
    checks, deployment, empty
):
    pins, workspace_key, _ = deployment
    if empty:
        pins.write_text('')
        checks.replies[workspace_key]['workspaceOrError']['locationEntries'].clear()
    probe.deployment_workspace(pins)
    assert (probe.QUERY, None) not in checks.queries
    assert (probe.RELOAD, 'e4nf6') not in checks.queries
    assert_no_ping(checks)


@pytest.fixture
def poll_clock(monkeypatch):
    ticks = iter(range(0, 300, 5))
    monkeypatch.setattr(probe.time, 'monotonic', lambda: next(ticks))
    monkeypatch.setattr(probe.time, 'sleep', lambda _: None)


@pytest.mark.parametrize('fault', ['stale repositories', 'truncated'])
def test_deployment_failure_reaches_deadline(checks, deployment, poll_clock, fault):
    pins, workspace_key, reload_key = deployment
    if fault == 'truncated':
        checks.replies[workspace_key] = truncated()
    else:
        (entry,) = checks.replies[workspace_key]['workspaceOrError']['locationEntries']
        entry['locationOrLoadError']['repositories'] = [{'name': 'stale'}]
    with pytest.raises(probe.ProbeFailure):
        probe.deployment_workspace(pins, 'e4nf6')
    assert checks.queries.count(workspace_key) > 1
    assert checks.queries.count(reload_key) == 1
    assert_no_ping(checks)


def test_deployment_recovers_after_truncated_poll(
    checks, deployment, poll_clock, monkeypatch
):
    pins, workspace_key, reload_key = deployment
    candidate = checks.replies[workspace_key]
    checks.replies[workspace_key] = truncated()

    def recover(_):
        checks.replies[workspace_key] = candidate

    monkeypatch.setattr(probe.time, 'sleep', recover)
    probe.deployment_workspace(pins, 'e4nf6')
    assert checks.queries.count(workspace_key) > 1
    assert checks.queries.count(reload_key) == 1
    assert_no_ping(checks)


def test_deployment_cli_does_not_replay_truncated_reload(
    checks, deployment, monkeypatch, capsys
):
    pins, workspace_key, reload_key = deployment
    checks.replies[reload_key] = truncated()
    monkeypatch.setattr(sys, 'argv', [spec.origin, '--deployment', str(pins), 'e4nf6'])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(spec.origin, run_name='__main__')
    assert exit_info.value.code == 1
    assert checks.queries.count(reload_key) == 1
    assert workspace_key not in checks.queries
    assert_no_ping(checks)
    assert checked_stderr(capsys) == ''
