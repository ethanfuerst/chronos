# Chronos

<img src="docs/chronos-logo.png" alt="Chronos logo" width="120">

Chronos runs a single-host Dagster OSS deployment in Docker Compose. Dagster schedules jobs, tracks dependencies, and records runs, retries and backfills. Each application repository owns its definitions and business logic. Docker workers coordinate calls to Modal, where application compute runs.

```text
Schedule → Dagster daemon tick ↔ application code location (gRPC definitions)
                    ↓ run request
          PostgreSQL-backed run queue → Docker worker → Modal function → application stores
                    ↑                       │
           Dagster UI and run history ←─────┘
```

The daemon launches a worker from the location's deployed image when capacity is available. See the [queue and watchdog settings](docs/runbook.md#run-watchdog-queue-and-selective-repair) and [Dagster instance configuration](dagster/dagster.yaml).

## Find work in Dagster

| Concept | Definition or record | Where to look |
| --- | --- | --- |
| Asset | Application-defined data product, such as the Box Office publication asset | **Catalog** for lineage, materializations and checks |
| Job | Named selection of assets or steps, such as `box_office_tracking_publication` | **Overview → Jobs** or the location's jobs |
| Schedule | Cron trigger for a job | **Automation → Schedules** for state and tick history |
| Sensor | Polls for run outcomes or deadlines and can request read-only audits | **Automation → Sensors** for evaluations and requested runs |
| Tick | One schedule or sensor evaluation, which can launch runs, skip or fail | Open the schedule or sensor and select the evaluation |
| Run | One execution of a job, with its own ID, state and step events | **Runs** for queue status, worker events, logs and re-execution |
| Code location | A gRPC server serving one application's definitions | **Code locations** in the deployment settings for loaded definitions and load errors |

See Dagster's guides to [assets and checks](https://dagster.io/docs/guides/test/asset-checks), [schedules](https://dagster.io/docs/guides/automate/schedules), and [sensors](https://dagster.io/docs/guides/automate/sensors).

### Scheduled jobs

The definitions below default to stopped. Check the deployed revision and enabled state in Dagster during an incident.

| Location | Schedule | Cron and time zone |
| --- | --- | --- |
| [fiscal-pipeline][fiscal] | `fiscal_pipeline_daily_schedule` | `0 4 * * *` America/New_York |
| [e4nf6][e4nf6] | `e4nf6_nightly_schedule` | `0 7 * * *` UTC |
| [box-office-tracking][box] | `box_office_tracking_canonical_scrape_schedule` | `0 */6 * * *` UTC |
| | `box_office_tracking_metadata_scrape_schedule` | `0 1,13 * * *` UTC |
| | `box_office_tracking_hsx_snapshots_schedule` | `15 */6 * * *` UTC |
| | `box_office_tracking_hsx_metadata_schedule` | `0 2 * * *` UTC |
| | `box_office_tracking_rt_snapshots_schedule` | `0 6,16 * * *` UTC |
| | `box_office_tracking_publication_schedule` | `0 8 * * *` UTC |

[fiscal]: https://github.com/ethanfuerst/fiscal-pipeline/blob/main/orchestration/definitions.py
[e4nf6]: https://github.com/ethanfuerst/e4Nf6/blob/main/orchestration/definitions.py
[box]: https://github.com/ethanfuerst/box-office-tracking/blob/main/orchestration/definitions.py

## Trace the 08:00 UTC Box Office publication

1. Open the tick for `box_office_tracking_publication_schedule`. The daemon evaluates the schedule through the Box Office gRPC location and submits `box_office_tracking_publication` with the scheduled slot. Follow the tick's run ID into **Runs**.
2. The queue admits up to two runs globally and one per location. Once admitted, DockerRunLauncher starts a worker using the location image. The worker invokes Modal's `deploy_box_office_tables` and records the call ID in orchestration state. Look for the step result and matching call in Modal.
3. Modal validates the current day's canonical scrape receipt and reads the chart, release lookup, calendar and release metadata from Spaces. SQLMesh builds the publication. The authoritative outputs are the versioned daily ranks Parquet in Spaces and release-group rows in Supabase `public.box_office`. [Box Office Drafting](https://github.com/ethanfuerst/box-office-drafting/blob/main/src/dashboard/sqlmesh_project/models/_1_raw/box_office_mojo_dump.py) reads the v1 daily ranks Parquet.
4. After a successful run, check the `publication_outputs` asset check and compare `run_manifests/publication/latest_published.json` with the current input version, live Parquet validators and row counts, and Supabase freshness. A valid `skipped_unchanged` result can retain the previous publication when the current canonical receipt and full input version match and both destinations validate. See the [application's publication recovery guide](https://github.com/ethanfuerst/box-office-tracking/blob/main/docs/orchestration.md#publication-visibility-and-recovery).

If the tick failed or has no run, inspect the evaluation error or skip reason and location health. For a queued or starting run, check capacity, the active run in that location and worker startup events. If the step failed after a Modal submission, use the call ID and writer state to distinguish a disconnected wait from a terminal failure. Check both destinations for partial writes even if the publication pointer still shows the previous run. Follow [failed-run triage](docs/runbook.md#triage-a-failed-or-missed-run) before any replay.

## Operator docs

- [Runbook](docs/runbook.md) for incident triage, probe failures, queue behavior and cancellation.
- [Operations](docs/operations.md) for access, releases, rollback and guarded database restore.
- [Infrastructure inventory](docs/provisioning.md) for resources and operating costs.
- [Terraform recovery](docs/terraform-recovery.md) for failed applies and destructive change review.
