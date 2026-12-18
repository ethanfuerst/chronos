# Chronos runbook

## Architecture and alert layers

Chronos alerts through two independent paths so neither a failed pipeline nor a silent Chronos outage goes unnoticed:

1. **Dagster location sensors (fast, per-job email via Resend):** each code location (`fiscal-pipeline`, `e4nf6`, `box-office-tracking`) runs `*_run_failure`, `*_run_success`, and `*_deadline` sensors plus read-only Modal output checks (`validate_*_outputs`). Alerts include only location, job, UTC window, run ID, SSH-tunnel Dagster link, and runbook action — never raw exceptions, usernames, or financial values. Each incident sends one alert email and one recovery email once both the scheduled run and read-only output checks pass.
2. **External dead-man's switches (Healthchecks.io + UptimeRobot):**
   - **Chronos infrastructure** (`chronos-probe.timer`, every 5 minutes): requires loopback GraphQL response, fresh heartbeats from all four required daemons (`SCHEDULER`, `SENSOR`, `QUEUED_RUN_COORDINATOR`, `MONITORING`), loaded definitions and healthy gRPC checks for all three production locations, and PostgreSQL `SELECT 1`. Uses a dedicated Resend webhook so outage and recovery alerts still arrive when Chronos is unreachable. Use a 7–10 minute grace period so a single 30-second deploy restart on a `:00/:05` tick does not trigger a false blip while two consecutive misses still alert promptly.
   - **Three project checks** (`fiscal-pipeline`, `e4nf6`, `box-office-tracking`, 24-hour period + 60-minute grace): pinged by each location's deadline sensor only after a complete scheduled production run and its read-only output checks pass. For `box-office-tracking`, only the six scheduled scrape jobs share the project check (`publication` alerts by email only).
   - **Public HTTP monitors** (UptimeRobot, 5-minute intervals): monitor public application endpoints independently of Chronos.

## Alert thresholds

| Location | Job | Schedule | Launch alert | Runtime alert | Output due | Project heartbeat |
| --- | --- | --- | --- | --- | --- | --- |
| `fiscal-pipeline` | `fiscal_pipeline_daily` | `0 4 * * *` (`America/New_York`) | `+90 min` | `+60 min` | `+3 h` | Dedicated check |
| `e4nf6` | `e4nf6_nightly` | `0 8 * * *` (`UTC`) | `+90 min` | `+90 min` | `+4 h` | Dedicated check |
| `box-office-tracking` | `box_office_tracking_canonical_scrape` | `0 */6 * * *` (`UTC`) | `+30 min` | `+60 min` | `+90 min` (`07:30 UTC` pre-publication) | Shared scrape check |
| `box-office-tracking` | `box_office_tracking_metadata_scrape` | `0 1 * * *` (`UTC`) | `+90 min` | `+60 min` | `+3 h` | Shared scrape check |
| `box-office-tracking` | `box_office_tracking_hsx_snapshots` | `15 */6 * * *` (`UTC`) | `+90 min` | `+45 min` | `+3 h` | Shared scrape check |
| `box-office-tracking` | `box_office_tracking_hsx_metadata` | `0 2 * * *` (`UTC`) | `+90 min` | `+60 min` | `+3 h` | Shared scrape check |
| `box-office-tracking` | `box_office_tracking_rt_snapshots` | `0 6 * * *` (`UTC`) | `+90 min` | `+60 min` | `+3 h` | Shared scrape check |
| `box-office-tracking` | `box_office_tracking_rt_snapshots_backfill` | `0 10 * * *` (`UTC`) | `+120 min` | `+90 min` | `+4 h` | Shared scrape check |
| `box-office-tracking` | `box_office_tracking_publication` | `0 8 * * *` (`UTC`) | `+60 min` | `+60 min` | `+2 h` | Excluded (email only) |

## Chronos heartbeat and host triage

Save the UUID-based Healthchecks.io ping URL in root-owned `/etc/chronos/heartbeat-url` (mode `0600`) and each location's Resend/heartbeat settings in `/etc/chronos/monitoring/<location>/notifications.json` (mode `0600`, mounted read-only at `/run/chronos/monitoring/notifications.json`). `chronos-probe.service` writes backup upload age (>30 h) and failed sensor evaluations to the journal separately from heartbeat delivery.

1. Run `make status` and `make logs` with `CHRONOS_HOST` set to the private SSH alias. If unreachable, check the Droplet and Tailscale dashboards.
2. Inspect `systemctl status chronos-probe.timer` and `journalctl -u chronos-probe.service --since '15 min ago'`. Fix named dependencies before running `systemctl start chronos-probe.service` to retest.
3. Open Dagster over your private SSH tunnel (`http://localhost:3000`) and verify all three locations, all nine schedules, recent ticks, active runs, and read-only output check metadata.
4. Check host capacity with `uptime`, `free -m`, `df -h /`, `docker stats --no-stream`, and `docker exec chronos-postgres-1 psql -XAtw -U dagster -c 'SELECT pg_database_size(current_database())'`.

