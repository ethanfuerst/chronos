import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.cleanup import cleanup_logs, cleanup_workers

CUTOFF = 1735689600  # 2025-01-01 UTC


@pytest.fixture
def workers(monkeypatch):
    monkeypatch.setitem(
        sys.modules, 'docker.errors', SimpleNamespace(NotFound=FileNotFoundError)
    )
    client, instance = Mock(), Mock()
    containers, runs = [], {}
    client.containers.list.return_value = containers
    instance.get_run_by_id.side_effect = runs.get

    def add(finished='2024-12-31T23:59:59.123456789Z'):
        run_id = str(len(containers))
        worker = Mock(id=f'{len(containers):064x}', labels={'dagster/run_id': run_id})
        worker.attrs = {'State': {'Status': 'exited', 'FinishedAt': finished}}
        run = SimpleNamespace(is_finished=True, tags={'docker/container_id': worker.id})
        runs[run_id] = run
        containers.append(worker)
        return worker, run

    return instance, client, add


def test_only_expired_terminal_worker_removed(workers):
    instance, client, add = workers
    eligible, _ = add()
    add('2025-01-01T00:00:00Z')
    add('2025-01-02T00:00:00Z')
    add('0001-01-01T00:00:00Z')
    add('2024-02-31T00:00:00Z')
    add('invalid')
    add()[0].labels.clear()
    add()[0].labels['dagster/run_id'] = 'missing'
    add()[1].tags.clear()
    add()[1].tags['docker/container_id'] = eligible.id
    add()[1].is_finished = False
    active, _ = add()
    active.attrs['State']['Status'] = 'running'
    cleanup_workers(instance, client, CUTOFF, preview=True)
    eligible.remove.assert_not_called()

    cleanup_workers(instance, client, CUTOFF)
    eligible.reload.side_effect = FileNotFoundError
    cleanup_workers(instance, client, CUTOFF)
    eligible.remove.assert_called_once_with()
    for worker in client.containers.list.return_value[1:]:
        worker.remove.assert_not_called()


def test_restarted_worker_survives_recheck(workers):
    instance, client, add = workers
    worker, _ = add()
    states = iter(['exited', 'running'])

    def reload_state():
        worker.attrs['State']['Status'] = next(states)

    worker.reload.side_effect = reload_state
    cleanup_workers(instance, client, CUTOFF)
    worker.remove.assert_not_called()


@pytest.mark.parametrize('failure', ['inspect', 'storage', 'remove'])
def test_worker_failure_propagates(workers, failure):
    instance, client, add = workers
    worker, _ = add()
    operation = {
        'inspect': worker.reload,
        'storage': instance.get_run_by_id,
        'remove': worker.remove,
    }
    operation[failure].side_effect = RuntimeError
    with pytest.raises(RuntimeError):
        cleanup_workers(instance, client, CUTOFF)


def test_log_retention_requires_old_run_and_file(tmp_path):
    instance = Mock()
    records = {}
    instance.get_run_record_by_id.side_effect = records.get
    for name, end, modified in [
        ('expired', 1, 1),
        ('new-file', 1, CUTOFF),
        ('recent-run', CUTOFF, 1),
    ]:
        directory = tmp_path / name
        directory.mkdir()
        log = directory / 'log'
        log.touch()
        os.utime(log, (modified, modified))
        records[name] = SimpleNamespace(
            dagster_run=SimpleNamespace(is_finished=True), end_time=end
        )
    cleanup_logs(instance, tmp_path, CUTOFF)
    assert {p.parent.name for p in tmp_path.glob('*/log')} == {'new-file', 'recent-run'}
