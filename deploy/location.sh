#!/usr/bin/env bash
set -euo pipefail
umask 077

location=$1
image=$2
case "$location" in
  sample|control) ;;
  *) exit 1 ;;
esac

exec 9>/run/chronos.lock
flock -w 120 9
cd /opt/chronos/current
key=${location^^}_IMAGE
current=$(sed -n "s/^${key}=//p" images.env)
repository=${current%@*}
[[ $repository =~ ^ghcr\.io/[a-z0-9_-]+/chronos-smoke-private$ ]]
if [[ $image == rollback ]]; then
  image=$(sed -n "s/^PREVIOUS_${key}=//p" images.env)
fi
for ref in "$current" "$image"; do
  [[ ${ref%@*} == "$repository" && ${ref#*@} =~ ^sha256:[a-f0-9]{64}$ ]]
done

compose=(docker compose --env-file /etc/chronos/runtime.env -f dagster/compose.yaml -f dagster/compose.sample.yaml)
start() {
  "${compose[@]}" --env-file "$1" up -d --no-deps --wait --wait-timeout 180 "$location"
}
candidate=$(mktemp .images.XXXXXXXX)
trap 'rm -- "$candidate"' EXIT
sed "/^${key}=/d; /^PREVIOUS_${key}=/d" images.env > "$candidate"
printf '%s=%s\nPREVIOUS_%s=%s\n' "$key" "$image" "$key" "$current" >> "$candidate"
docker pull "$image"
if ! start "$candidate" || ! "${compose[@]}" --env-file "$candidate" exec -T daemon python - "$location" "$image" <<'PY'
import json
import sys
from dagster._grpc.client import DagsterGrpcClient

client = DagsterGrpcClient(host=sys.argv[1], port=4000)
if json.loads(client.get_current_image())['current_image'] != sys.argv[2]:
    sys.exit('Unexpected code location image')
PY
then
  start images.env
  exit 1
fi
if [[ $image != "$current" ]]; then
  mv "$candidate" images.env
  trap - EXIT
fi
