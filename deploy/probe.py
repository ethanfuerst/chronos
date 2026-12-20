import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

LOCATIONS = {'fiscal-pipeline', 'e4nf6', 'box-office-tracking'}
DAEMONS = {'SCHEDULER', 'SENSOR', 'QUEUED_RUN_COORDINATOR', 'MONITORING'}
BACKUP_MARKER = Path('/var/lib/chronos/backup-uploaded')
WORKSPACE_FIELDS = """
  workspaceOrError { ... on Workspace { locationEntries {
    name loadStatus locationOrLoadError {
      ... on RepositoryLocation { repositories { name } }
    }
  } } }
"""
QUERY = (
    """
{
  instance { daemonHealth { allDaemonStatuses {
    daemonType required healthy lastHeartbeatTime
  } } }
"""
    + WORKSPACE_FIELDS
    + '}'
)
RELOAD = """
mutation($name: String!) {
  reloadRepositoryLocation(repositoryLocationName: $name) { __typename }
}
"""
GRPC_REPOSITORIES = """
import json
import sys
from dagster._grpc.client import DagsterGrpcClient
from dagster._grpc.types import ListRepositoriesResponse
from dagster._serdes import deserialize_value

client = DagsterGrpcClient(host=sys.argv[1], port=4000)
response = deserialize_value(client.list_repositories(), ListRepositoriesResponse)
assert json.loads(client.get_current_image())['current_image'] == sys.argv[2]
print(json.dumps(sorted(symbol.repository_name for symbol in response.repository_symbols)))
"""


def request(path, query=None, variables=None):
    data = (
        json.dumps({'query': query, 'variables': variables}).encode() if query else None
    )
    req = urllib.request.Request(
        f'http://127.0.0.1:3000/{path}', data, {'Content-Type': 'application/json'}
    )
    with urllib.request.urlopen(req, timeout=15) as response:
        return json.load(response)


def docker(*args):
    return subprocess.check_output(
        ['docker', *args], text=True, timeout=15, stderr=subprocess.DEVNULL
    ).strip()


SENSOR_QUERY = """
{
  workspaceOrError { ... on Workspace { locationEntries {
    name locationOrLoadError {
      ... on RepositoryLocation { repositories {
        sensors { sensorState { status ticks(limit: 1) { status } } }
      } }
    }
  } } }
}
"""


class ProbeFailure(Exception):
    pass


def workspace():
    result = request('graphql', QUERY)
    if result.get('errors'):
        raise ValueError
    data = result['data']
    statuses = {
        item['daemonType']: item
        for item in data['instance']['daemonHealth']['allDaemonStatuses']
        if item['required']
    }
    now = time.time()
    if not DAEMONS <= statuses.keys() or any(
        item['healthy'] is not True
        or item['lastHeartbeatTime'] is None
        or not 0 <= now - item['lastHeartbeatTime'] < 120
        for item in statuses.values()
    ):
        raise ProbeFailure('required daemon heartbeat missing or stale')
    if loaded_repositories(data).keys() != LOCATIONS:
        raise ProbeFailure('production definitions missing or failed to load')


def loaded_repositories(data):
    entries = data['workspaceOrError']['locationEntries']
    repositories = {}
    for entry in entries:
        name = entry['name']
        names = (entry['locationOrLoadError'] or {}).get('repositories')
        if name in repositories or entry['loadStatus'] != 'LOADED' or not names:
            raise ProbeFailure('workspace definitions missing or failed to load')
        repositories[name] = sorted(repo['name'] for repo in names)
    return repositories


