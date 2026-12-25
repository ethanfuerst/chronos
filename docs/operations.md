# Dagster operations

## Operator access

Authenticated browser access uses Cloudflare Tunnel and Cloudflare Access at `https://<chronos-hostname>` so operators can sign in without a VPN client. When root-only `/etc/chronos/tunnel.env` (mode `0600`, containing `CLOUDFLARE_TUNNEL_TOKEN`) is present on the host, `deploy/compose.sh` enables `dagster/compose.tunnel.yaml`, running a digest-pinned `cloudflared` container on a dedicated `tunnel` Docker network shared only with `webserver`. The tunnel routes `https://<chronos-hostname>` to `http://webserver:3000`; PostgreSQL, code location gRPC services, and host ports stay unreachable from the tunnel and the DigitalOcean firewall remains closed to all inbound traffic. Tailscale remains active for SSH, deployments, and fallback UI access (`tailscale serve status` or an SSH tunnel to `127.0.0.1:3000`), with Funnel disabled.

Manage approved user identities, OAuth identity provider settings (GitHub or Google OAuth with passkey/2FA and Email OTP disabled), and session duration (24 hours) in Cloudflare Zero Trust Access, covering the entire hostname (`/*`, including `/graphql` and WebSockets). Keep the Cloudflare account protected with passkey/2FA and store a backup copy of `CLOUDFLARE_TUNNEL_TOKEN` in 1Password.

### Gateway rollback

Disable the public hostname route in Cloudflare Zero Trust for immediate fallback to private access. **Destructive configuration change:** To remove the local connector, preserve the token securely, then remove or empty `/etc/chronos/tunnel.env` and run `make deploy`. Compose removes the orphaned `cloudflared` container. Verify Tailscale or SSH-tunneled access first.

## Independent releases

Run the [Dagster workflow](../.github/workflows/dagster.yaml) on `main`. A runtime release reconciles the whole stack and preserves the current and previous application image digests. For an application release, provide the registered location and a full `ghcr.io/<owner>/<approved-package>@sha256:<digest>` reference. Choose `rollback` with the location to restore its previous healthy digest when available.

All host changes pass the Terraform gate and share the production queue and host lock. The host records the configuration commit in `/opt/chronos/current/revision` and image references in `images.env`.

### Retry a release

