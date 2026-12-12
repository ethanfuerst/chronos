from pathlib import Path
from time import time

from dagster import DagsterInstance


def cleanup(instance, root, cutoff):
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


if __name__ == '__main__':
    with DagsterInstance.get() as instance:
        cleanup(instance, Path('/var/log/dagster'), time() - 14 * 86400)
