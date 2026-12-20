#!/usr/bin/env bash
locations=(fiscal-pipeline e4nf6 box-office-tracking)

location_image_key() {
  printf '%s_IMAGE' "$(printf '%s' "$1" | tr 'a-z-' 'A-Z_')"
}

select_locations() {
  local images=$1 location key status
  enabled_locations=()
  for location in "${locations[@]}"; do
    key=$(location_image_key "$location")
    if grep -q "^$key=" "$images"; then
      enabled_locations+=("$location")
    else
      status=$?
      [[ $status == 1 ]] || return "$status"
    fi
  done
}

check_modal_config() {
  local config="/etc/chronos/$1-modal.toml"
  [[ -f $config && -s $config ]]
}

compose_for_images() {
  local images=$1 location
  select_locations "$images" || return
  compose=(docker compose --env-file /etc/chronos/runtime.env
    --env-file "$images" -f dagster/compose.yaml -f dagster/compose.workspace.yaml)
  for location in "${enabled_locations[@]+"${enabled_locations[@]}"}"; do
    compose+=(-f "dagster/compose.$location.yaml")
  done
  if [[ -s /etc/chronos/tunnel.env ]]; then
    compose+=(--env-file /etc/chronos/tunnel.env -f dagster/compose.tunnel.yaml)
  fi
}

write_workspace() {
  local images=$1 location
  select_locations "$images" || return
  if [[ -n ${enabled_locations[0]-} ]]; then
    echo 'load_from:' || return 1
    for location in "${enabled_locations[@]}"; do
      cat "dagster/workspace.$location.yaml" || return 1
    done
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
