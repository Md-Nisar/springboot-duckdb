#!/bin/sh
# Registers the S3 (MinIO) and local-file storage plugins through Drill's REST API.
set -eu
DRILL=${DRILL_URL:-http://localhost:8047}
for f in s3-plugin.json local-plugin.json; do
  name=$(sed -n 's/.*"name": "\([^"]*\)".*/\1/p' "$(dirname "$0")/$f" | head -1)
  curl -sf -X POST -H 'Content-Type: application/json' --data @"$(dirname "$0")/$f" "$DRILL/storage/$name.json"; echo
done
