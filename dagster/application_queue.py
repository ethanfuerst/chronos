from dagster._core.run_coordinator import QueuedRunCoordinator


class ApplicationQueue(QueuedRunCoordinator):
    def submit_run(self, context):
        origin = context.dagster_run.remote_job_origin
        if not origin or not (
            location := origin.repository_origin.code_location_origin.location_name
        ):
            raise ValueError('A code location is required for application concurrency')
        self._instance.add_run_tags(
            context.dagster_run.run_id, {'chronos/application': location}
        )
        return super().submit_run(context)
