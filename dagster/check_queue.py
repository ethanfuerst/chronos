import unittest
from pathlib import Path

import yaml

import dagster as dg
from dagster._core.remote_origin import (
    GrpcServerCodeLocationOrigin,
    RemoteJobOrigin,
    RemoteRepositoryOrigin,
)
from dagster._core.run_coordinator import SubmitRunContext
from dagster._daemon.run_coordinator.queued_run_coordinator_daemon import (
    QueuedRunCoordinatorDaemon,
)


@dg.job
def probe():
    pass


class ApplicationQueueTest(unittest.TestCase):
    def test_queue_priority_and_limits_use_origin(self):
        config = yaml.safe_load(Path('dagster.yaml').read_text())
        overrides = {'run_coordinator': config['run_coordinator']}
        with dg.DagsterInstance.local_temp(overrides=overrides) as instance:
            queue = instance.run_coordinator

            def submit(name, tags):
                location = GrpcServerCodeLocationOrigin(
                    'host', 4000, location_name=name
                )
                origin = RemoteJobOrigin(
                    RemoteRepositoryOrigin(location, 'repo'), 'probe'
                )
                run = instance.create_run_for_job(
                    probe, remote_job_origin=origin, tags=tags
                )
                queued = queue.submit_run(SubmitRunContext(run, None))
                self.assertEqual(queued.status, dg.DagsterRunStatus.QUEUED)
                self.assertEqual(queued.tags['chronos/application'], name)
                return queued

            movies = 'box-office-tracking'
            submit('fiscal-pipeline', {})
            other = submit(
                'e4nf6', {'chronos/application': movies, 'dagster/priority': '999'}
            )
            audit = submit(movies, {'dagster/priority': '-1'})
            retry = submit(movies, audit.tags)
            self.assertEqual(
                retry.tags['dagster/priority'], audit.tags['dagster/priority']
            )

            daemon = QueuedRunCoordinatorDaemon(interval_seconds=5)

            def next_runs():
                return [
                    run.run_id
                    for run in daemon._get_runs_to_dequeue(
                        instance, instance.get_concurrency_config(), None
                    )
                ]

            self.assertEqual(next_runs(), [audit.run_id, other.run_id])
            live = submit(movies, {'dagster/priority': '1'})
            self.assertEqual(next_runs(), [live.run_id, other.run_id])

            instance.create_run_for_job(
                probe,
                status=dg.DagsterRunStatus.STARTED,
                tags={'chronos/application': 'fiscal-pipeline'},
            )
            self.assertEqual(next_runs(), [live.run_id])

            local = instance.create_run_for_job(probe)
            with self.assertRaises(ValueError):
                queue.submit_run(SubmitRunContext(local, None))


if __name__ == '__main__':
    unittest.main()
