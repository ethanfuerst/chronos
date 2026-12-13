# Dagster operations

## Architecture and access

Chronos runs Dagster OSS and PostgreSQL in Docker Compose on a DigitalOcean Droplet. Dagster coordinates workloads that execute on Modal. PostgreSQL stores orchestration history, while Spaces is authoritative for stored application data. A materialization or run record can outlive an object and an object can exist without a successful Dagster event. Check Spaces before retrying a run that may already have written its output.

Access the UI at the HTTPS URL shown by `tailscale serve status` on the host. Only authorized tailnet clients can access it. The webserver binds to loopback on the host and Funnel stays disabled. The budget estimate is $14.40/month for the Droplet and weekly host backups, excluding incremental Spaces and service usage. See the [infrastructure inventory](provisioning.md) for resource details.

## Independent releases

Run the [Dagster workflow](../.github/workflows/dagster.yaml) on `main`. A runtime release reconciles the whole stack. With `ENABLE_SAMPLE=true`, it initializes both test locations from the same private package. Use `publish` to rebuild and update one test location. Use `deploy` with a full `ghcr.io/<owner>/<approved-package>@sha256:<digest>` reference to select an existing release. Choose `rollback` to restore that location's previous healthy digest. A first deployment has no rollback target.

Keep dispatch credentials in a main-only environment in the trusted publishing repository. Scope the dispatch credential to Chronos with Actions write permission. Store it as an environment secret in the application repository and restrict that environment to main. Dispatch `dagster.yaml` with ref `main`, operation `deploy`, the registered location and its full immutable image. Never pass host or Terraform credentials to application repositories. Register each new service and workspace entry, repository allowlist and dispatch choice by reviewed change before enabling its publisher. The `budgeting` location accepts the private `fiscal-pipeline-dagster-private` package from the Chronos repository owner. Grant Chronos Actions package access for the visibility check and grant the host read-only pull access. Budgeting is absent until its first successful deploy and works independently of smoke mode. Each trusted main workflow builds and pushes its own private image with compatible Dagster dependencies, grants the host read-only pull access, and dispatches the digest after the matching Chronos registration merges. The code server advertises its deployed digest through `DAGSTER_CURRENT_IMAGE`, which DockerRunLauncher uses for runs.

All host changes pass the Terraform gate and share the production queue and host lock. The host records the configuration commit in `/opt/chronos/current/revision` and image references in `images.env`. A location update pulls the image, recreates just that service and verifies its definitions and advertised digest. The first budgeting deployment also recreates the daemon and webserver to load the expanded workspace. A failed deployment attempts to restore the previous configuration.

### Budgeting credentials and removal

Before launching budgeting runs, provision a root-owned mode-0600 Modal CLI configuration at `/etc/chronos/budgeting-modal.toml` using a dedicated runtime identity. Budgeting's gRPC launcher context mounts this file read-only into budgeting run containers and sets `MODAL_CONFIG_PATH`. Keep gRPC definition loading independent of credentials and use the in-process executor for the run. The gRPC service and other locations' runs do not receive the mount.

A failed first deploy removes the candidate automatically. To retire a successfully installed location with no prior image, stop its schedule and drain queued, running and remote work. On the host, acquire `/run/chronos.lock` with `flock` and work from `/opt/chronos/current`. Source `deploy/compose.sh`, run `compose_for_images images.env` and run `"${compose[@]}" rm -sf budgeting`. Remove the `BUDGETING_IMAGE` and `PREVIOUS_BUDGETING_IMAGE` lines from `images.env`, run `write_workspace images.env > dagster/workspace.active.yaml`, rebuild the Compose command with `compose_for_images images.env` and run `"${compose[@]}" up -d --no-deps --force-recreate --wait webserver daemon`. Verify the remaining locations and remove the retired runtime credential.

## Maintenance

Run the [Make targets](../Makefile) from the repository root. Set `CHRONOS_HOST` to a private SSH alias with access to Docker and the systemd units. GitHub workflow commands use the authenticated `gh` account.

| Command | Operation |
| --- | --- |
| `make deploy` | Deploy the current main runtime |
| `make deploy LOCATION=sample IMAGE='ghcr.io/<owner>/<package>@sha256:<digest>'` | Deploy one approved digest |
| `make status` | Inspect containers and timer schedules |
| `make logs` | View recent daemon logs and timer service journals privately |
| `make backup` | Run the encrypted database backup |
| `make rollback LOCATION=sample` | Restore the selected location's previous digest |

During an idle window, use `docker system df -v` to inspect usage. Confirm there are no in-flight runs or deployments and coordinate with the deployment lock before cleanup. Review exited containers carrying the `dagster/run_id` label and remove only containers for verified terminal runs using `docker container rm <id>`. Check the current and previous digests in `images.env` and keep those images, the current runtime and PostgreSQL. Remove only inspected, unused image references with `docker image rm <reference>`. For aged build cache, use `docker builder prune --filter until=336h` during an idle build window. Retain volumes.

## Database backup and restore

Before a Dagster schema upgrade, run `sudo systemctl start chronos-backup.service` on the host and verify the new private object. The daily timer runs at 03:00 UTC. Inspect failures privately with `sudo journalctl -u chronos-backup.service`. The backup streams a custom PostgreSQL dump through age and uploads ciphertext to `dagster/` in a separate bucket with a 30-day expiration rule. Keep the recovery identity off the host. The root-only `/etc/chronos/backup.env` contains only `SPACES_REGION`, `BACKUP_BUCKET`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and the public `AGE_RECIPIENT`. Use a key restricted to objects in the backup bucket.

Restore the downloaded archive on a trusted workstation into an empty, isolated database using the pinned PostgreSQL image. Start only PostgreSQL in a separate Compose project. Leave the daemon and code locations stopped. Set `RESTORE_PROJECT` to a unique local project name, `IDENTITY_FILE` to the private recovery identity file, and `ARCHIVE` to the downloaded ciphertext. Run the following in Bash from the repository root with disposable Compose credentials and image settings.

```bash
set -o pipefail
age -d -i "$IDENTITY_FILE" "$ARCHIVE" |
  docker compose -p "$RESTORE_PROJECT" -f dagster/compose.yaml exec -T postgres \
    pg_restore --exit-on-error --single-transaction --no-owner --no-privileges -U dagster -d dagster
```

Verify a known run and its events before cutover. To clean up the local restore, use the same project name to stop the database and remove only the temporary database volume.

```bash
docker compose -p "$RESTORE_PROJECT" -f dagster/compose.yaml down
docker volume rm "${RESTORE_PROJECT}_database"
```

Keep schedules disabled until outstanding writes have been reconciled with Spaces. An incompatible schema requires a matching pre-upgrade database and runtime. Image rollback alone leaves the migrated database intact. Compute logs live in the Docker volume outside PostgreSQL. Recover them separately from a weekly Droplet backup if needed. Restore the host backup into an isolated Droplet and copy the compute-log data back during a maintenance window.
