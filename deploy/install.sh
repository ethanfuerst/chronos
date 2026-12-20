#!/usr/bin/env bash
set -Eeuo pipefail
trap 'exit 1' ERR
umask 077

revision=${1-}
runtime=${2-}
[[ $revision =~ ^[0-9a-f]{64}$ ]]
[[ $runtime =~ ^ghcr\.io/[a-z0-9_-]+/chronos@sha256:[a-f0-9]{64}$ ]]

exec 9>/run/chronos.lock
flock -w 600 9
test -s /etc/chronos/backup.env
if ! command -v age >/dev/null || ! python3 -c 'import boto3'; then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends age python3-boto3
fi
printf 'DAGSTER_IMAGE=%s\n' "$runtime" > images.env
active=/opt/chronos/current
previous=$active/images.env
# shellcheck source=deploy/compose.sh
source deploy/compose.sh
if [[ -f $previous ]]; then
  keys=()
  for location in "${locations[@]}"; do
    keys+=("$(location_image_key "$location")")
  done
  pattern=$(IFS="|"; printf "%s" "${keys[*]}")
  sed -En "/^(PREVIOUS_)?($pattern)=/p" "$previous" >> images.env
fi
select_locations images.env
for location in "${enabled_locations[@]+"${enabled_locations[@]}"}"; do
  check_modal_config "$location" || exit 1
done

repair_timers() {
  install -m 0644 deploy/chronos-{cleanup,backup,probe}.{service,timer} /etc/systemd/system/ || return 89
  systemctl daemon-reload || return 89
  systemctl enable --now chronos-{cleanup,backup,probe}.timer || return 89
  local timer
  for timer in chronos-{cleanup,backup,probe}.timer; do
    systemctl is-enabled --quiet "$timer" || return 89
    systemctl is-active --quiet "$timer" || return 89
  done
}

retry=false
if [[ -f $previous ]]; then
  if (
    cd "$active" &&
      compose_for_images images.env &&
      check_release images.env
  ); then
    if [[ $(<"$active/revision") == "$revision" ]] && cmp -s images.env "$previous"; then
      cd "$active"
      python3 deploy/probe.py --deployment images.env || exit 85
      repair_timers || exit 89
      exit 0
    fi
  else
    retry=true
  fi
else
  containers=$(docker ps -aq --filter label=com.docker.compose.project=chronos)
  [[ -z $containers ]] || retry=true
fi
compose_for_images images.env
write_workspace images.env > dagster/workspace.active.yaml || exit 86
printf '%s\n' "$revision" > revision

for location in "${locations[@]}"; do
  install -d -m 0700 "/etc/chronos/monitoring/$location"
done
"${compose[@]}" config -q
"${compose[@]}" pull
if $retry; then
  check_release images.env --retry || exit 85
fi
"${compose[@]}" stop daemon webserver || exit 80
"${compose[@]}" up -d --wait postgres || exit 81
if $retry; then
  "${compose[@]}" run --rm --no-deps -T -e PGOPTIONS='-c default_transaction_read_only=on' webserver python - <<'PY' || exit 82
from dagster import DagsterInstance

with DagsterInstance.get() as instance:
    for storage in (instance.run_storage, instance.event_log_storage, instance.schedule_storage):
        current, head = storage.alembic_version()
        if not current or current != head:
            raise SystemExit(1)
PY
fi
"${compose[@]}" run --rm --no-deps webserver dagster instance migrate || exit 82
if ! "${compose[@]}" up -d --remove-orphans --wait --wait-timeout 240; then
  if ! check_release images.env || ! python3 deploy/probe.py --deployment images.env; then
    "${compose[@]}" stop daemon webserver || exit 90
  fi
  exit 83
fi
if ! check_release images.env || ! python3 deploy/probe.py --deployment images.env; then
  "${compose[@]}" stop daemon webserver || exit 90
  exit 85
fi
ln -s "$PWD" current || exit 88
mv -Tf current /opt/chronos/current || exit 88
repair_timers || exit 89
