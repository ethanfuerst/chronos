# Chronos runbook

## Architecture and alert layers

Chronos alerts through two independent paths so neither a failed pipeline nor a silent Chronos outage goes unnoticed:

1. **Dagster location sensors (fast, per-job email via Resend):** each code location (`fiscal-pipeline`, `e4nf6`, `box-office-tracking`) runs `*_run_failure`, `*_run_success`, and `*_deadline` sensors plus read-only Modal output checks (`validate_*_outputs`). Alerts include only location, job, UTC window, run ID, SSH-tunnel Dagster link, and runbook action — never raw exceptions, usernames, or financial values. Each incident sends one alert email and one recovery email once both the scheduled run and read-only output checks pass.
2. **External dead-man's switches (Healthchecks.io + UptimeRobot):**
   - **Chronos infrastructure** (`chronos-probe.timer`, every 5 minutes): requires loopback GraphQL response, fresh heartbeats from all four required daemons (`SCHEDULER`, `SENSOR`, `QUEUED_RUN_COORDINATOR`, `MONITORING`), loaded definitions and healthy gRPC checks for all three production locations, and PostgreSQL `SELECT 1`. Uses a dedicated Resend webhook so outage and recovery alerts still arrive when Chronos is unreachable. Use a 7–10 minute grace period so a single 30-second deploy restart on a `:00/:05` tick does not trigger a false blip while two consecutive misses still alert promptly.
   - **Three project checks** (`fiscal-pipeline`, `e4nf6`, `box-office-tracking`, 24-hour period + 60-minute grace): pinged by each location's deadline sensor only after a complete scheduled production run and its read-only output checks pass. For `box-office-tracking`, only the five scheduled scrape jobs share the project check (`publication` alerts by email only).
   - **Public HTTP monitors** (UptimeRobot, 5-minute intervals): monitor public application endpoints independently of Chronos.

