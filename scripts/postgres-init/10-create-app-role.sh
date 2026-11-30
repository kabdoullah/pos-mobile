#!/usr/bin/env bash
# Crée (ou met à jour) le rôle pos_app avec lequel l'API se connecte.
#
# pos_app n'est ni superutilisateur ni propriétaire des tables : la RLS
# s'applique à toutes ses requêtes. Les migrations et les sauvegardes
# tournent en $POSTGRES_USER (pos), qui reste propriétaire des tables.
#
# Lancé automatiquement par l'image Postgres à la création du volume
# (/docker-entrypoint-initdb.d). Idempotent : rejouable après une
# restauration ou sur un volume existant :
#   docker compose exec postgres bash /docker-entrypoint-initdb.d/10-create-app-role.sh
set -euo pipefail

: "${POSTGRES_USER:?}"
: "${POSTGRES_DB:?}"
: "${POS_APP_PASSWORD:?POS_APP_PASSWORD est requis}"

psql -v ON_ERROR_STOP=1 -q \
    --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -v app_password="$POS_APP_PASSWORD" \
    -v owner="$POSTGRES_USER" \
    -v db="$POSTGRES_DB" <<'SQL'
SELECT NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'pos_app') AS create_role \gset
\if :create_role
    CREATE ROLE pos_app LOGIN;
\endif
ALTER ROLE pos_app WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS
    PASSWORD :'app_password';

GRANT CONNECT ON DATABASE :"db" TO pos_app;
GRANT USAGE ON SCHEMA public TO pos_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO pos_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO pos_app;

-- Tables et séquences créées plus tard par les migrations (lancées en owner).
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO pos_app;
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO pos_app;
SQL

echo "pos_app prêt"
