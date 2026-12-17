from dagster._core.run_coordinator import QueuedRunCoordinator
from dagster._core.storage.tags import PRIORITY_TAG


def queue_priority(location, tags):
    try:
        priority = int(tags.get(PRIORITY_TAG, '0'))
    except ValueError:
        priority = 0
    if location != 'box-office-tracking':
        return min(priority, 99)
    # Retries can inherit an already promoted priority.
    if priority >= 100:
        return priority
    return 200 + max(priority, -100)


class ApplicationQueue(QueuedRunCoordinator):
    def submit_run(self, context):
        origin = context.dagster_run.remote_job_origin
        if not origin or not (
            location := origin.repository_origin.code_location_origin.location_name
        ):
            raise ValueError('A code location is required for application concurrency')
        self._instance.add_run_tags(
            context.dagster_run.run_id,
            {
                'chronos/application': location,
                PRIORITY_TAG: str(queue_priority(location, context.dagster_run.tags)),
            },
        )
        return super().submit_run(context)
