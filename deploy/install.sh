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
previous=/opt/chronos/current/images.env
if [[ -f $previous ]]; then
  sed -En '/^(PREVIOUS_)?(FISCAL_PIPELINE|E4NF6|BOX_OFFICE_TRACKING)_IMAGE=/p' "$previous" >> images.env
fi
# shellcheck source=deploy/compose.sh
source deploy/compose.sh
compose_for_images images.env
write_workspace images.env > dagster/workspace.active.yaml || exit 86
printf '%s\n' "$revision" > revision

install -d -m 0700 /etc/chronos/monitoring/{fiscal-pipeline,e4nf6,box-office-tracking}
"${compose[@]}" config -q
"${compose[@]}" pull
"${compose[@]}" stop daemon webserver || exit 80
"${compose[@]}" up -d --wait postgres || exit 81
"${compose[@]}" run --rm --no-deps webserver dagster instance migrate || exit 82
"${compose[@]}" up -d --remove-orphans --wait --wait-timeout 240 || exit 83
ln -s "$PWD" current || exit 88
mv -Tf current /opt/chronos/current || exit 88
install -m 0644 deploy/chronos-{cleanup,backup,probe}.{service,timer} /etc/systemd/system/ || exit 89
systemctl daemon-reload || exit 89
systemctl enable --now chronos-{cleanup,backup,probe}.timer || exit 89
