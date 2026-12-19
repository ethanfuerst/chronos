#!/usr/bin/env bash
compose_for_images() {
  local images=$1
  compose=(docker compose --env-file /etc/chronos/runtime.env
    --env-file "$images" -f dagster/compose.yaml -f dagster/compose.workspace.yaml)
  if grep -q '^FISCAL_PIPELINE_IMAGE=' "$images"; then
    compose+=(-f dagster/compose.fiscal-pipeline.yaml)
  fi
  if grep -q '^E4NF6_IMAGE=' "$images"; then
    compose+=(-f dagster/compose.e4nf6.yaml)
  fi
  if grep -q '^BOX_OFFICE_TRACKING_IMAGE=' "$images"; then
    compose+=(-f dagster/compose.box-office-tracking.yaml)
  fi
  if [[ -s /etc/chronos/tunnel.env ]]; then
    compose+=(--env-file /etc/chronos/tunnel.env -f dagster/compose.tunnel.yaml)
  fi
}

write_workspace() {
  local images=$1
  if grep -Eq '^(FISCAL_PIPELINE|E4NF6|BOX_OFFICE_TRACKING)_IMAGE=' "$images"; then
    echo 'load_from:' || return 1
    if grep -q '^FISCAL_PIPELINE_IMAGE=' "$images"; then
      cat dagster/workspace.fiscal-pipeline.yaml || return 1
    fi
    if grep -q '^E4NF6_IMAGE=' "$images"; then
      cat dagster/workspace.e4nf6.yaml || return 1
    fi
    if grep -q '^BOX_OFFICE_TRACKING_IMAGE=' "$images"; then
      cat dagster/workspace.box-office-tracking.yaml || return 1
    fi
  else
    cat dagster/workspace.yaml
  fi
}

check_release() {
  local images=$1 workspace
  shift
  workspace=$(realpath dagster/workspace.active.yaml) || return 1
  write_workspace "$images" | cmp -s - "$workspace" || return 1
  "${compose[@]}" config --format json | python3 deploy/check_release.py "$workspace" "$@"
}
