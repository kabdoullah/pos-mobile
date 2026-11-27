#!/usr/bin/env bash
set -euo pipefail

# Les migrations tournent avec le rôle propriétaire des tables si
# MIGRATION_DATABASE_URL est défini (VPS : pos), l'API avec DATABASE_URL
# (VPS : pos_app, soumis à la RLS). Sans MIGRATION_DATABASE_URL, les deux
# utilisent DATABASE_URL.
echo "Running database migrations..."
if [[ -n "${MIGRATION_DATABASE_URL:-}" ]]; then
    DATABASE_URL="$MIGRATION_DATABASE_URL" alembic upgrade head
else
    alembic upgrade head
fi

echo "Starting application..."
exec uvicorn app.main:app --host 0.0.0.0 --port 8000
