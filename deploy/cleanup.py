import argparse
import re
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
from time import time


def cleanup_logs(instance, root, cutoff):
    for directory in root.iterdir():
        if directory.is_symlink() or not directory.is_dir():
            continue
        record = instance.get_run_record_by_id(directory.name)
        if not record or not record.dagster_run.is_finished:
            continue
        if record.end_time is None or record.end_time >= cutoff:
            continue
        for path in directory.rglob('*'):
            if (
                path.is_file()
                and not path.is_symlink()
                and path.stat().st_mtime < cutoff
            ):
                path.unlink()


def worker_status(instance, container, cutoff):
    container.reload()
    state = container.attrs['State']
    if state['Status'] != 'exited':
        return 'active'
    finished = state.get('FinishedAt') or ''
    if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z', finished):
        return 'unknown'
    try:
        exited = datetime.fromisoformat(finished).timestamp()
    except ValueError:
        return 'unknown'
    if exited <= 0:
        return 'unknown'
    if exited >= cutoff:
        return 'recent'
    run_id = container.labels.get('dagster/run_id')
    if not run_id or not re.fullmatch('[0-9a-f]{64}', container.id):
        return 'unknown'
    run = instance.get_run_by_id(run_id)
    if not run or run.tags.get('docker/container_id') != container.id:
        return 'unverified'
    return 'eligible' if run.is_finished else 'unfinished'


def cleanup_workers(instance, client, cutoff, preview=False):
    from docker.errors import NotFound

    counts = Counter()
    filters = {'status': 'exited', 'label': 'dagster/run_id'}
    try:
        for container in client.containers.list(all=True, sparse=True, filters=filters):
            try:
                status = worker_status(instance, container, cutoff)
                if status == 'eligible' and not preview:
                    status = worker_status(instance, container, cutoff)
                    if status == 'eligible':
                        container.remove()
                        status = 'removed'
            except NotFound:
                status = 'gone'
            counts[status] += 1
    finally:
        print('Worker cleanup:', dict(counts))


def main():
    import docker

    from dagster import DagsterInstance

    parser = argparse.ArgumentParser()
    parser.add_argument('--preview', action='store_true')
    args = parser.parse_args()
    cutoff = time() - 14 * 86400
    with DagsterInstance.get() as instance:
        if not args.preview:
            cleanup_logs(instance, Path('/var/log/dagster'), cutoff)
        with closing(docker.from_env()) as client:
            cleanup_workers(instance, client, cutoff, args.preview)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        raise SystemExit(f'Cleanup failed: {type(error).__name__}') from None
