# Dagster operations

## Independent releases

Run the [Dagster workflow](../.github/workflows/dagster.yaml) on `main`. A runtime release reconciles the whole stack. With `ENABLE_SAMPLE=true`, it initializes both test locations from the same private package. Use `publish` to rebuild and update one test location. Use `deploy` with a full `ghcr.io/<owner>/<approved-package>@sha256:<digest>` reference to select an existing release. Choose `rollback` to restore that location's previous healthy digest. A first deployment has no rollback target.

Keep dispatch credentials in a main-only environment in the trusted publishing repository. Grant Actions write access only to Chronos. Dispatch `dagster.yaml` with ref `main`, operation `deploy`, the registered location and its full immutable image. Never pass host or Terraform credentials to application repositories. Register each new service and workspace entry, repository allowlist and dispatch choice by reviewed change before enabling its publisher. Only the two smoke locations are registered initially.

All host changes pass the Terraform gate and share the production queue and host lock. The host records the configuration commit in `/opt/chronos/current/revision` and image references in `images.env`. A location update pulls the image, recreates just that service and checks its advertised digest before promoting the candidate. A failed check attempts to restore the recorded image.

## Database backup and restore

Before a Dagster schema upgrade, run `sudo systemctl start chronos-backup.service` on the host and verify the new private object. The daily timer runs at 03:00 UTC. Inspect failures privately with `sudo journalctl -u chronos-backup.service`. The backup streams a custom PostgreSQL dump through age and uploads ciphertext to `chronos/backups/dagster/` in an existing private, unversioned Spaces bucket. Apply the 30-day expiration rule only to this unused prefix. Preserve unrelated rules and stop if any rule overlaps. Never use the Terraform state bucket. Keep the recovery identity off the host. The root-only `/etc/chronos/backup.env` contains only `SPACES_REGION`, `BACKUP_BUCKET`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and the public `AGE_RECIPIENT`. Use a separate [limited Spaces key](https://docs.digitalocean.com/products/spaces/how-to/manage-access/) for this bucket. Its read, write and delete permissions cover every object in the bucket. Choose a bucket whose entire contents the host is authorized to access.

Restore the downloaded archive on a trusted workstation into an empty, isolated database using the pinned PostgreSQL image. Start only PostgreSQL in a separate Compose project. Leave the daemon and code locations stopped. With the local project name and identity file set, run the following in Bash from the repository root with disposable Compose credentials.

```bash
set -o pipefail
age -d -i "$IDENTITY_FILE" "$ARCHIVE" |
  docker compose -p "$RESTORE_PROJECT" -f dagster/compose.yaml exec -T postgres \
    pg_restore --exit-on-error --single-transaction --no-owner --no-privileges -U dagster -d dagster
```

Verify a known run and its events before cutover. Keep schedules disabled until outstanding writes have been reconciled with Spaces. An incompatible schema requires a matching pre-upgrade database and runtime. Image rollback alone leaves the migrated database intact. Compute logs live outside PostgreSQL and require a separate volume recovery from a host backup.
