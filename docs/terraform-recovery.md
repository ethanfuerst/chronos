# Terraform review and recovery

See the [infrastructure inventory](provisioning.md) for the host, state backend and deployment environments.

## Recover host access

Use the private Tailscale connection for routine access. If a rebuild requires public SSH, restore a temporary firewall rule through a reviewed change limited to one authorized workstation’s current IPv4 `/32`. Keep the address in a protected environment secret. Verify a fresh private SSH connection before removing the secret and closing the rule through a second reviewed change.

## Review a destructive plan privately

Coordinate a recovery window with the operator and pause deployments. Use the private setup guide to initialize the production backend from the approved `main` revision. Continue in the same Bash session in `infra/` with `private_dir` set to the private temporary directory.

Treat GitHub workflow logs, artifacts, pull requests, and commit history as public. Share only sanitized action counts and run status in those places. Keep raw plans, state, and review output in the private workspace.

```bash
terraform plan -input=false -lock-timeout=2m -out="$private_dir/review.tfplan"
terraform show "$private_dir/review.tfplan"
terraform show -json "$private_dir/review.tfplan" > "$private_dir/review.json"
python3 terraform-plan-gate.py digest "$private_dir/review.json"
git rev-parse HEAD
```

**Destructive apply:** This can delete or replace infrastructure. Dispatch **Terraform** on `main` with `destructive-apply`, the reviewed commit, and the action digest. Approve the job in the `terraform-destructive` environment after confirming its dispatch inputs. If the job rejects the revision or actions, review a fresh plan and approve a new dispatch. The workflow regenerates the plan and applies the saved file from that job.

## Recover from a failed or canceled apply

1. Hold container deployments until the latest infrastructure revision has a successful `apply` or `destructive-apply` run, including a verified no-change result. A `plan-only` result leaves this recovery requirement open.
2. Confirm no producer is using the backend. Inspect Spaces object versions and the state lock privately. If a lock is active, let its owner finish. If the lock persists or state is missing, pause deployments and resolve the lock or recover a known-good version during the coordinated recovery window. Preserve the current object and version history before any recovery. Keep locking enabled and verify the state key, lineage, and serial before retrying.
3. With the same approved backend and inputs, inspect the current state privately with `terraform state pull > "$private_dir/current.tfstate"` and `terraform state list`. Compare tracked resources to DigitalOcean before making changes. Reconcile any resources left outside state and preserve the existing state. Keep state and command output in the private workspace.
4. Dispatch `apply` on current `main`. It acquires the normal lock and creates a fresh inspected plan. If the resulting plan is destructive, use the review procedure above. Resume deployments after the apply workflow succeeds.