def deployment_workspace(pins, reload_name=None):
    values = dict(
        line.split('=', 1)
        for line in Path(pins).read_text().splitlines()
        if '=' in line
    )
    expected = {}
    for location in sorted(LOCATIONS):
        key = location.upper().replace('-', '_') + '_IMAGE'
        if key in values:
            expected[location] = json.loads(
                docker(
                    'exec',
                    'chronos-daemon-1',
                    'python',
                    '-c',
                    GRPC_REPOSITORIES,
                    location,
                    values[key],
                )
            )
            if not expected[location]:
                raise ProbeFailure('gRPC returned no repositories')
    if reload_name:
        reload_result = request('graphql', RELOAD, {'name': reload_name})
        if reload_result.get('data', {}).get('reloadRepositoryLocation') != {
            '__typename': 'WorkspaceLocationEntry'
        }:
            raise ProbeFailure('failed to reload location')

    deadline = time.monotonic() + 45
    while True:
        try:
            result = request('graphql', '{' + WORKSPACE_FIELDS + '}')
            if (
                not result.get('errors')
                and loaded_repositories(result['data']) == expected
            ):
                return
        except (OSError, ValueError, KeyError, ProbeFailure, http.client.HTTPException):
            pass
        if time.monotonic() >= deadline:
            raise ProbeFailure('workspace did not converge to the live repositories')
        time.sleep(1)


def diagnostics():
    try:
        backup_current = 0 <= time.time() - BACKUP_MARKER.stat().st_mtime < 30 * 3600
    except OSError:
        backup_current = False
    if not backup_current:
        print(
            'Backup diagnostic: latest confirmed upload missing or over 30 hours old',
            file=sys.stderr,
        )
    try:
        result = request('graphql', SENSOR_QUERY)
        if result.get('errors'):
            raise ValueError
        entries = result['data']['workspaceOrError']['locationEntries']
        for entry in entries:
            location = entry['name']
            if location not in LOCATIONS:
                continue
            states = (
                sensor['sensorState']
                for repo in entry['locationOrLoadError']['repositories']
                for sensor in repo['sensors']
            )
            if any(
                state['status'] == 'RUNNING'
                and state['ticks']
                and state['ticks'][0]['status'] == 'FAILURE'
                for state in states
            ):
                print(
                    f'Sensor diagnostic: failed evaluation in {location}',
                    file=sys.stderr,
                )
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
        print('Sensor diagnostic: status unavailable', file=sys.stderr)


def heartbeat():
    credentials = Path(os.environ['CREDENTIALS_DIRECTORY'])
    url = (credentials / 'heartbeat-url').read_text().strip()
    match = re.fullmatch(
        r'https://hc-ping\.com/([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})', url
    )
    if not match:
        raise ValueError
    conn = http.client.HTTPSConnection('hc-ping.com', timeout=10)
    try:
        conn.request('GET', '/' + match[1])
        response = conn.getresponse()
        if response.status != 200 or response.read(32).strip() != b'OK':
            raise OSError
    finally:
        conn.close()


def main():
    try:
        workspace()
        for location in sorted(LOCATIONS):
            if (
                docker(
                    'inspect',
                    '--format',
                    '{{.State.Health.Status}}',
                    f'chronos-{location}-1',
                )
                != 'healthy'
            ):
                raise ProbeFailure(f'gRPC health check failed for {location}')
        if (
            docker(
                'exec',
                'chronos-postgres-1',
                'psql',
                '-XAtw',
                '-U',
                'dagster',
                '-c',
                'SELECT 1',
            )
            != '1'
        ):
            raise ProbeFailure('PostgreSQL query failed')
    except ProbeFailure as error:
        print(f'Chronos probe: {error}', file=sys.stderr)
        return 1
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
        http.client.HTTPException,
    ):
        print(
            'Chronos probe: webserver, workspace or database check failed',
            file=sys.stderr,
        )
        return 1
    try:
        heartbeat()
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        print(
            'Chronos probe: heartbeat credential invalid or delivery failed',
            file=sys.stderr,
        )
        return 1
    finally:
        diagnostics()
    return 0


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--deployment':
        try:
            deployment_workspace(*sys.argv[2:])
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            ProbeFailure,
            subprocess.SubprocessError,
            http.client.HTTPException,
        ):
            sys.exit(1)
    else:
        sys.exit(main())