## Run watchdog, queue, and selective repair

- **Watchdog:** Dagster marks runs stuck in `STARTING` for 5 minutes as failed, polls active workers every 30 seconds, disables automatic resume (`max_resume_run_attempts: 0`), and enforces a 150-hour global fallback with per-job `dagster/max_runtime` overrides.
- **Queue** — Two runs globally, one per code location. Keep one location per application. Dagster sets `dagster/code_location` from the remote origin when creating runs. Leave it unchanged.
- **Priority** — Dagster selects eligible runs by descending integer [`dagster/priority`](https://dagster.io/docs/deployment/execution/customizing-run-queue-priority), then queue order. Untagged runs default to zero. A Box Office scrape at 1 precedes default jobs, and a check at −1 follows them. Running work continues. A busy location leaves the second slot available to other locations.
- **Missed schedules and failed runs:** Before retrying a failed or timed-out run, inspect Modal call history and any application writer lock (`state/account_id=<id>/writer.json` for `e4nf6`, `run_manifests/rt_snapshots/writer.lock` for RT, or the Modal orchestration state Dict). Re-execute from failure to reuse persisted step metadata and avoid duplicate remote calls.
- **Stale or failed output checks:** Read the check's `issues` JSON metadata in Dagster. Spaces/S3, Google Sheets, and Supabase are authoritative over Dagster event logs. For stale canonical box-office input, re-run `box_office_tracking_canonical_scrape`, verify `canonical_inputs` passes, then re-run `box_office_tracking_publication` (the existing publication gate protects last-good data in the meantime).

### Changing queue capacity

1. Deploy the location-scoped e4Nf6 repair and fiscal validation sensors first. Confirm Box Office publication rejects stale canonical receipts. Check `free -m`, `docker stats --no-stream` and `make status` before proceeding.
2. Record enabled schedules and sensors, pause them and backfills, and suspend manual submissions. Let queued, starting, running and canceling work finish. Verify zero outstanding runs, pending retries and remote writers. Reconcile disconnected calls before proceeding. Existing queue entries do not pass through submission again.
3. Deploy the reviewed runtime through the Dagster workflow. Check daemon liveness, PostgreSQL readiness and all locations. Resume triggers in their recorded states. Check for missed ticks and verify run tags, overlap across locations and serialization within each location. Watch memory, swap, worker startup and daemon heartbeats during the first overlap.
4. If pressure persists, a heartbeat fails or attribution is wrong, pause triggers immediately. Stop the daemon to halt dequeue if necessary. Let workers finish, reconcile remote calls and cancel only confirmed unstarted queued requests before replay. Restore `max_concurrent_runs: 1` in [dagster.yaml](../dagster/dagster.yaml) through a reviewed runtime release. Lowering the limit does not terminate workers. Verify one active run and another location queued before restoring triggers.

### Migrating the queue

Follow the pause and drain steps above before switching coordinators in either direction. Existing runs retain their tags, including previously promoted priorities. Verify daemon health and a successful worker start before resuming triggers. After all old workers finish and the native queue is verified, remove the obsolete host file `/opt/chronos/application_queue.py`. To roll back, redeploy the reviewed runtime and installer from PR #24 together so the installer restores the worker module before the daemon starts.

### Queue verification

Dagster 1.13.33 routes schedules (`_scheduler/scheduler.py`), sensors (`_daemon/sensor.py`), automatic retries (`_daemon/auto_run_reexecution`) and job and asset backfills (`_core/execution/{job_backfill,submit_asset_runs}.py`) through `instance.submit_run`. Manual GraphQL launches use the same coordinator. Direct Modal, CLI in-process execution and sensor evaluation itself bypass the queue. Keep direct writes outside scheduled work.

The isolated Compose drill used PostgreSQL 17, DockerRunLauncher, six synthetic gRPC locations and in-process waits standing in for Modal. With five slots, submit A(+9), A(+8, conflicting application tag), B/C/D(+1), E(−1), F(+3) via GraphQL before dequeue. A/B/C/D/F overlapped. The second A and earlier low-priority E stayed queued. All seven finished. At two slots, two of three distinct locations ran together. After draining and restarting against the same database with one slot, one ran and two waited. Daemon liveness and PostgreSQL readiness passed during overlap.

With the stack pinned to one CPU, five simultaneous workers took 29–31 seconds from submission to start. Aggregate Docker stats sampled every few seconds peaked near 1,705 MiB and saturated the core. Across two-worker samples the stack peaked near 1,291 MiB. With two slots both workers started in 10–11 seconds and briefly saturated the core. Use two slots on the 1 vCPU, 2 GiB host. Five leaves too little room for the OS, Docker and workload variation. These synthetic samples exclude host overhead and do not bound production peaks.

## Rollback, upgrades, and disaster recovery

- **Gateway rollback:** To disable public browser access immediately while keeping Tailscale and orchestration intact, disable the public hostname route in Cloudflare Zero Trust, or remove `/etc/chronos/tunnel.env` on the host and run `make deploy` (which removes `cloudflared` via `--remove-orphans`). Fall back to an SSH tunnel (`http://localhost:3000`).
- **Location rollback:** Follow the [location release recovery procedure](operations.md#roll-back-or-retire-a-location) to verify the installed handler, drain work and capture both pins before dispatch. For an uncertain result, reconcile workflow runs, live images and pins before any authorized explicit deploy. Restore and verify the matching Modal revision before resuming schedules.
- **Modal and Dagster release mismatch:** Compare the intended application commit and approved image digest with the live Modal revision and Dagster location digest. Pause affected schedules and drain queued and active Dagster runs and outstanding Modal calls. Resolve any Terraform apply or release validation failure shown by the Dagster workflow. If Modal already serves the intended revision, redispatch the approved digest with `make deploy LOCATION='<registered-location>' IMAGE='<approved-digest-reference>'`. To restore a previous compatible pair, coordinate the Modal deployment and Dagster rollback using the [location release recovery procedure](operations.md#roll-back-or-retire-a-location). Confirm both deployed versions match the intended pair, then verify location health with a safe materialization and its Modal call before resuming schedules.
- **Runtime rollback and upgrades:** Take a fresh encrypted backup (`make backup`) before any Dagster schema upgrade. After an upgrade, verify `make status`, all three code locations loaded, all nine schedules in their intended state, all nine sensors evaluating with zero errors, and a clean `chronos-probe.service` run.
- **Disaster recovery (RPO ≤ 24 h, RTO ~15–30 min):** Encrypted PostgreSQL backups run daily at `03:00 UTC` via `chronos-backup.timer` (`pg_dump -Fc | age -r`) to a separate 30-day-retention Spaces bucket, with the private `age` identity kept off Chronos. Follow the [guarded database restore drill](operations.md#database-backup-and-restore) on an isolated local engine and stop at verified run and event counts.

## Tested scenarios and limitations

Verified during rollout (2026-12-14 UTC):

- **Infrastructure outage & recovery:** Controlled probe-timer suspension through grace and restoration delivered both outage and recovery emails from the dedicated outage sender.
- **Application alert & recovery delivery:** Isolated ephemeral drills across `fiscal-pipeline`, `e4nf6`, and `box-office-tracking` delivered one incident email and one recovery email per location, suppressed duplicate alerts, withheld project heartbeats on failed read-only checks, and detected missed ticks.
- **Earlier single-slot restart drill:** Isolated Compose stack drill verified `run_monitoring_enabled=True`, `max_resume_run_attempts=0`, `max_concurrent_runs=1`, and clean daemon restart persistence with zero duplicate launches.
- **Off-host encrypted restore:** Isolated local `pg_dump -Fc | age` → `age -d | pg_restore --exit-on-error --single-transaction` drill against the pinned PostgreSQL 17 image restored expected rows cleanly in under 15 seconds and cleaned up its temporary volume.
- **Known limitations:** Live public-site UptimeRobot incident delivery remains untested on production monitors (monitors are active at 5-minute intervals); production ciphertext decryption uses the owner's off-host `age` identity when needed.

## Host capacity and operating costs

Measured on the production host (2026-12-14 UTC, all 6 containers healthy):

- **Memory:** ~1,189 MiB used / 1,967 MiB total (~778 MiB available, 0 swap).
- **Root disk:** 9.3 GiB used / 48 GiB total (20% used, 39 GiB free).
- **Dagster PostgreSQL database:** ~11.9 MiB (18 runs, 437 event logs).
- **Capacity decision:** Current Droplet sizing has comfortable headroom across RAM, disk, and database size; no resize is needed.
- **Monthly operating cost summary:**
  - DigitalOcean Droplet + weekly host backups: ~$14.40/month (estimate from provisioning spec; confirm against monthly invoice).
  - Monitoring, alerting & access gateway (Healthchecks.io 4 checks, UptimeRobot 5 monitors, Resend low-volume alerts, Tailscale personal tailnet, Cloudflare DNS + Tunnel + Zero Trust Access): $0/month (Free tiers).
  - Variable compute & object storage (Modal serverless runs, DigitalOcean Spaces buckets): billed by usage; track actual monthly totals from provider invoices separately from this public runbook.
