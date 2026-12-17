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
from dagster._utils.tags import TagConcurrencyLimitsCounter


@dg.job
def probe():
    pass


class ApplicationQueueTest(unittest.TestCase):
    def test_submission_uses_origin(self):
        config = yaml.safe_load(Path('dagster.yaml').read_text())
        overrides = {'run_coordinator': config['run_coordinator']}
        with dg.DagsterInstance.local_temp(overrides=overrides) as instance:
            queue = instance.run_coordinator
            location = GrpcServerCodeLocationOrigin(
                'host', 4000, location_name='movies'
            )
            origin = RemoteJobOrigin(RemoteRepositoryOrigin(location, 'repo'), 'probe')
            runs = []
            for tags in ({}, {'chronos/application': 'other'}):
                run = instance.create_run_for_job(
                    probe, remote_job_origin=origin, tags=tags
                )
                queued = queue.submit_run(SubmitRunContext(run, None))
                self.assertEqual(queued.status, dg.DagsterRunStatus.QUEUED)
                self.assertEqual(queued.tags['chronos/application'], 'movies')
                runs.append(queued)

            limits = queue.get_run_queue_config().tag_concurrency_limits
            counter = TagConcurrencyLimitsCounter(limits, runs[:1])
            self.assertTrue(counter.is_blocked(runs[1]))
            self.assertFalse(
                counter.is_blocked(runs[1].with_tags({'chronos/application': 'other'}))
            )

            local = instance.create_run_for_job(probe)
            with self.assertRaises(ValueError):
                queue.submit_run(SubmitRunContext(local, None))


if __name__ == '__main__':
    unittest.main()
