#!/usr/bin/env bash
# Daily Paperless backup: full portable export (originals + metadata + manifest) mirrored into
# ~/Paperless/export; restore with `document_importer`. Local to the host, like the other dumps.
set -euo pipefail
export PATH=/opt/homebrew/bin:$PATH
docker exec paperless document_exporter ../export --delete --compare-checksums --no-progress-bar
echo "$(date -Iseconds) ok ~/Paperless/export"
