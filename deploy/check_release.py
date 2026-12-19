"""Compare the running Compose project with its resolved configuration."""

import json
import subprocess
import sys
from pathlib import Path

WORKSPACE = '/opt/chronos/workspace.yaml'


def docker(*args):
    return subprocess.check_output(
        ['docker', *args], timeout=15, stderr=subprocess.DEVNULL
    )


def check(config, workspace, retry=False):
    project = config['name']
    services = config['services']
    ids = docker(
        'ps',
        '-aq',
        '--filter',
        f'label=com.docker.compose.project={project}',
        '--filter',
        'label=com.docker.compose.oneoff=False',
    ).split()
    containers = (
        json.loads(docker('inspect', *(item.decode() for item in ids))) if ids else []
    )
    live = {
        item['Config']['Labels']['com.docker.compose.service']: item
        for item in containers
    }
    clients = {'webserver', 'daemon'}
    if len(live) != len(containers) or live.keys() - services.keys():
        return False
    if not retry and live.keys() != services.keys():
        return False

    for name, service in services.items():
        if retry and name in clients:
            continue
        if name not in live:
            if retry:
                continue
            return False
        container = live[name]
        state = container['State']
        image = docker('image', 'inspect', '--format', '{{.Id}}', service['image'])
        if (
            container['Image'] != image.decode().strip()
            or state['Status'] != 'running'
            or state.get('Health', {}).get('Status', 'healthy') != 'healthy'
        ):
            return False
        if name in clients:
            mounts = [
                mount
                for mount in container['Mounts']
                if mount['Destination'] == WORKSPACE
            ]
            if len(mounts) != 1 or (
                mounts[0]['Type'] != 'bind'
                or mounts[0]['RW']
                or mounts[0]['Source'] != workspace
                or docker('exec', container['Id'], 'cat', WORKSPACE)
                != Path(workspace).read_bytes()
            ):
                return False
    return True


if __name__ == '__main__':
    try:
        matches = check(json.load(sys.stdin), sys.argv[1], '--retry' in sys.argv[2:])
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        matches = False
    sys.exit(0 if matches else 1)
