# Dagster operations

## Architecture and access

Chronos runs Dagster OSS and PostgreSQL in Docker Compose on a DigitalOcean Droplet. Dagster coordinates workloads that execute on Modal. PostgreSQL stores orchestration history, while Spaces is authoritative for stored application data. A materialization or run record can outlive an object and an object can exist without a successful Dagster event. Check Spaces before retrying a run that may already have written its output.

Authenticated browser access uses Cloudflare Tunnel and Cloudflare Access at `https://<chronos-hostname>` so operators can sign in without a VPN client. When root-only `/etc/chronos/tunnel.env` (mode `0600`, containing `CLOUDFLARE_TUNNEL_TOKEN`) is present on the host, `deploy/compose.sh` enables `dagster/compose.tunnel.yaml`, running a digest-pinned `cloudflared` container on a dedicated `tunnel` Docker network shared only with `webserver`. The tunnel routes `https://<chronos-hostname>` to `http://webserver:3000`; PostgreSQL, code location gRPC services, and host ports stay unreachable from the tunnel and the DigitalOcean firewall remains closed to all inbound traffic. Tailscale remains active for SSH, deployments, and fallback UI access (`tailscale serve status` or an SSH tunnel to `127.0.0.1:3000`), with Funnel disabled.

Manage approved user identities, OAuth identity provider settings (GitHub or Google OAuth with passkey/2FA and Email OTP disabled), and session duration (24 hours) in Cloudflare Zero Trust Access, covering the entire hostname (`/*`, including `/graphql` and WebSockets). Keep the Cloudflare account protected with passkey/2FA and store a backup copy of `CLOUDFLARE_TUNNEL_TOKEN` in 1Password. To roll back gateway access without affecting orchestration or Tailscale, remove or empty `/etc/chronos/tunnel.env` and run `make deploy` (which removes `cloudflared` via `--remove-orphans`), or disable the public hostname route in Cloudflare Zero Trust.

The budget estimate is $14.40/month for the Droplet and weekly host backups, excluding incremental Spaces and Modal usage; Cloudflare DNS, Tunnel, and Zero Trust Access run on Free tiers ($0/month). See the [infrastructure inventory](provisioning.md) for resource details.

## Independent releases

Run the [Dagster workflow](../.github/workflows/dagster.yaml) on `main`. A runtime release reconciles the whole stack and preserves the current and previous application image digests. For an application release, provide the registered location and a full `ghcr.io/<owner>/<approved-package>@sha256:<digest>` reference. Choose `rollback` with the location to restore its previous healthy digest when available.

All host changes pass the Terraform gate and share the production queue and host lock. The host records the configuration commit in `/opt/chronos/current/revision` and image references in `images.env`.

## Add a Modal app to Dagster

A **Modal app** groups the deployed functions that perform the work. A **Dagster code location** serves the asset definitions, jobs and schedules that orchestrate those functions. Register the location once in Chronos. After that, the application repository can add assets and change dependencies through its own releases.

### One-time setup

| Where | What to configure |
| --- | --- |
| Application repository | Define the Modal app and functions alongside the Dagster definitions. Build a lightweight gRPC and run image with Dagster versions compatible with Chronos. Load definitions without credentials and use the in-process executor to call Modal from the run container. |
| Modal | Store data access credentials in Modal Secrets and attach them to the functions that need them. Use separate identities for deployment and runtime calls. |
| Chronos repository | Add a Compose service and workspace entry for the location on port 4000. Update `deploy/compose.sh` and `deploy/install.sh` to assemble the workspace and preserve image pins. Register the dispatch choice and allowed GHCR repository in the Dagster workflow and `deploy/location.sh`. Merge and verify the runtime release before the first application deployment. |
| GitHub Container Registry | Create a private package. Grant the application workflow push access, Chronos Actions read access to verify visibility and the host read-only pull access. |
| Application repository’s GitHub environment | Restrict deployment to `main`. Store the Modal deployment credentials and a dispatch token scoped to Chronos with Actions write permission. Keep host and Terraform credentials in Chronos. |
| Chronos host | Provision a root-owned, mode `0600` Modal configuration for the runtime identity. In the service’s `DAGSTER_CONTAINER_CONTEXT`, mount that file read-only into this location’s run containers and point `MODAL_CONFIG_PATH` at the mounted path. Preserve the compute log volume. |

### Release and verify

1. From trusted application CI on `main`, test the definitions, deploy the Modal functions and publish the matching private image. Retain the previous compatible pair for rollback.
2. Dispatch the [Chronos Dagster workflow](../.github/workflows/dagster.yaml) on `main` with `operation=deploy`, `location=<registered-location>` and `image=ghcr.io/<owner>/<approved-package>@sha256:<digest>`.
3. Check the Chronos deployment result. The host verifies that the gRPC server loads definitions and advertises the requested digest through `DAGSTER_CURRENT_IMAGE`. DockerRunLauncher uses that image for runs. The first deployment reloads the workspace by recreating the webserver and daemon. Subsequent updates replace only the selected service.
4. Confirm the location and asset graph in Dagster. Run a safe materialization and verify the corresponding Modal call before enabling a schedule. Drain any previous scheduler’s outstanding work before switching over.

### Roll back or retire a location

If deployment fails, Chronos attempts to restore the previous configuration. For a release with a previous healthy digest, use `make rollback LOCATION='<registered-location>'` and restore the compatible Modal release.

To retire a location, disable its publisher and schedules and drain queued runs, active runs and remote calls. Under the host deployment lock, remove the service and its current and previous image entries, regenerate the workspace and recreate the webserver and daemon. Verify the remaining locations before removing the retired runtime credential and registration.

## Maintenance

See the [Chronos runbook](runbook.md) for the infrastructure heartbeat, Dagster watchdog and incident response.

Run the [Make targets](../Makefile) from the repository root. Set `CHRONOS_HOST` to a private SSH alias with access to Docker and the systemd units. GitHub workflow commands use the authenticated `gh` account.

| Command | Operation |
| --- | --- |
| `make deploy` | Deploy the current main runtime |
| `make deploy LOCATION='<registered-location>' IMAGE='ghcr.io/<owner>/<package>@sha256:<digest>'` | Deploy one approved digest |
| `make status` | Inspect containers and timer schedules |
| `make logs` | View recent daemon logs and timer service journals privately |
| `make backup` | Run the encrypted database backup |
| `make rollback LOCATION='<registered-location>'` | Restore the selected location's previous digest |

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
