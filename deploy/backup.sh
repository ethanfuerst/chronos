#!/usr/bin/env bash
set -euo pipefail
umask 077
cd /opt/chronos/current
archive=$(mktemp)
trap 'rm -- "$archive"' EXIT
docker compose --env-file /etc/chronos/runtime.env --env-file images.env -f dagster/compose.yaml \
  exec -T postgres pg_dump --no-password -U dagster -Fc dagster |
  age -r "$AGE_RECIPIENT" > "$archive"

python3 - "$archive" <<'PY'
import os
import re
import sys
from datetime import datetime, timezone

import boto3

region = os.environ['SPACES_REGION']
if not re.fullmatch(r'[a-z]+[0-9]+', region):
    sys.exit('Invalid Spaces region')
client = boto3.client('s3', region_name=region, endpoint_url=f'https://{region}.digitaloceanspaces.com')
key = datetime.now(timezone.utc).strftime('dagster/%Y-%m-%dT%H%M%SZ.dump.age')
client.upload_file(sys.argv[1], os.environ['BACKUP_BUCKET'], key, ExtraArgs={'ACL': 'private'})
PY

install -d -m 0700 /var/lib/chronos
touch /var/lib/chronos/backup-uploaded
