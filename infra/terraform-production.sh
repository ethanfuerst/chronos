#!/usr/bin/env bash
set -euo pipefail
umask 077

fail() {
  printf '::error::%s\n' "$1" >&2
  exit 1
}

case "$GITHUB_EVENT_NAME:$TF_MODE" in
  push:apply|workflow_dispatch:apply|workflow_dispatch:plan-only) ;;
  workflow_dispatch:destructive-apply)
    [[ "$TF_EXPECTED_COMMIT" == "$GITHUB_SHA" && "$TF_EXPECTED_ACTIONS_SHA256" =~ ^[0-9a-f]{64}$ ]] ||
      fail 'Destructive approval must specify the triggering main commit and a SHA-256 action digest.'
    ;;
  *) fail 'Invalid Terraform operation.' ;;
esac

[[ "$GITHUB_REF" == refs/heads/main && "$(git rev-parse HEAD)" == "$GITHUB_SHA" ]] ||
  fail 'Terraform requires the triggering main revision.'

[[ "$SPACES_REGION" =~ ^[a-z0-9]+$ && "$TF_STATE_BUCKET" =~ ^[a-z0-9][a-z0-9.-]+$ &&
   "$TF_STATE_KEY" =~ ^[a-zA-Z0-9_./-]+$ && -n "$AWS_ACCESS_KEY_ID" && -n "$AWS_SECRET_ACCESS_KEY" &&
   -n "$DIGITALOCEAN_TOKEN" && -n "$TF_VAR_region" && -n "$TF_VAR_ssh_key_fingerprint" ]] ||
  fail 'Required Terraform environment settings are missing or invalid.'

if [[ -z "${TF_VAR_bootstrap_ssh_cidr:-}" ]]; then
  unset TF_VAR_bootstrap_ssh_cidr
fi
unset TF_LOG TF_LOG_CORE TF_LOG_PROVIDER TF_LOG_PATH

private_dir=$(mktemp -d)
trap 'rm -rf -- "$private_dir"' EXIT
trap 'exit 1' HUP INT TERM
export TF_DATA_DIR="$private_dir/data"
export TF_WORKSPACE=default

check_main() {
  git fetch --no-tags origin refs/heads/main >"$private_dir/git.log" 2>&1 ||
    fail 'Could not fetch main to verify the triggering revision.'
  git merge-base --is-ancestor "$GITHUB_SHA" FETCH_HEAD >>"$private_dir/git.log" 2>&1 ||
    fail 'Could not confirm the triggering revision on main.'

  local newer
  newer=$(git log --full-history --first-parent -1 --format=%H "$GITHUB_SHA..FETCH_HEAD" -- \
    ':(top)infra' ':(top).github/workflows/terraform.yaml' 2>>"$private_dir/git.log") ||
    fail 'Could not check main for newer Terraform changes.'
  [[ -z "$newer" ]] || fail 'Newer Terraform changes on main superseded this run.'
}

check_main
cat >"$private_dir/state.tfbackend" <<EOF
bucket = "$TF_STATE_BUCKET"
key    = "$TF_STATE_KEY"
endpoints = {
  s3 = "https://$SPACES_REGION.digitaloceanspaces.com"
}
EOF

terraform init -input=false -lockfile=readonly -backend-config="$private_dir/state.tfbackend" \
  >"$private_dir/init.log" 2>&1 || fail 'Terraform backend initialization failed.'

saved_plan="$private_dir/production.tfplan"
plan_status=0
terraform plan -input=false -lock-timeout=2m -out="$saved_plan" -detailed-exitcode \
  >"$private_dir/plan.log" 2>&1 || plan_status=$?
case "$plan_status" in
  0|2) ;;
  *) fail 'Terraform planning failed. Check state and locking before retrying.' ;;
esac

terraform show -json "$saved_plan" >"$private_dir/plan.json" 2>"$private_dir/show.log" ||
  fail 'Could not read the saved Terraform plan.'
python3 terraform-plan-gate.py "$TF_MODE" "$private_dir/plan.json" --plan-exit "$plan_status"
check_main

if [[ "$plan_status" == 2 && "$TF_MODE" != plan-only ]]; then
  terraform apply -input=false -lock-timeout=2m "$saved_plan" >"$private_dir/apply.log" 2>&1 ||
    fail 'Terraform apply failed. Reconcile state and run a fresh plan before deploying.'
fi
