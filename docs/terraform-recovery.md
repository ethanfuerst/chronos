# Terraform review and recovery

The production workflow uses the `chronos-production` concurrency group and the Spaces state lock. Configure both `terraform-production` and `terraform-destructive` for deployments from `main` only. Require the operator's review in `terraform-destructive`, allow self-review for a sole operator, and disable admin bypass where supported. Store the scoped credentials in environment secrets and keep their originals in 1Password. Store the state bucket and key, SSH key fingerprint, and optional bootstrap CIDR as environment secrets so GitHub masks them in job logs. Set `DO_REGION` and `SPACES_REGION` as environment variables. Keep the private, versioned state bucket outside this Terraform configuration. Grant the scoped Spaces key bucket listing and object read, write, and delete so Terraform can manage state and its `.tflock` object.

## Review a destructive plan privately

Use an operator-coordinated window with no production Terraform or container deployment running or queued. Use the approved `main` revision, Terraform 1.14.9, the production input variables, and the same private backend settings and credentials as CI. Set `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and `DIGITALOCEAN_TOKEN` through 1Password. Supply the bucket, key, and HTTPS Spaces endpoint in a private backend config file. Run from `infra/` in a private terminal with tracing disabled.

```bash
umask 077
private_dir=$(mktemp -d)
trap 'rm -rf -- "$private_dir"' EXIT
export TF_DATA_DIR="$private_dir/terraform-data"
terraform init -input=false -lockfile=readonly -backend-config=/private/path/spaces.tfbackend
terraform plan -input=false -lock-timeout=2m -out="$private_dir/review.tfplan"
terraform show "$private_dir/review.tfplan"
terraform show -json "$private_dir/review.tfplan" > "$private_dir/review.json"
python3 terraform-plan-gate.py digest "$private_dir/review.json"
git rev-parse HEAD
```

Dispatch **Terraform** on `main` with `destructive-apply`, the reviewed commit, and the action digest. Approve the job in the `terraform-destructive` environment after confirming its dispatch inputs. If the job rejects the revision or actions, review a fresh plan and approve a new dispatch. The workflow regenerates the plan and applies the saved file from that job.

## Recover from a failed or canceled apply

1. Hold container deployments until the latest infrastructure revision has a successful `apply` or `destructive-apply` run, including a verified no-change result. A `plan-only` result leaves this recovery requirement open.
2. Confirm no producer is using the backend. Inspect Spaces object versions and the state lock privately. If a lock is active, let its owner finish. If the lock persists or state is missing, pause deployments and resolve the lock or recover a known-good version during the coordinated recovery window. Preserve the current object and version history before any recovery. Keep locking enabled and verify the state key, lineage, and serial before retrying.
3. With the same approved backend and inputs, inspect the current state privately with `terraform state pull > "$private_dir/current.tfstate"` and `terraform state list`. Compare tracked resources to DigitalOcean before making changes. Reconcile any resources left outside state and preserve the existing state. Keep state and command output in the private workspace.
4. Dispatch `apply` on current `main`. It acquires the normal lock and creates a fresh inspected plan. If the resulting plan is destructive, use the review procedure above. Resume deployments after the apply workflow succeeds.
