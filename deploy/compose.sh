#!/usr/bin/env bash
compose_for_images() {
  local images=$1
  compose=(docker compose --env-file /etc/chronos/runtime.env
    --env-file "$images" -f dagster/compose.yaml -f dagster/compose.workspace.yaml)
  if grep -q '^SAMPLE_IMAGE=' "$images"; then
    compose+=(-f dagster/compose.sample.yaml)
  fi
  if grep -q '^FISCAL_PIPELINE_IMAGE=' "$images"; then
    compose+=(-f dagster/compose.fiscal-pipeline.yaml)
  fi
}

write_workspace() {
  local images=$1
  if grep -q '^SAMPLE_IMAGE=' "$images"; then
    cat dagster/workspace.sample.yaml
  elif grep -q '^FISCAL_PIPELINE_IMAGE=' "$images"; then
    echo 'load_from:'
  else
    cat dagster/workspace.yaml
  fi
  if grep -q '^FISCAL_PIPELINE_IMAGE=' "$images"; then
    cat dagster/workspace.fiscal-pipeline.yaml
  fi
}
