#!/usr/bin/env bash
set -euo pipefail
export LC_ALL=C

invalid() {
  echo 'Expected runtime with no fields, deploy with a registered location and approved digest, or rollback with only a registered location.' >&2
  exit 1
}

case "${OPERATION-}" in
  runtime)
    [[ -z ${LOCATION-} && -z ${IMAGE-} ]] || invalid
    exit 0 ;;
  deploy|rollback) ;;
  *) invalid ;;
esac

case "${LOCATION-}" in
  fiscal-pipeline) package=fiscal-pipeline-dagster-private ;;
  e4nf6) package=e4nf6-dagster ;;
  box-office-tracking) package=box-office-tracking-dagster ;;
  *) invalid ;;
esac

if [[ $OPERATION == deploy ]]; then
  pattern="^ghcr\\.io/ethanfuerst/$package@sha256:[a-f0-9]{64}$"
  [[ ${IMAGE-} =~ $pattern ]] || invalid
else
  [[ -z ${IMAGE-} ]] || invalid
fi
printf '%s\n' "$package"
