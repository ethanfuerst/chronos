#!/usr/bin/env bash
set -euo pipefail
umask 077

revision=$1
runtime=$2
sample=$3
[[ $revision =~ ^[0-9a-f]{64}$ ]]
[[ $runtime =~ ^ghcr\.io/[a-z0-9_-]+/chronos@sha256:[a-f0-9]{64}$ ]]
if [[ -n $sample ]]; then
  [[ $sample =~ ^ghcr\.io/[a-z0-9_-]+/chronos-smoke-private@sha256:[a-f0-9]{64}$ ]]
fi

exec 9>/run/chronos.lock
flock -w 600 9
test -s /etc/chronos/backup.env
if ! command -v age >/dev/null || ! python3 -c 'import boto3'; then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends age python3-boto3
fi
printf 'DAGSTER_IMAGE=%s\n' "$runtime" > images.env
previous=/opt/chronos/current/images.env
if [[ -n $sample ]]; then
  for key in SAMPLE_IMAGE CONTROL_IMAGE; do
    old=
    if [[ -f $previous ]]; then
      old=$(sed -n "s/^${key}=//p" "$previous")
    fi
    printf '%s=%s\n' "$key" "$sample" >> images.env
    if [[ $old == "$sample" ]]; then
      sed -n "/^PREVIOUS_${key}=/p" "$previous" >> images.env
    elif [[ -n $old ]]; then
      printf 'PREVIOUS_%s=%s\n' "$key" "$old" >> images.env
    fi
  done
fi
if [[ -f $previous ]]; then
  sed -n '/^FISCAL_PIPELINE_IMAGE=/p; /^PREVIOUS_FISCAL_PIPELINE_IMAGE=/p' "$previous" >> images.env
fi
# shellcheck source=deploy/compose.sh
source deploy/compose.sh
compose_for_images images.env
write_workspace images.env > dagster/workspace.active.yaml
printf '%s\n' "$revision" > revision

"${compose[@]}" config -q
"${compose[@]}" pull
"${compose[@]}" stop daemon webserver
"${compose[@]}" up -d --wait postgres
"${compose[@]}" run --rm --no-deps webserver dagster instance migrate
"${compose[@]}" up -d --remove-orphans --wait --wait-timeout 240
ln -s "$PWD" current
mv -Tf current /opt/chronos/current
install -m 0644 deploy/chronos-{cleanup,backup}.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now chronos-{cleanup,backup}.timer
