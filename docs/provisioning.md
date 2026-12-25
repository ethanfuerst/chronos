# Chronos infrastructure inventory

## Configured outside Terraform

| Service | Resources and purpose |
| --- | --- |
| DigitalOcean | A registered SSH public key for initial host access and separate API tokens for routine and destructive Terraform operations. |
| DigitalOcean Spaces | A private, versioned bucket for Terraform state and its lock file. A bucket-scoped key gives Terraform read, write and delete access. The bucket has an independent lifecycle from the host. |
| 1Password | Operator copies of credentials, SSH details and backend settings. |
| GitHub | A ruleset for `main` and two deployment environments, `terraform-production` and `terraform-destructive`. Each holds its own API token and uses the same state backend. |
| Tailscale | A private network for the operator workstation and the host. The host joins after its first boot. |
| Cloudflare | DNS zone, remotely managed Tunnel, and Zero Trust Access application with OAuth identity provider and single-user allowlist for authenticated browser access to Dagster. |

## Managed by Terraform

The [Terraform configuration](../infra/main.tf) defines three DigitalOcean resources. The first successful apply creates them.

| Resource | Configuration |
| --- | --- |
| Droplet | Ubuntu 24.04 LTS, Basic, 2 vCPUs, 4 GiB RAM, 80 GiB SSD, monitoring and weekly backups. |
| Firewall | Blocks all public inbound connections. Operators use OpenSSH over Tailscale. |
| Tag | Associates the Droplet with the firewall. |

[Cloud-init](../infra/cloud-init.yaml) installs Docker Engine, Docker Compose and Tailscale. Docker retains up to three 10 MB log files per container with the local logging driver.

## Deployment and recovery

[GitHub Actions](../.github/workflows/terraform.yaml) runs Terraform when infrastructure changes reach `main`. Routine runs apply the inspected plan automatically. Deletions and replacements require a separate manual run with a reviewed commit and action digest. [Terraform review and recovery](terraform-recovery.md) covers destructive changes and failed applies.

## Operating costs and capacity

Budget about $28.80/month for the Droplet and weekly host backups, excluding variable Spaces and Modal usage. Monitoring, alerts and gateway access used free tiers at rollout. Confirm actual charges against provider invoices.

The 2026-12-14 UTC production snapshot showed about 778 MiB available memory and 39 GiB free disk with six healthy containers. Check current utilization before changing capacity and use the [queue drill results](runbook.md#queue-verification) when reviewing worker concurrency. See [database backup and restore](operations.md#database-backup-and-restore) for backup cadence and retention.