First compare GitHub Actions results with the deployed revision, workspace and image pins in [interrupted-release recovery](#recover-an-interrupted-release). A queued location **deploy** revalidates its original digest against current Chronos main and the Terraform gate before SSH. It refreshes once if main moves again and stops on further drift. Runtime and rollback requests reject stale revisions. See [PR #26](https://github.com/ethanfuerst/chronos/pull/26).

If the desired location digest is already recorded and live, verify its matching Modal revision. Otherwise correct the reported failure and dispatch an explicit deploy with the intended digest after reconciling outstanding work. A rollback consumes its previous pin on success. Follow the rollback procedure below for an uncertain result.

## Add a Modal app to Dagster

A **Modal app** groups the deployed functions that perform the work. A **Dagster code location** serves the asset definitions, jobs and schedules that orchestrate those functions. Register the location once in Chronos. After that, the application repository can add assets and change dependencies through its own releases.

### One-time setup

| Where | What to configure |
| --- | --- |
| Application repository | Define the Modal app and functions alongside the Dagster definitions. Build a lightweight gRPC and run image with Dagster versions compatible with Chronos. Load definitions without credentials and use the in-process executor to call Modal from the run container. |
| Modal | Store data access credentials in Modal Secrets and attach them to the functions that need them. Use separate identities for deployment and runtime calls. |
| Chronos repository | Add a Compose service and workspace entry for the location on port 4000. Add the location to the ordered registration list in `deploy/compose.sh`. That list drives Compose selection, workspace assembly, retained current and previous pins, and creation of mode `0700` monitoring directories. Register the location and package in `deploy/validate-release.sh` and `deploy/location.sh`. Merge and verify the runtime release before the first application deployment. |
| GitHub Container Registry | Create a private package. Grant the application workflow push access, Chronos Actions read access to verify visibility and the host read-only pull access. |
| Application repository’s GitHub environment | Restrict deployment to `main`. Store the Modal deployment credentials and a dispatch token scoped to Chronos with Actions write permission. Keep host and Terraform credentials in Chronos. |
| Chronos host | Before first deploy, provision a nonempty, root-owned regular file at `/etc/chronos/<location>-modal.toml` with mode `0600` and credentials scoped to that location’s runtime identity. In the service’s `DAGSTER_CONTAINER_CONTEXT`, mount that file read-only into this location’s run containers and point `MODAL_CONFIG_PATH` at the mounted path. Preserve the compute log volume and bind-mount `/etc/chronos/monitoring/<location>` read-only at `/run/chronos/monitoring`. |

### Release and verify

1. From trusted application CI on `main`, test the definitions, deploy the Modal functions and publish the matching private image. Retain the previous compatible pair for rollback.
2. Dispatch the [Chronos Dagster workflow](../.github/workflows/dagster.yaml) on `main` with `operation=deploy`, `location=<registered-location>` and `image=ghcr.io/<owner>/<approved-package>@sha256:<digest>`.
3. Check the Chronos deployment result. The host verifies that the gRPC server loads definitions and advertises the requested digest through `DAGSTER_CURRENT_IMAGE`. DockerRunLauncher uses that image for runs. The first deployment reloads the workspace by recreating the webserver and daemon. Subsequent updates replace only the selected service.
4. After first deployment, add the location to `deploy/probe.py`’s `LOCATIONS` and deploy the update promptly. The production probe checks exact membership and can alert on the extra location until the update is active. Confirm the location and asset graph in Dagster. Run a safe materialization and verify the corresponding Modal call before enabling a schedule. Drain any previous scheduler’s outstanding work before switching over.

### Roll back or retire a location

1. Before an authorized manual location dispatch, confirm the installed handler matches the reviewed release with `ssh "$CHRONOS_HOST" 'cat /opt/chronos/current/revision; sha256sum /opt/chronos/current/deploy/location.sh'`. Compare the checksum with `git show <installed-revision>:deploy/location.sh | shasum -a 256` and confirm that revision includes rollback history consumption. Pause affected schedules and drain queued and active Dagster runs and outstanding Modal calls.
2. Privately capture the selected location’s current and previous pins. Set `key=FISCAL_PIPELINE_IMAGE`, `key=E4NF6_IMAGE` or `key=BOX_OFFICE_TRACKING_IMAGE` for the selected location, then run `ssh "$CHRONOS_HOST" "grep -E '^(${key}|PREVIOUS_${key})=' /opt/chronos/current/images.env"`. Identify the application commit and Modal revision matching the intended digest. Keep the pins and live output private.
3. For rollback, run `make rollback LOCATION='<registered-location>'` with `IMAGE` unset, or dispatch with `operation=rollback`, the location and an empty image. Successful Compose health and Dagster repository and image checks commit the restored pin and consume its previous entry. A failed release attempts to restore the original service configuration.
4. If the dispatch or deployment response is lost, never rerun rollback. Run `gh run list --workflow dagster.yaml --branch main` and `gh run view <run-id>` to inspect queued, running and completed releases. Wait for relevant queued or running deployments to settle. Compare both pins against the snapshot. On the host, check the selected container’s image with `docker inspect --format '{{.Config.Image}}' chronos-<location>-1` and check the gRPC image from the daemon with `docker exec chronos-daemon-1 python -c 'import sys; from dagster._grpc.client import DagsterGrpcClient; print(DagsterGrpcClient(host=sys.argv[1], port=4000).get_current_image())' <location>`. If the intended digest is already live and recorded, no further Chronos dispatch is needed. An intervening release can repopulate the previous entry. Reconcile newer releases and resolve disagreements among workflow results, live images and pins before authorizing any retry. Send an explicit `operation=deploy` with the location and the reviewed full digest for an authorized retry.
5. Restore the matching Modal revision through the application deployment workflow. Verify the Dagster and Modal pair with a safe materialization and its corresponding Modal call before resuming schedules.

**Destructive retirement:** To retire a location, disable its publisher and schedules and drain queued runs, active runs and remote calls. Remove it from `deploy/probe.py`’s `LOCATIONS` before retiring the service. Coordinate the changes closely because the probe checks exact membership and can alert on an extra or missing location during the transition. Under the host deployment lock, remove both current and previous image entries and reconcile Compose and the workspace, including recreating the webserver and daemon. Verify the remaining services and production probe, then remove the shell registration, overlays and runner and host package mappings. Revoke the retired runtime credential and remove its Modal configuration and monitoring directory after verification.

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

**Scheduled cleanup:** The daily `chronos-cleanup.timer` runs under the deployment lock. See [worker and log cleanup](runbook.md#worker-and-log-cleanup) for retention, a read-only preview and recovery.

**Manual disk maintenance:** During an idle window, use `docker system df -v` to inspect usage. Confirm there are no in-flight runs or deployments and coordinate with the deployment lock before cleanup. Leave worker removal to the scheduled service. Check the current and previous digests in `images.env` and keep those images, the current runtime and PostgreSQL. Remove only inspected, unused image references with `docker image rm <reference>`. For aged build cache, use `docker builder prune --filter until=336h` during an idle build window. Retain volumes.

## Recover an interrupted release

1. Stop new release dispatches and let any queued deployment finish or cancel it before it can mutate the host. Pause affected schedules, or keep the Dagster clients stopped if migration may have started. On the host, check the holder of `/run/chronos.lock` with `sudo lslocks`. Wait for the holder to exit before changing anything.
2. Privately compare the running Compose containers and their image IDs, health and workspace mounts with `readlink -f /opt/chronos/current`, that release’s `revision`, `images.env` and `dagster/workspace.active.yaml`. Check both clients’ mounted workspace contents and loaded locations. Compare active and previous pins with the intended release. A failed workflow can be a lost acknowledgement after promotion. A release can also switch containers before promotion leaves `current` pointing at the old release. Verify which happened before retrying. A completed rollback consumes its previous pin. If another release has happened since, choose and explicitly deploy the verified digest.

| Reported stage | Safe next action |
| --- | --- |
| Stopping clients or starting PostgreSQL | Check which clients stopped and verify PostgreSQL health. Proceed with a new runtime dispatch only after verifying migration did not begin and confirming the target release. |
| Database migration or runtime switch | Keep clients stopped while checking migration logs and schema compatibility against the intended runtime. After confirming the target and reconciling outstanding writes, retry the same intended runtime. On an interrupted switch the retry checks that all three Dagster storage revisions match the candidate runtime before rerunning migration. If the check fails, keep the clients stopped and inspect the schema privately. For incompatible state, restore the matching verified pre-upgrade backup and runtime together using [database backup and restore](#database-backup-and-restore). |
| Replacing or validating a location, updating the workspace, or recreating clients | Verify the recorded pin, actual location image, both workspace mounts and loaded repositories after compensation. Correct the cause before dispatching the explicitly chosen digest. For a runtime workspace failure, verify whether any services switched before dispatching again. |
| Promoting the release or pins | Compare actual services, workspace and pins with the recorded and intended release. If they differ, keep affected schedules paused and restore a consistent configuration before dispatching. |
| Setting up timers | Check whether the release was promoted successfully. If live services and the promoted revision and pins agree, rerun the same deployment to reinstall the units and verify that the cleanup, backup and probe timers are each enabled and active. |
| Containing a runtime failure or restoring the previous location configuration | Keep affected schedules paused. For a runtime failure, verify both clients have stopped. For a location failure, restore the recorded location image and workspace from the reviewed release, reconcile both clients and verify the loaded definitions before dispatching again. |
| Generic failure or lost SSH connection | Inspect the host privately for an active lock holder and compare the live and recorded release before choosing the applicable recovery action above. |

A location retry can record its selected pins if the live services, mounted workspace files and loaded definitions already match that candidate. If they match neither the recorded release nor the explicit candidate, reconcile the drift privately before dispatching.

Reconcile in-flight Dagster runs and outstanding Modal or Spaces writes before resuming schedules. Check client health and confirm the expected repositories have loaded.

## Database backup and restore

Before a Dagster schema upgrade, run `sudo systemctl start chronos-backup.service` on the host and verify the new private object. The daily timer runs at 03:00 UTC. Inspect failures privately with `sudo journalctl -u chronos-backup.service`. The backup streams a custom PostgreSQL dump through age and uploads ciphertext to `dagster/` in a separate bucket with a 30-day expiration rule. Keep the recovery identity off the host. The root-only `/etc/chronos/backup.env` contains only `SPACES_REGION`, `BACKUP_BUCKET`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and the public `AGE_RECIPIENT`. Use a key restricted to objects in the backup bucket.

**Destructive operation:** Restore writes database state. The drill below is for disposable local PostgreSQL only. Cleanup deletes its verified container, network and volume. Run the drill from the repository root on a trusted workstation with an isolated local Docker engine, Docker Compose, Bash, jq, OpenSSL and age. Select the intended local Docker context and record its name and engine ID with `docker context show` and `docker info --format '{{.ID}}'`. Use a dedicated engine you can keep free of concurrent changes during the drill. Keep the archive and off-host recovery identity in separate readable files.

Save this block as `~/chronos-restore-drill.sh`. It starts only PostgreSQL and saves a local cleanup receipt before reading the archive.

```bash
#!/usr/bin/env bash
set -euo pipefail
umask 077

die() { printf '%s\n' "$*" >&2; exit 1; }

action=${1:-}
case "$action:$#" in
  restore:9 | cleanup:5) ;;
  *) die 'Supply the restore or cleanup arguments shown below.' ;;
esac
context=$2
engine=$3
RESTORE_PROJECT=$4
[[ $RESTORE_PROJECT =~ ^restore-[0-9a-f]{24}$ ]] || die 'Invalid restore project.'
for override in DOCKER_HOST DOCKER_CONTEXT DOCKER_CONFIG DOCKER_TLS DOCKER_TLS_VERIFY DOCKER_CERT_PATH "${!COMPOSE_@}"; do
  [[ -z ${!override+x} ]] || die "Unset $override before running the drill."
done
export COMPOSE_DISABLE_ENV_FILE=1
export DAGSTER_IMAGE=chronos-drill:local
export POSTGRES_PASSWORD=disposable-drill-only

current_context=$(docker context show)
[[ -n $context && $current_context == "$context" ]] || die 'Wrong Docker context.'
endpoint=$(docker context inspect "$context" --format '{{.Endpoints.docker.Host}}')
[[ $endpoint == unix:///* && -S ${endpoint#unix://} ]] || die 'Expected a local Unix socket.'
docker() { command docker --host "$endpoint" "$@"; }
compose() { docker compose -p "$RESTORE_PROJECT" -f dagster/compose.yaml "$@"; }
check_engine() {
  actual_engine=$(docker info --format '{{.ID}}')
  [[ -n $engine && $actual_engine == "$engine" ]] || die 'Wrong Docker engine.'
}
check_engine

volume="${RESTORE_PROJECT}_database"
network="${RESTORE_PROJECT}_default"
label="com.docker.compose.project=$RESTORE_PROJECT"
compose config --format json | jq -e --arg project "$RESTORE_PROJECT" --arg volume "$volume" --arg network "$network" '
  .name == $project and .volumes.database.name == $volume and
  (.volumes.database.external // false | not) and
  .networks.default.name == $network and (.networks.default.external // false | not) and
  (.services.postgres.volumes | any(.type == "volume" and .source == "database" and .target == "/var/lib/postgresql/data"))
' >/dev/null || die 'Unexpected Compose project, volume or network.'

project_resources() {
  local filter
  for filter in "label=$label" "name=^${RESTORE_PROJECT}[-_]" "name=^${RESTORE_PROJECT}$"; do
    docker container ls -a --no-trunc --filter "$filter" --format 'container {{.ID}}' || return
    docker network ls --no-trunc --filter "$filter" --format 'network {{.ID}}' || return
    docker volume ls --filter "$filter" --format 'volume {{.Name}}' || return
  done | LC_ALL=C sort -u
}

volume_identity() {
  docker volume inspect "$volume" | jq -ceS --arg project "$RESTORE_PROJECT" --arg volume "$volume" '
    .[0] | select(.Name == $volume and .Driver == "local" and .Scope == "local" and
      .Labels["com.docker.compose.project"] == $project and
      .Labels["com.docker.compose.volume"] == "database" and (.CreatedAt | length > 0)) |
    {Name, CreatedAt, Mountpoint, Labels}
  '
}

read_resources() {
  container=$(docker container ls -aq --no-trunc --filter "label=$label")
  [[ $container =~ ^[0-9a-f]{64}$ ]] || die 'Expected one project container.'
  docker container inspect "$container" | jq -e --arg project "$RESTORE_PROJECT" --arg volume "$volume" --arg network "$network" '
    .[0] | .Config.Labels["com.docker.compose.project"] == $project and
      .Config.Labels["com.docker.compose.service"] == "postgres" and
      (.Mounts | length == 1 and any(.Type == "volume" and .Name == $volume and .Destination == "/var/lib/postgresql/data")) and
      (.NetworkSettings.Networks | keys == [$network])
  ' >/dev/null || die 'Unexpected PostgreSQL container, mount or network.'
  network_id=$(docker network inspect "$network" | jq -er --arg project "$RESTORE_PROJECT" --arg name "$network" --arg container "$container" '
    .[0] | select(.Name == $name and .Labels["com.docker.compose.project"] == $project and
      .Labels["com.docker.compose.network"] == "default" and
      ((.Containers // {}) | keys - [$container] | length == 0)) | .Id | select(length == 64)
  ')
  volume_info=$(volume_identity)
  inventory=$(project_resources)
  [[ $inventory == "$(printf 'container %s\nnetwork %s\nvolume %s' "$container" "$network_id" "$volume")" ]] ||
    die 'Missing or unexpected project resources.'
  attached=$(docker container ls -aq --no-trunc --filter "volume=$volume")
  [[ $attached == "$container" ]] || die 'Unexpected database volume attachments.'
}

receipt_contents() {
  jq -nS --arg context "$context" --arg endpoint "$endpoint" --arg engine "$engine" \
    --arg project "$RESTORE_PROJECT" --arg container "$container" --arg network "$network_id" \
    --argjson volume "$volume_info" '{context: $context, endpoint: $endpoint, engine: $engine,
      project: $project, container: $container, network: $network, volume: $volume}'
}

if [[ $action == cleanup ]]; then
  receipt=$5
  [[ -f $receipt && -r $receipt ]] || die 'Missing cleanup receipt.'
  read_resources
  saved=$(cat -- "$receipt")
  live=$(receipt_contents)
  [[ $saved == "$live" ]] || die 'Cleanup receipt does not match the live project.'
  check_engine
  docker container stop "$container"
  docker container rm "$container"
  docker network rm "$network_id"
  check_engine
  live_volume=$(volume_identity)
  [[ $live_volume == "$volume_info" ]] || die 'Database volume identity changed.'
  docker volume rm "$volume"
  exit
fi

ARCHIVE=$5
IDENTITY_FILE=$6
run_id=$7
expected_runs=$8
expected_events=$9
[[ -f $ARCHIVE && -r $ARCHIVE && -f $IDENTITY_FILE && -r $IDENTITY_FILE ]] ||
  die 'Expected readable archive and identity files.'
[[ -n $run_id && $expected_runs == 1 && $expected_events =~ ^[1-9][0-9]*$ ]] ||
  die 'Supply a known run ID, one run and its positive event count.'
inventory=$(project_resources)
[[ -z $inventory ]] || die 'Restore project already has resources.'
check_engine
printf 'Restore project: %s\n' "$RESTORE_PROJECT"
compose up -d --wait postgres
read_resources
state=$(docker container inspect --format '{{.State.Running}} {{.State.Health.Status}}' "$container")
[[ $state == 'true healthy' ]] || die 'PostgreSQL is not healthy.'
receipt=$(mktemp "${TMPDIR:-/tmp}/chronos-restore.XXXXXXXX")
receipt_contents >"$receipt"
printf 'Cleanup receipt: %s\n' "$receipt"

if ! age -d -i "$IDENTITY_FILE" "$ARCHIVE" |
  compose exec -T postgres pg_restore --exit-on-error --single-transaction --no-owner --no-privileges -U dagster -d dagster; then
  die 'Decrypt or restore failed. Keep the archive, identity and cleanup receipt.'
fi
counts=$(compose exec -T postgres psql -XAt -v ON_ERROR_STOP=1 -v "run_id=$run_id" -U dagster -d dagster <<'SQL'
SELECT (SELECT count(*) FROM runs WHERE run_id = :'run_id'),
       (SELECT count(*) FROM event_logs WHERE run_id = :'run_id');
SQL
)
[[ $counts == "$expected_runs|$expected_events" ]] || die 'Unexpected run or event count.'
printf 'Verified run and event counts: %s\n' "$counts"
```

Generate a fresh project and replace the example arguments with your recorded context and engine ID, ciphertext and identity paths, and a known run ID and its expected event count.

```bash
RESTORE_PROJECT="restore-$(openssl rand -hex 12)"
bash ~/chronos-restore-drill.sh restore '<context>' '<engine-id>' "$RESTORE_PROJECT" \
  '/path/to/backup.dump.age' '/path/to/recovery-identity.txt' '<run-id>' 1 '<event-count>'
```

Stop at the verified counts. If decrypt, restore or verification fails, inspect the error output privately. On the same verified context and engine, use the disposable exports from the script with `docker compose -p "$RESTORE_PROJECT" -f dagster/compose.yaml ps -a` or replace `ps -a` with `logs postgres`. Keep the original archive and the off-host identity. Generate a fresh project for each retry. If startup failed before a receipt was printed, review the partial resources separately.

Keep the printed project and receipt path in a private location. To clean up from a new shell, select the same context, return to the repository root and substitute the original values. The script compares the receipt with live resources before teardown and checks the volume again before removal.

```bash
bash ~/chronos-restore-drill.sh cleanup '<context>' '<engine-id>' '<restore-project>' '<cleanup-receipt-path>'
```

### Host backup and rollback

Keep schedules disabled until outstanding writes have been reconciled with the application stores. Production database replacement and full host recovery remain unverified. The dated isolated restore evidence is in the [runbook](runbook.md#tested-scenarios-and-limitations). An incompatible schema requires a matching pre-upgrade database and runtime. Image rollback alone leaves the migrated database intact. Compute logs live in the Docker volume outside PostgreSQL. Recover them separately from a weekly Droplet backup if needed. Restore the host backup into an isolated Droplet and copy the compute-log data back during a maintenance window.
