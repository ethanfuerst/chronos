#!/usr/bin/env bash
set -Eeuo pipefail
trap 'exit 1' ERR
umask 077

location=${1-}
image=${2-}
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

compose_for_images images.env
if ! check_release images.env; then
  compose_for_images "$candidate"
  check_release "$candidate" || exit 85
  python3 deploy/probe.py --deployment "$candidate" "$location" || exit 85
  mv "$candidate" images.env || exit 88
  exit 0
fi
docker pull "$image"
compose_for_images "$candidate"
replace_location() {
  "${compose[@]}" up -d --no-deps --wait --wait-timeout 180 "$location" || return 84
  if [[ -z $current ]]; then
    write_workspace "$candidate" > dagster/.workspace.next || return 86
    mv dagster/.workspace.next dagster/workspace.active.yaml || return 86
    "${compose[@]}" up -d --no-deps --force-recreate --wait --wait-timeout 180 webserver daemon || return 87
  fi
  check_release "$candidate" || return 85
  python3 deploy/probe.py --deployment "$candidate" "$location" || return 85
  mv "$candidate" images.env || return 88
}

if [[ $image == "$current" ]]; then
  python3 deploy/probe.py --deployment images.env "$location" || exit 85
  exit 0
fi

replace_location && exit 0
status=$?

if [[ -z $current ]]; then
  "${compose[@]}" rm -sf "$location" || exit 90
  write_workspace images.env > dagster/.workspace.next || exit 90
  mv dagster/.workspace.next dagster/workspace.active.yaml || exit 90
  compose_for_images images.env || exit 90
  "${compose[@]}" up -d --no-deps --force-recreate --wait --wait-timeout 180 webserver daemon || exit 90
else
  compose_for_images images.env || exit 90
  "${compose[@]}" up -d --no-deps --wait --wait-timeout 180 "$location" || exit 90
fi
check_release images.env || exit 90
if [[ -n $current ]]; then
  python3 deploy/probe.py --deployment images.env "$location" || exit 90
else
  python3 deploy/probe.py --deployment images.env || exit 90
fi
exit "$status"
