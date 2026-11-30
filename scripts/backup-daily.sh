#!/usr/bin/env bash
# Sauvegarde quotidienne (cron, voir docs/runbook.md) : backup-now.sh daily,
# puis suppression des copies locales de plus de 7 jours. La rétention côté
# B2 (30 jours) est une règle de cycle de vie du bucket.
set -euo pipefail

out=$("$(dirname "$0")/backup-now.sh" daily | tail -n 1)
find "$(dirname "$out")" -name 'pos-*.dump.gpg' -mtime +7 -delete

echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) sauvegarde OK : $out"