Find cron and time zone in the [README schedule inventory](../README.md#scheduled-jobs). For launch, runtime and output deadlines, see the application source for [fiscal-pipeline](https://github.com/ethanfuerst/fiscal-pipeline/blob/main/orchestration/monitoring.py), [e4nf6](https://github.com/ethanfuerst/e4Nf6/blob/main/orchestration/monitoring.py) and [box-office-tracking](https://github.com/ethanfuerst/box-office-tracking/blob/main/orchestration/service_windows.py).

## Chronos heartbeat and host triage

Save the UUID-based Healthchecks.io ping URL in root-owned `/etc/chronos/heartbeat-url` (mode `0600`) and each location's Resend/heartbeat settings in `/etc/chronos/monitoring/<location>/notifications.json` (mode `0600`, mounted read-only at `/run/chronos/monitoring/notifications.json`). `chronos-probe.service` writes backup upload age (>30 h) and failed sensor evaluations to the journal separately from heartbeat delivery.

1. Retrieve the approved SSH command from the `startup-command` field in 1Password. Use its target and identity to configure a local SSH alias in `~/.ssh/config`, then run `CHRONOS_HOST=your-private-alias make status` or `CHRONOS_HOST=your-private-alias make logs`. For direct remote commands, reuse the SSH options from `startup-command` and remove `-N` and the `-L` forwarding argument. Keep strict host-key checking enabled. If unreachable, check the Droplet and Tailscale dashboards.
2. Inspect `systemctl status chronos-probe.timer` and `journalctl -u chronos-probe.service --since '15 min ago'`. Check loopback GraphQL and required daemon heartbeats, the exact three loaded locations and gRPC health, and PostgreSQL according to the reported failure. If those pass and delivery fails, inspect the credential file and outbound connectivity privately. Fix the cause before running `sudo systemctl start chronos-probe.service` to retest and confirm receipt at the provider. Backup-age and sensor warnings are diagnostics separate from the heartbeat result.
3. Open Dagster over your private SSH tunnel (`http://localhost:3000`) and verify all three locations, the expected schedules, recent ticks, active runs, and read-only output check metadata.
4. Check host capacity with `uptime`, `free -m`, `df -h /`, `docker stats --no-stream`, and `docker exec chronos-postgres-1 psql -XAtw -U dagster -c 'SELECT pg_database_size(current_database())'`.

### Verify health checks after a runtime release

- Run `docker inspect -f '{{.Name}} {{.State.Health.Status}} {{range .State.Health.Log}}{{.Start}}={{.ExitCode}} {{end}}' chronos-{daemon,fiscal-pipeline,e4nf6,box-office-tracking}-1`. Expect healthy containers and recent zero exits. Each location checks `DagsterApi` on `localhost:4000` every 30 seconds. Only `SERVING` passes. The RPC deadline is 5 seconds and Docker allows 15 seconds for the process.
- The daemon runs its liveness check every 5 seconds during the first minute until healthy, then every 120 seconds. Five consecutive failures can take over ten minutes to mark it unhealthy. Check the five-minute infrastructure probe separately. It rejects required heartbeats aged 120 seconds or more. Verify fresh heartbeats and loaded definitions even if Docker reports healthy.
- If a check regresses, compare its recent exits with [host triage](#chronos-heartbeat-and-host-triage). For a failed promotion follow [release recovery](operations.md#recover-an-interrupted-release). For a promoted regression, revert the affected Compose changes through a reviewed PR and verify the main Dagster deployment restores the prior checks. Confirm all locations load and the next scheduled probe succeeds.

## Worker and log cleanup

The daily service holds `/run/chronos.lock`. It removes an exited worker only when Docker’s UTC `FinishedAt` is more than 14 days old and its `dagster/run_id` identifies a finished Chronos run whose `docker/container_id` matches the full container ID. It rechecks before removal. Missing or uncertain matches stay in place. Compute logs expire independently when both the finished run’s end time and the file’s modification time are older than 14 days. Images, volumes and run history remain intact.

1. On the host, preview worker counts without deleting workers or logs. Run `sudo flock /run/chronos.lock docker exec -i chronos-daemon-1 python - --preview < /opt/chronos/current/deploy/cleanup.py`. Only `eligible` workers qualify. Review unexpected counts privately with targeted Docker inspection and Dagster run tags. Never publish raw inspection output.
2. Compare `docker ps -aq --filter status=exited | wc -l` and `df -B1 /var/lib/docker` before and after the timer fires. Check `systemctl show chronos-cleanup.service -p Result -p ExecMainExitTimestamp` and `sudo journalctl -u chronos-cleanup.service -n 20` for success and removal counts. Account for new exits, logs and other disk writes. A repeat preview should show no eligible workers unless more crossed the cutoff.
3. If selection looks wrong, stop future passes with `sudo systemctl stop chronos-cleanup.timer`. Check for an already running service. Stopping the timer also pauses log cleanup. For a failed pass, inspect the reported error class, Docker access and Dagster storage. Preview again before retrying. Earlier removals persist and a retry skips missing workers.
4. For a regression, revert the cleanup changes through a reviewed runtime PR. Removed container filesystems cannot be recovered by reverting. The installer re-enables the persistent timer and a missed pass may run immediately. Verify the deployed revision and restored log cleanup, then run `sudo systemctl enable --now chronos-cleanup.timer` if still inactive and check the next journal entry.

## Run watchdog, queue, and selective repair

- **Watchdog:** Dagster marks runs stuck in `STARTING` for 5 minutes as failed, polls active workers every 30 seconds, disables automatic resume (`max_resume_run_attempts: 0`), and enforces a 150-hour global fallback with per-job `dagster/max_runtime` overrides.
- **Queue** — Two runs globally, one per code location. Keep one location per application. Dagster sets `dagster/code_location` from the remote origin when creating runs. Leave it unchanged.
- **Priority** — Dagster selects eligible runs by descending integer [`dagster/priority`](https://dagster.io/docs/deployment/execution/customizing-run-queue-priority), then queue order. Untagged runs default to zero. A Box Office scrape at 1 precedes default jobs, and a check at −1 follows them. Running work continues. A busy location leaves the second slot available to other locations.
### Triage a failed or missed run

1. Match the expected schedule and window to its tick. For a missing or failed tick, check whether the trigger is enabled, the daemon is healthy and the code location loads. An evaluation can also intentionally skip. Check for an existing run before submitting one for the missed window.
2. If there is a run, inspect its events and last executed step. For a queued run, confirm location and global capacity. For STARTING, inspect daemon and worker startup logs. For a failed step or timeout, use the step metadata or saved application state to find its Modal call and revision.
3. Check the call and writer state before a fresh submission. A Dagster failure or cancellation can leave Modal running. Inspect application reservations and locks, such as e4Nf6's `state/account_id=<id>/writer.json`, Box Office's Modal orchestration state and relevant `run_manifests/<key>/writer.lock`. If submission is ambiguous or another writer owns the output, pause overlapping triggers and keep replay on hold. For a Box Office disconnected wait with a recorded call, [re-execute from failure to reattach](https://github.com/ethanfuerst/box-office-tracking/blob/main/docs/orchestration.md#call-reconciliation-and-manual-retry) under the same root run ID.
4. Read the asset check's `issues` metadata and compare authoritative Spaces objects, Google Sheets or Supabase output with the expected window. Look for changed objects or committed rows ahead of the last confirmed receipt. If outputs already validate, avoid a duplicate write. For terminal failed work, reconcile partial outputs and confirm all writers have stopped before using the application's supported repair or retry. For Box Office publication, follow the [destination verification and retry procedure](https://github.com/ethanfuerst/box-office-tracking/blob/main/docs/orchestration.md#publication-visibility-and-recovery). If canonical input is stale, repair the canonical scrape, verify `canonical_inputs`, then retry publication with validated inputs.

### Canceling an active run

**Destructive action:** Canceling can stop a worker mid-write. On the Chronos host, copy the full run ID from Dagster and confirm the job and code location. Use the daemon for cancellation. The authenticated webserver has no Docker socket. If someone already tried the UI, read the latest run events and refresh the run and worker state before deciding what to do. Leave “Force termination immediately” unchecked if the UI dialog is open.

Run the following in Bash. Start with `inspect` and follow the instructions for the reported state below. For a cancellation request, set `action=cancel`, fill in `expected_job`, `expected_location` and `expected_status` from the verified run, and set `expected_worker` to its full container ID for `STARTED` or leave it empty for `QUEUED`. Rerun the block with those values.

```bash
cd /opt/chronos/current
source deploy/compose.sh
compose_for_images images.env

run_id='<full-run-id>'
action=inspect
expected_job=''
expected_location=''
expected_status=''
expected_worker=''

"${compose[@]}" exec -T daemon python - "$run_id" "$action" "$expected_job" "$expected_location" "$expected_status" "$expected_worker" <<'PY'
import sys
from contextlib import closing

import docker
from dagster import DagsterInstance

run_id, action, job, location, status, worker_id = sys.argv[1:]


def identity(run):
    origin = run.remote_job_origin
    location = origin.repository_origin.code_location_origin.location_name if origin else None
    return run.job_name, location, run.status.name, run.tags.get("docker/container_id", "")


with DagsterInstance.get() as instance:
    run = instance.get_run_by_id(run_id)
    if run is None:
        raise SystemExit("Run ID not found. Hold replay.")
    observed = identity(run)
    print(f"{run_id}: job, location, status, worker = {observed}", flush=True)
    if action == "inspect":
        sys.exit(0)
    if run.is_finished or run.status.name == "CANCELING":
        sys.exit("No cancellation sent. Reconcile the existing run and worker state.")
    if action != "cancel" or status not in {"QUEUED", "STARTED"} or observed != (job, location, status, worker_id):
        sys.exit("Invalid request or changed run identity. Inspect again and hold replay.")

    with closing(docker.from_env()) as client:
        workers = client.containers.list(all=True, filters={"label": f"dagster/run_id={run_id}"})
        if status == "QUEUED":
            if worker_id or workers:
                sys.exit("Queued run has worker evidence. Hold replay.")
        else:
            if len(workers) != 1 or workers[0].id != worker_id:
                sys.exit("Worker missing or ambiguous. Hold replay.")
            worker = client.containers.get(worker_id)
            if worker.labels.get("dagster/job_name") != job or worker.status != "running":
                sys.exit("Worker identity or state changed. Hold replay.")

    fresh = instance.get_run_by_id(run_id)
    if fresh is None or identity(fresh) != observed:
        sys.exit("Run changed before cancellation. Inspect again and hold replay.")
    if not instance.run_coordinator.cancel_run(run_id):
        sys.exit("Cancellation request failed. Inspect again and hold replay.")
    print("Cancellation requested. Verify Dagster and Docker before replay.")
PY
```

- **QUEUED:** Prefer canceling while the location's active run still holds its slot. The daemon can dequeue concurrently. Verify the target becomes `CANCELED` and disappears from the queue. Check run events and Docker for worker activity, including after capacity returns. If the run enters `STARTING` or acquires a worker, stop and reconcile before sending another request.
- **STARTED:** Before requesting cancellation, compare the recorded worker ID with `docker ps -a --no-trunc --filter "label=dagster/run_id=$run_id" --format '{{.ID}} {{.Status}}'` and inspect the exact ID with `docker inspect --type container --format '{{.Id}} {{.State.Status}} {{index .Config.Labels "dagster/run_id"}} {{index .Config.Labels "dagster/job_name"}}' "$expected_worker"`. Stop on any mismatch. After requesting cancellation, confirm that exact worker exited with `docker wait "$expected_worker"` or its Docker `die` event, then verify final Dagster status `CANCELED`. If waiting does not return by the cancellation deadline, interrupt the wait and reconcile.
- **CANCELING or terminal:** Refresh the events and inspect the exact worker without submitting another request. Dagster can mark a run `CANCELED` after the 300-second timeout and a monitor poll (every 30 seconds) while the worker is still running. If Docker is inaccessible, restore inspection access and check the recorded ID, run and job labels, and worker exit evidence. If the worker is missing, look for a matching Docker exit event and reconcile with Dagster's events. Keep retries on hold for surviving workers, missing evidence, conflicting state or errors. Never stop a container by name alone or force the Dagster state.

Before replay, separately verify any Modal calls have finished or been canceled, confirm writer locks are released, and reconcile partial outputs against the authoritative stores using the repair guidance above. Leave locks in place if ownership is uncertain. A `CANCELED` record alone never authorizes replay.

### Changing queue capacity

1. Verify the deployed definitions include the location-scoped e4Nf6 repair and fiscal validation sensors and the Box Office publication input gate. Check `free -m`, `docker stats --no-stream` and `make status` before proceeding.
2. Record enabled schedules and sensors, pause them and backfills, and suspend manual submissions. Let queued, starting, running and canceling work finish. Verify zero outstanding runs, pending retries and remote writers. Reconcile disconnected calls before proceeding. Existing queue entries do not pass through submission again.
3. Deploy the reviewed runtime through the Dagster workflow. Check daemon liveness, PostgreSQL readiness and all locations. Resume triggers in their recorded states. Check for missed ticks and verify run tags, overlap across locations and serialization within each location. Watch memory, swap, worker startup and daemon heartbeats during the first overlap.
4. If pressure persists, a heartbeat fails or attribution is wrong, pause triggers immediately. Stop the daemon to halt dequeue if necessary. Let workers finish, reconcile remote calls and cancel only confirmed unstarted queued requests before replay. Restore `max_concurrent_runs: 1` in [dagster.yaml](../dagster/dagster.yaml) through a reviewed runtime release. Lowering the limit does not terminate workers. Verify one active run and another location queued before restoring triggers.

### Legacy queue cleanup

The native queue superseded the custom coordinator and worker mount from [PR #24](https://github.com/ethanfuerst/chronos/pull/24) in [PR #25](https://github.com/ethanfuerst/chronos/pull/25). Current workers use Dagster's built-in coordinator.

**Destructive cleanup:** If `/opt/chronos/application_queue.py` remains, remove it only after verifying the native configuration is live and every legacy worker has exited. Any deliberate recovery to a legacy release requires the matching installer and runtime together. Pause and drain before switching coordinators. Queued runs retain their original tags.

### Queue verification

Dagster 1.13.33 routes schedules (`_scheduler/scheduler.py`), sensors (`_daemon/sensor.py`), automatic retries (`_daemon/auto_run_reexecution`) and job and asset backfills (`_core/execution/{job_backfill,submit_asset_runs}.py`) through `instance.submit_run`. Manual GraphQL launches use the same coordinator. Direct Modal, CLI in-process execution and sensor evaluation itself bypass the queue. Keep direct writes outside scheduled work.

The isolated Compose drill documented on 2026-12-17 used PostgreSQL 17, DockerRunLauncher, six synthetic gRPC locations and in-process waits standing in for Modal. With five slots, submit A(+9), A(+8, conflicting application tag), B/C/D(+1), E(−1), F(+3) via GraphQL before dequeue. A/B/C/D/F overlapped. The second A and earlier low-priority E stayed queued. All seven finished. At two slots, two of three distinct locations ran together. After draining and restarting against the same database with one slot, one ran and two waited. Daemon liveness and PostgreSQL readiness passed during overlap.

With the stack pinned to one CPU, five simultaneous workers took 29–31 seconds from submission to start. Aggregate Docker stats sampled every few seconds peaked near 1,705 MiB and saturated the core. Across two-worker samples the stack peaked near 1,291 MiB. With two slots both workers started in 10–11 seconds and briefly saturated the core. Keep the two-slot limit on the 2 vCPU, 4 GiB host until production measurements justify increasing it. These synthetic samples exclude host overhead and do not bound production peaks.

## Rollback, upgrades, and disaster recovery

Use [gateway rollback](operations.md#gateway-rollback) for browser access incidents, [release recovery](operations.md#recover-an-interrupted-release) for failed deployments, and [database backup and restore](operations.md#database-backup-and-restore) for storage recovery. If the live Modal revision and Dagster image disagree, pause the affected schedule and reconcile the pair using [location rollback](operations.md#roll-back-or-retire-a-location).

## Tested scenarios and limitations

Verified during rollout (2026-12-14 UTC):

- **Infrastructure outage & recovery:** Controlled probe-timer suspension through grace and restoration delivered both outage and recovery emails from the dedicated outage sender.
- **Application alert & recovery delivery:** Isolated ephemeral drills across `fiscal-pipeline`, `e4nf6`, and `box-office-tracking` delivered one incident email and one recovery email per location, suppressed duplicate alerts, withheld project heartbeats on failed read-only checks, and detected missed ticks.
- **Earlier single-slot restart drill:** Isolated Compose stack drill verified `run_monitoring_enabled=True`, `max_resume_run_attempts=0`, `max_concurrent_runs=1`, and clean daemon restart persistence with zero duplicate launches.
- **Off-host encrypted restore:** Isolated local `pg_dump -Fc | age` → `age -d | pg_restore --exit-on-error --single-transaction` drill against the pinned PostgreSQL 17 image restored expected rows cleanly in under 15 seconds and cleaned up its temporary volume.
- **Known limitations:** Live public-site UptimeRobot incident delivery remains untested on production monitors (monitors are active at 5-minute intervals); production ciphertext decryption uses the owner's off-host `age` identity when needed.
