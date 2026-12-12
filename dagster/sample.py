import dagster as dg


@dg.op
def hello(context):
    context.log.info('Chronos smoke run completed.')


@dg.job
def smoke():
    hello()


defs = dg.Definitions(
    jobs=[smoke],
    schedules=[dg.ScheduleDefinition(job=smoke, cron_schedule='* * * * *')],
)
