# Chronos runbook

## Chronos heartbeat

The host runs `chronos-probe.timer` every five minutes. The probe requires a response from the loopback Dagster GraphQL endpoint, current heartbeats from all required daemons, loaded definitions and healthy gRPC checks for the three production locations, and a PostgreSQL `SELECT 1`. Healthchecks.io detects a missed ping after a five-minute grace period and detects recovery when the probe succeeds again. Configure its down and up webhooks to call the email provider directly with the verified outage sender. A dedicated sending key and a check-specific integration keep delivery independent of Chronos and scoped to this alert. UptimeRobot checks public application websites separately.

Save the UUID-based Healthchecks.io ping URL in the root-owned `/etc/chronos/heartbeat-url` with mode `0600`. The runtime install enables the timer. The probe sends only a success ping. It writes backup upload age and failed sensor evaluations to the journal separately from heartbeat delivery. A backup upload older than 30 hours warrants checking the backup timer and the actual encrypted object. The upload timestamp confirms delivery, while a [restore drill](operations.md#database-backup-and-restore) verifies recoverability. Sensor diagnostics identify the affected location. Inspect details privately in Dagster.

1. Run `make status` and `make logs` with `CHRONOS_HOST` set to the private SSH alias. If the host is unreachable, check the Droplet and Tailscale status through their dashboards.
2. On the host, inspect `systemctl status chronos-probe.timer` and `journalctl -u chronos-probe.service --since '15 min ago'`. Check the named dependencies before starting `systemctl start chronos-probe.service` to retest. If only delivery fails, check the credential exists, the provider status and outbound HTTPS.
3. In Dagster, verify all locations, schedules, recent ticks and active runs. Compare application outputs with expected stored objects before retrying. Check a recovered heartbeat and the next scheduled run after a host restart.
4. Check capacity with `uptime`, `free -m`, `df -h /` and `docker stats --no-stream`. For database growth, run `docker exec chronos-postgres-1 psql -XAtw -U dagster -c 'SELECT pg_database_size(current_database())'` and record the result alongside disk usage over time.

## Run watchdog and queue

Dagster marks a run that stays in STARTING for five minutes as failed and checks active workers every 30 seconds. Automatic worker resume is disabled. The deployment fallback allows 150 hours because the current longest chained job can call three remote functions with four 12-hour attempts each. An application can set the reserved `dagster/max_runtime` tag in seconds to match its own remote limits. Set alert deadlines independently of the watchdog so late or stalled output is visible earlier.

Chronos runs one job at a time. Keep the existing publication priority. Queue manual backfills with `dagster/priority=-1` and scope each run to one bounded batch. Check the next scheduled tick and active or queued work before launching another batch. A new high-priority run can overtake lower-priority queued work, while an active run holds the slot until it exits.

A failed or timed-out Dagster worker can leave a live Modal call. Inspect Modal and any application writer lock before retrying. Reattach to a known call or reconcile the authoritative output according to the application's orchestration guide. For a missing partition, confirm it was expected and identify a supported backfill range before replaying. Preserve the last good published data during an incident.

## Rollback

Use [independent release rollback](operations.md#roll-back-or-retire-a-location) for a location and restore its matching Modal revision. For a runtime rollback across the introduction of the host probe, pause the dedicated Chronos check during the maintenance window and disable the probe timer before restoring the known-good runtime. Re-enable monitoring when the compatible runtime and credential are back. Use the matching PostgreSQL backup if the runtime cannot read the current schema. See [operations](operations.md#database-backup-and-restore) for restore and upgrade precautions.
