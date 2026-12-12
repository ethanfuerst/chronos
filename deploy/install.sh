#!/usr/bin/env bash
set -euo pipefail
umask 077

revision=$1
runtime=$2
sample=$3
[[ $revision =~ ^[0-9a-f]{64}$ ]]
[[ $runtime =~ ^ghcr\.io/[a-z0-9_-]+/chronos@sha256:[a-f0-9]{64}$ ]]
compose=(docker compose --env-file /etc/chronos/runtime.env --env-file images.env -f dagster/compose.yaml)
if [[ -n $sample ]]; then
  [[ $sample =~ ^ghcr\.io/[a-z0-9_-]+/chronos-smoke-private@sha256:[a-f0-9]{64}$ ]]
  compose+=(-f dagster/compose.sample.yaml)
fi

exec 9>/run/chronos.lock
flock -w 120 9
printf 'DAGSTER_IMAGE=%s\nSAMPLE_IMAGE=%s\n' "$runtime" "$sample" > images.env
printf '%s\n' "$revision" > revision

"${compose[@]}" config -q
"${compose[@]}" pull
"${compose[@]}" stop daemon webserver
"${compose[@]}" up -d --wait postgres
"${compose[@]}" run --rm --no-deps webserver dagster instance migrate
"${compose[@]}" up -d --remove-orphans --wait --wait-timeout 240
ln -s "$PWD" current
mv -Tf current /opt/chronos/current
install -m 0644 deploy/chronos-cleanup.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now chronos-cleanup.timer
