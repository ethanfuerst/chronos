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
QUERY = """
{
  instance { daemonHealth { allDaemonStatuses {
    daemonType required healthy lastHeartbeatTime
  } } }
  workspaceOrError { ... on Workspace { locationEntries {
    name loadStatus locationOrLoadError {
      ... on RepositoryLocation { repositories { name } }
    }
  } } }
}
"""


def request(path, query=None):
    data = json.dumps({'query': query}).encode() if query else None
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
    entries = data['workspaceOrError']['locationEntries']
    repositories = {
        entry['name']: entry['locationOrLoadError'].get('repositories')
        for entry in entries
        if entry['loadStatus'] == 'LOADED'
    }
    if (
        len(entries) != len(LOCATIONS)
        or repositories.keys() != LOCATIONS
        or not all(repositories.values())
    ):
        raise ProbeFailure('production definitions missing or failed to load')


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
    except (OSError, ValueError, TypeError, KeyError):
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
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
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
    sys.exit(main())
