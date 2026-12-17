#!/usr/bin/env bash
set -euo pipefail
umask 077

location=$1
image=$2
rollback=false
[[ $image != rollback ]] || rollback=true
case "$location" in
  fiscal-pipeline) key=FISCAL_PIPELINE_IMAGE; package='ethanfuerst/fiscal-pipeline-dagster-private' ;;
  e4nf6) key=E4NF6_IMAGE; package='ethanfuerst/e4nf6-dagster' ;;
  box-office-tracking)
    key=BOX_OFFICE_TRACKING_IMAGE
    package='ethanfuerst/box-office-tracking-dagster'
    test -s "${CHRONOS_MODAL_CONFIG_DIR:-/etc/chronos}/box-office-tracking-modal.toml"
    ;;
  *) exit 1 ;;
esac

exec 9>/run/chronos.lock
flock -w 600 9
cd /opt/chronos/current
# shellcheck source=deploy/compose.sh
source deploy/compose.sh
current=$(sed -n "s/^${key}=//p" images.env)
pattern="^ghcr\.io/$package@sha256:[a-f0-9]{64}$"
if $rollback; then
  [[ $current =~ $pattern ]] || exit 1
  image=$(sed -n "s/^PREVIOUS_${key}=//p" images.env)
fi
[[ $image =~ $pattern ]] || exit 1
if [[ -n $current ]]; then
  [[ $current =~ $pattern && ${image%@*} == "${current%@*}" ]] || exit 1
fi

candidate=$(mktemp .images.XXXXXXXX)
trap 'rm -f -- "$candidate" dagster/.workspace.next' EXIT
if $rollback || [[ $image != "$current" ]]; then
  sed "/^${key}=/d; /^PREVIOUS_${key}=/d" images.env > "$candidate"
  printf '%s=%s\n' "$key" "$image" >> "$candidate"
  if ! $rollback && [[ -n $current ]]; then
    printf 'PREVIOUS_%s=%s\n' "$key" "$current" >> "$candidate"
  fi
else
  cp images.env "$candidate"
fi

docker pull "$image"
compose_for_images "$candidate"
if "${compose[@]}" up -d --no-deps --wait --wait-timeout 180 "$location" &&
  "${compose[@]}" exec -T daemon python - "$location" "$image" <<'PY'
import json
import sys
from dagster._grpc.client import DagsterGrpcClient
from dagster._serdes import deserialize_value
from dagster._grpc.types import ListRepositoriesResponse

client = DagsterGrpcClient(host=sys.argv[1], port=4000)
deserialize_value(client.list_repositories(), ListRepositoriesResponse)
if json.loads(client.get_current_image())['current_image'] != sys.argv[2]:
    sys.exit('Unexpected code location image')
PY
then
  if [[ -n $current ]]; then
    mv "$candidate" images.env
    exit 0
  fi
  write_workspace "$candidate" > dagster/.workspace.next
  mv dagster/.workspace.next dagster/workspace.active.yaml
  if "${compose[@]}" up -d --no-deps --force-recreate --wait --wait-timeout 180 webserver daemon; then
    mv "$candidate" images.env
    exit 0
  fi
fi

if [[ -z $current ]]; then
  "${compose[@]}" rm -sf "$location"
  write_workspace images.env > dagster/.workspace.next
  mv dagster/.workspace.next dagster/workspace.active.yaml
  compose_for_images images.env
  "${compose[@]}" up -d --no-deps --force-recreate --wait --wait-timeout 180 webserver daemon
else
  compose_for_images images.env
  "${compose[@]}" up -d --no-deps --wait --wait-timeout 180 "$location"
fi
exit 1
