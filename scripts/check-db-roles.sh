#!/usr/bin/env bash
# Vérifie que l'API peut se connecter avec un rôle soumis à la RLS.
#
# Usage : scripts/check-db-roles.sh [arguments docker compose…]
#   ex. sur le VPS : scripts/check-db-roles.sh
#       en test     : scripts/check-db-roles.sh -p pos-vpscheck --env-file /chemin/vps.env
#
# Sort en code 1 au premier échec (« FAIL: … »), affiche « OK » sinon.
# Ne modifie rien : le test d'isolation tourne dans une transaction annulée.
set -euo pipefail

COMPOSE_ARGS=("$@")

psql_admin() {
    docker compose ${COMPOSE_ARGS[@]+"${COMPOSE_ARGS[@]}"} exec -T postgres \
        psql -U pos -d pos -v ON_ERROR_STOP=1 -Atq "$@"
}

fail() {
    echo "FAIL: $1" >&2
    exit 1
}

role_ok=$(psql_admin -c \
    "SELECT NOT (rolsuper OR rolbypassrls) FROM pg_roles WHERE rolname = 'pos_app'")
[[ -n "$role_ok" ]] || fail "role pos_app absent"
[[ "$role_ok" == "t" ]] || fail "pos_app est superutilisateur ou BYPASSRLS"

owned=$(psql_admin -c \
    "SELECT count(*) FROM pg_tables WHERE schemaname = 'public' AND tableowner = 'pos_app'")
[[ "$owned" == "0" ]] || fail "pos_app possède $owned table(s) : la RLS ne s'appliquerait pas"

missing=$(psql_admin -c "
    SELECT coalesce(string_agg(c.relname, ', '), '')
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relrowsecurity
      AND NOT has_table_privilege('pos_app', c.oid, 'SELECT,INSERT,UPDATE,DELETE')")
[[ -z "$missing" ]] || fail "droits manquants pour pos_app sur : $missing"

# Fonctions SECURITY DEFINER : exécutables par pos_app seul (TD-7, ADR-0002).
for fn in 'store_id_for_owner(uuid)' 'active_membership_for_user(uuid)'; do
    lookup=$(psql_admin -c "
        SELECT has_function_privilege('public', '$fn', 'EXECUTE')
            || ',' || has_function_privilege('pos_app', '$fn', 'EXECUTE')")
    [[ "$lookup" == "false,true" ]] \
        || fail "$fn : EXECUTE PUBLIC,pos_app = $lookup (attendu false,true)"
done

visible=$(psql_admin <<'SQL'
BEGIN;
INSERT INTO users (id, password_hash, phone_number)
VALUES ('00000000-0000-4000-8000-0000000000a1', 'x', '+22500000000001'),
       ('00000000-0000-4000-8000-0000000000b1', 'x', '+22500000000002');
INSERT INTO stores (id, owner_id, name)
VALUES ('00000000-0000-4000-8000-0000000000a2', '00000000-0000-4000-8000-0000000000a1', 'check A'),
       ('00000000-0000-4000-8000-0000000000b2', '00000000-0000-4000-8000-0000000000b1', 'check B');
SET LOCAL ROLE pos_app;
SET LOCAL app.current_store_id = '00000000-0000-4000-8000-0000000000a2';
SELECT count(*) FROM stores;
ROLLBACK;
SQL
)
[[ "$visible" == "1" ]] || fail "isolation RLS : pos_app voit ${visible:-0} boutique(s) au lieu de 1"

echo "OK"
