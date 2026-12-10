# Provision Chronos

Run the Bash examples from the repository root unless specified. Replace angle-bracket placeholders privately. Use AWS CLI v2, GitHub CLI (`gh`), 1Password CLI (`op`), OpenSSH, and Terraform 1.14.9. Use `gh auth login` with a repository admin account for environment setup and enable 1Password CLI integration or sign in with `op signin`. Keep shell tracing off and use 1Password as the source of truth for credentials and recovery keys.

In 1Password, select the restricted vault → **New Item → Secure Note**. Create an item for each token, a separate item for the Spaces state key, and a shared settings item. Add fields with the names shown in the `op read` commands below. Use the field menu's **Copy Secret Reference** if the vault or item name differs.

## DigitalOcean API and SSH

1. In the intended DigitalOcean team, open **Account → API → Tokens → Generate New Token**. Select **Custom Scopes** and an expiration. For production, select `droplet:create`, `droplet:update`, `firewall:create`, `firewall:update`, `tag:create`, `ssh_key:read`, and the associated read dependencies offered by the picker (`droplet:read`, `regions:read`, `sizes:read`, `actions:read`, `image:read`, `snapshot:read`, `vpc:read`, `firewall:read`, `tag:read`). Use a separate token for the destructive environment with the same scopes plus `droplet:delete`, `firewall:delete`, and `tag:delete`. Save each token immediately in its own 1Password item. [DigitalOcean token setup](https://docs.digitalocean.com/reference/api/create-personal-access-token/) · [Scope reference](https://docs.digitalocean.com/reference/api/scopes/)
2. Reuse a dedicated SSH key you control, or generate one with a passphrase. Open the team's **Settings → Security → SSH Keys → Add SSH Key**, paste the `.pub` contents, name the key, and submit. Copy the registered fingerprint into 1Password. The command below prints the equivalent colon-delimited fingerprint after the `MD5:` prefix. Keep the private key in 1Password or on the authorized workstation with an encrypted backup. [DigitalOcean SSH key setup](https://docs.digitalocean.com/platform/teams/how-to/upload-ssh-keys/)

```bash
ssh-keygen -t ed25519 -f "$HOME/.ssh/chronos-bootstrap"
ssh-keygen -l -E md5 -f "$HOME/.ssh/chronos-bootstrap.pub" | awk '{sub(/^MD5:/, "", $2); print $2}'
```

3. Open **Create → Droplets** to confirm that the chosen region offers Ubuntu 24.04 and the Basic `s-1vcpu-2gb` plan. Review the price without submitting the form. Budget about $14.40/month if the plan is $12/month and weekly backups add 20%, plus any Spaces or transfer overages. [Droplet availability](https://docs.digitalocean.com/products/droplets/details/availability/) · [Weekly backup pricing](https://docs.digitalocean.com/products/backups/details/pricing/)
4. On the workstation that will make the initial SSH connection, run the following privately and store its public IPv4 with `/32` appended as the bootstrap CIDR. Recheck it if the workstation changes networks or VPNs. Leave the optional setting absent when bootstrap SSH is unnecessary. [IPify IPv4 endpoint](https://www.ipify.org/)

```bash
curl -4fsS https://api.ipify.org && printf '/32\n'
```

## Private Spaces state bucket

1. In DigitalOcean, open **Spaces Object Storage → Buckets → Create a Spaces Bucket**. Choose a region, **Standard Storage**, a dedicated bucket name, and the project. Leave CDN off and create the bucket. Open **Settings → File Listing → Edit → Restrict File Listing**. Keep object ACLs private. Save the bucket name, region slug and a dedicated state key such as `terraform.tfstate` in 1Password. Keep this bucket outside Terraform and separate from application data and database backups. Preserve state versions and delete markers. Keep the database backup expiration policy off this bucket. [Create a Spaces bucket](https://docs.digitalocean.com/products/spaces/how-to/create/) · [Restrict file listing](https://docs.digitalocean.com/products/spaces/how-to/set-file-listing-permissions/) · [Object privacy](https://docs.digitalocean.com/products/spaces/how-to/set-file-permissions/)
2. In **Spaces Object Storage → Access Keys → Create Access Key**, use an existing authorized **Full access** key for versioning if available. Otherwise create a temporary **Full access** key, store its ID and secret in a temporary 1Password item, and use it in the following subshell. The versioning check must return `Enabled`. Revoke any temporary key via its **… → Delete** menu after verification and remove its temporary 1Password item. [Spaces access keys](https://docs.digitalocean.com/products/spaces/how-to/manage-access/) · [Spaces versioning](https://docs.digitalocean.com/products/spaces/how-to/enable-versioning/)

```bash
(
  set -e
  unset AWS_PROFILE AWS_DEFAULT_PROFILE AWS_SESSION_TOKEN
  AWS_ACCESS_KEY_ID=$(op read 'op://<vault>/<setup-key-item>/access-key-id')
  AWS_SECRET_ACCESS_KEY=$(op read 'op://<vault>/<setup-key-item>/secret-access-key')
  export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
  bucket='<state-bucket>'
  endpoint='https://<spaces-region>.digitaloceanspaces.com'
  aws s3api put-bucket-versioning --region us-east-1 --endpoint-url "$endpoint" --bucket "$bucket" --versioning-configuration Status=Enabled
  test "$(aws s3api get-bucket-versioning --region us-east-1 --endpoint-url "$endpoint" --bucket "$bucket" --query Status --output text)" = Enabled
)
```

3. Create a separate key in **Access Keys → Create Access Key → Limited access**. Select only the state bucket and choose **Read/Write/Delete**. Save the ID and secret in 1Password. Terraform uses bucket listing, read/write on the state object, and read/write/delete on the `${TF_STATE_KEY}.tflock` object. Leave bucket policies unset because they conflict with limited keys. Use the regional HTTPS endpoint and `us-east-1` for AWS signing, as in the workflow. [Spaces key permissions](https://docs.digitalocean.com/products/spaces/how-to/manage-access/) · [Terraform S3 permissions](https://developer.hashicorp.com/terraform/language/backend/s3)
4. Verify restricted listing and private objects from the workstation. For the object check, use an existing private state object after the first apply or upload a harmless test file via **Files → Upload Files**, keep it **Private**, and substitute its key. Confirm the object exists while signed in before testing it anonymously. Both unsigned commands should return `AccessDenied` or HTTP 403. A missing object or endpoint error does not verify privacy. Delete any test file via **Files** after the check.

```bash
endpoint='https://<spaces-region>.digitaloceanspaces.com'
bucket='<state-bucket>'
aws s3api list-objects-v2 --region us-east-1 --endpoint-url "$endpoint" --bucket "$bucket" --max-keys 1 --no-sign-request
aws s3api head-object --region us-east-1 --endpoint-url "$endpoint" --bucket "$bucket" --key '<existing-private-object-key>' --no-sign-request
```

## GitHub environments

1. Open the Chronos repository's **Settings → Environments → New environment** and create `terraform-production` and `terraform-destructive`. For each, under **Deployment branches and tags**, choose **Selected branches and tags → Add deployment branch or tag rule → Branch**, enter `main`, and add the rule. Allow only this branch. [GitHub environment settings](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)
2. Leave `terraform-production` without required reviewers. In `terraform-destructive`, select **Required reviewers**, add the operator, leave **Prevent self-review** unchecked for a sole operator, and save. Clear **Allow administrators to bypass configured protection rules** where available. [GitHub protection rules](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)
3. In each environment use **Add secret** or **Add variable**, or run the commands below. Create the same names in both environments and use the same backend, region, and SSH settings. Store each DigitalOcean token in its matching environment. The [Terraform workflow](../.github/workflows/terraform.yaml) consumes these exact names. Keep production credentials in the protected environments and run PR validation without them.

| Name | Destination | Source and permission |
| --- | --- | --- |
| `DIGITALOCEAN_TOKEN` | Environment secret | 1Password token for that environment, with the DigitalOcean scopes above |
| `SPACES_ACCESS_KEY_ID`, `SPACES_SECRET_ACCESS_KEY` | Environment secrets | 1Password state key pair, limited to Read/Write/Delete on the state bucket |
| `TF_STATE_BUCKET`, `TF_STATE_KEY` | Environment secrets | Bucket name and exact state object key from 1Password |
| `SSH_KEY_FINGERPRINT` | Environment secret | Registered DigitalOcean public-key fingerprint from 1Password |
| `BOOTSTRAP_SSH_CIDR` | Optional environment secret | Current operator public IPv4 `/32`, temporary inbound TCP 22 only |
| `SPACES_REGION`, `DO_REGION` | Environment variables | Spaces region from the bucket endpoint, Droplet region from the DigitalOcean Create Droplet page |

Use a shared 1Password settings item with the field names shown here. Run the optional bootstrap line only when the temporary rule is authorized. During the reviewed public SSH closure, remove the secret from both environments after verifying tailnet SSH. If the reviewed change does not trigger Terraform, dispatch `apply` on `main` to reconcile the firewall. Changing an environment secret does not trigger an apply by itself.

```bash
(
  set -euo pipefail
  op read --no-newline 'op://<vault>/<production-token-item>/token' | gh secret set DIGITALOCEAN_TOKEN --env terraform-production
  op read --no-newline 'op://<vault>/<destructive-token-item>/token' | gh secret set DIGITALOCEAN_TOKEN --env terraform-destructive
  for env_name in terraform-production terraform-destructive; do
    op read --no-newline 'op://<vault>/<state-key-item>/access-key-id' | gh secret set SPACES_ACCESS_KEY_ID --env "$env_name"
    op read --no-newline 'op://<vault>/<state-key-item>/secret-access-key' | gh secret set SPACES_SECRET_ACCESS_KEY --env "$env_name"
    op read --no-newline 'op://<vault>/<settings-item>/bucket' | gh secret set TF_STATE_BUCKET --env "$env_name"
    op read --no-newline 'op://<vault>/<settings-item>/state-key' | gh secret set TF_STATE_KEY --env "$env_name"
    op read --no-newline 'op://<vault>/<settings-item>/ssh-key-fingerprint' | gh secret set SSH_KEY_FINGERPRINT --env "$env_name"
    # op read --no-newline 'op://<vault>/<settings-item>/bootstrap-ssh-cidr' | gh secret set BOOTSTRAP_SSH_CIDR --env "$env_name"
    gh variable set SPACES_REGION --env "$env_name" --body '<spaces-region>'
    gh variable set DO_REGION --env "$env_name" --body '<droplet-region>'
  done
)
```

4. In **Settings → Rules → Rulesets**, create or update an active branch ruleset for `main`. Require a pull request and status checks **Validate PR title and commits** and **Validate Terraform** from the PR run. Block force pushes and keep the bypass list empty. Review the checks before merging. [GitHub rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository)

## Tailscale and private agent access

1. At Tailscale select **Get Started**, sign in through your identity provider, and enroll the operator workstation in the intended tailnet. In the admin console open **DNS → Enable MagicDNS** if needed, then **HTTPS Certificates → Enable HTTPS**. Acknowledge that issuing a certificate can publish its machine name and tailnet DNS name in public certificate transparency logs. Use a hostname suitable for disclosure. [Tailscale quickstart](https://tailscale.com/docs/how-to/quickstart) · [HTTPS setup](https://tailscale.com/docs/how-to/set-up-https-certificates)
2. During host bootstrap, connect from the allowlisted workstation with `ssh -i "$HOME/.ssh/chronos-bootstrap" 'root@<droplet-public-ip>'`. On the Droplet run `sudo tailscale up --hostname='<tailnet-device-name>'` and open its login URL privately. Sign in to the intended tailnet. If device approval is enabled, open **Machines**, find the matching machine with **Needs approval**, and select **… → Approve**. Use the machine's full name from **Machines** to verify OpenSSH over the tailnet before closing public SSH. [Tailscale enrollment](https://tailscale.com/docs/install/linux) · [Device approval](https://tailscale.com/docs/features/access-control/device-management/device-approval)
3. If the agent has a separate identity, use **Users → Invite users** and enroll its authorized device. In **Access controls**, limit that identity to TCP 22 on the Chronos device and check that no broader grant also applies. Authorize the agent's own SSH public key on the host for the intended account. Use the authorized workstation for the initial connection and keep the operator's private key private. [Invite a user](https://tailscale.com/docs/features/sharing/how-to/invite-any-user) · [Tailscale grants](https://tailscale.com/docs/features/access-control/grants/grants-explained)

```bash
ssh -i "$HOME/.ssh/chronos-bootstrap" 'root@<tailnet-device-fqdn>'
```

## Apply, review, and roll back

A reviewed merge that changes `infra/**` or `.github/workflows/terraform.yaml` triggers **Terraform** on `main`. The workflow validates the revision, inspects the saved plan, and applies that same plan only when the gate permits its actions. Check **Actions → Terraform** for the run result and sanitized action counts. A no-change apply run also succeeds. A deletion or replacement stops the routine run.

Use **Actions → Terraform → Run workflow → main → plan-only** for a fresh check without applying. Use `apply` to retry after reconciliation or to apply a reviewed configuration revert merged through the normal PR process. Review a revert's plan because reversing a creation can require deletion. Hold container deployments following a failed or canceled apply until a successful `apply` or approved `destructive-apply` run reconciles the current infrastructure revision.

```bash
gh workflow run terraform.yaml --ref main -f mode=plan-only
```

For destructive changes, privately review a fresh plan on current `main` and compute its resource-action digest using the [review procedure](terraform-recovery.md#review-a-destructive-plan-privately) and the backend setup below. Dispatch **Terraform → Run workflow → main → destructive-apply** with `expected_commit` and `expected_actions_sha256`. Open the run, select **Review deployments**, select `terraform-destructive`, and approve after verifying the inputs. The workflow regenerates the plan and compares both values before applying. If either differs, review a fresh plan and request a new approval. [GitHub deployment reviews](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/review-deployments)

```bash
gh workflow run terraform.yaml --ref main -f mode=destructive-apply -f expected_commit='<reviewed-main-sha>' -f expected_actions_sha256='<reviewed-action-digest>'
```

## Recover state or a stale lock

GitHub's `chronos-production` concurrency group serializes production workflows in this repository. The Spaces lockfile protects Terraform state across clients. Coordinate a recovery window with the operator before running local state-changing commands. Hold new merges and dispatches and confirm all queued and active Terraform runs, container deployments, and local clients have stopped. Keep locking enabled. Use the approved `main` checkout and match the workflow's backend and variable settings in a private Bash session. Keep the state, plans and command output private. [Terraform state locking](https://developer.hashicorp.com/terraform/language/state/locking)

```bash
set -eo pipefail
umask 077
unset AWS_PROFILE AWS_DEFAULT_PROFILE AWS_SESSION_TOKEN TF_LOG TF_LOG_CORE TF_LOG_PROVIDER TF_LOG_PATH
private_dir=$(mktemp -d)
trap 'rm -rf -- "$private_dir"' EXIT
export TF_DATA_DIR="$private_dir/terraform-data" TF_WORKSPACE=default
AWS_ACCESS_KEY_ID=$(op read 'op://<vault>/<state-key-item>/access-key-id')
AWS_SECRET_ACCESS_KEY=$(op read 'op://<vault>/<state-key-item>/secret-access-key')
DIGITALOCEAN_TOKEN=$(op read 'op://<vault>/<production-token-item>/token')
TF_VAR_ssh_key_fingerprint=$(op read 'op://<vault>/<settings-item>/ssh-key-fingerprint')
export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY DIGITALOCEAN_TOKEN TF_VAR_ssh_key_fingerprint
export TF_VAR_region='<droplet-region>'
unset TF_VAR_bootstrap_ssh_cidr
# Export TF_VAR_bootstrap_ssh_cidr from the settings item if the environment still sets it.
bucket=$(op read 'op://<vault>/<settings-item>/bucket')
state_key=$(op read 'op://<vault>/<settings-item>/state-key')
endpoint='https://<spaces-region>.digitaloceanspaces.com'
cat > "$private_dir/spaces.tfbackend" <<BACKEND
bucket = "$bucket"
key    = "$state_key"
endpoints = { s3 = "$endpoint" }
BACKEND
cd infra
terraform init -input=false -lockfile=readonly -backend-config="$private_dir/spaces.tfbackend"
```

### Stale lock

Download the current lock and inspect its ID, owner and creation time privately. Correlate it with the failed run and confirm that the owner has stopped and automatic unlock failed. Leave an active or uncertain lock in place. For a confirmed orphan, run `terraform force-unlock '<confirmed-stale-lock-id>'` against the initialized backend. Repeat the lookup to verify that it returns `NoSuchKey`. Preserve the lock's version history. [DigitalOcean Terraform backend](https://docs.digitalocean.com/products/spaces/reference/terraform-backend/)

```bash
aws s3api get-object --region us-east-1 --endpoint-url "$endpoint" --bucket "$bucket" --key "${state_key}.tflock" "$private_dir/state-lock.json"
```

### State version recovery

List versions and delete markers and select the exact state key. Save the current version separately if it exists, then download a known-good version. Compare lineage, serial and tracked resources with the current snapshot and actual DigitalOcean resources. Only after operator review in the recovery window, upload the verified snapshot as a new private version of the same key. This S3 write depends on exclusive access during the window. Preserve all previous versions. For an off-host backup, keep a copy of the verified snapshot encrypted in restricted storage outside the Droplet and state bucket, and keep its recovery key in 1Password. [Spaces version recovery](https://docs.digitalocean.com/products/spaces/how-to/enable-versioning/)

```bash
aws s3api list-object-versions --region us-east-1 --endpoint-url "$endpoint" --bucket "$bucket" --prefix "$state_key"
# If a current state object exists, save it before restoring an older version.
aws s3api get-object --region us-east-1 --endpoint-url "$endpoint" --bucket "$bucket" --key "$state_key" "$private_dir/current.tfstate"
aws s3api get-object --region us-east-1 --endpoint-url "$endpoint" --bucket "$bucket" --key "$state_key" --version-id '<known-good-version-id>' "$private_dir/recovered.tfstate"
# After reviewing the recovered contents and confirming exclusive access:
aws s3api put-object --region us-east-1 --endpoint-url "$endpoint" --bucket "$bucket" --key "$state_key" --body "$private_dir/recovered.tfstate" --acl private
terraform state list
```

Reconcile tracked resources against DigitalOcean and follow [failed-apply recovery](terraform-recovery.md#recover-from-a-failed-or-canceled-apply). Run a fresh plan and review any unexpected changes before dispatching an apply. Avoid empty replacement state, which would lose Terraform's mappings to existing resources.
