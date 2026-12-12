"""store_members : membres d'une boutique, propriétaire existant migré.

Revision ID: de803566a021
Revises: c119812f7d7b
Create Date: 2026-12-04

Phase 2 de Ma Caisse Business (ADR-0019). Schéma :

- types member_role et member_disabled_reason ;
- stores.roster_version (BIGINT NOT NULL DEFAULT 1) ;
- table store_members (colonnes du §5.2 du document d'architecture, sans
  celles du PIN et de l'activation, ajoutées en phase 4), unicités partielles,
  FK composites d'auteur, RLS tenant + lecture admin, trigger updated_at,
  trigger refusant DELETE hors purge_store ;
- fonction active_membership_for_user (SECURITY DEFINER), EXECUTE réservé à
  pos_app (même modèle que store_id_for_owner, ADR-0002) ;
- purge_store recréée pour supprimer aussi store_members.

Données : un membre `owner` par boutique (compte = stores.owner_id, nom =
users.display_name, sinon « Propriétaire »), ON CONFLICT DO NOTHING (rejouable),
puis contrôle « autant de propriétaires actifs que de boutiques » avant commit.

Downgrade : refusé si un membre autre que propriétaire existe (employés créés
après la phase 7) ; sinon tout est retiré, les propriétaires se déduisant de
stores.owner_id.

ATTENTION : SQL raw (types, RLS, triggers, fonctions, données) non détecté par
autogenerate. Sauvegarde obligatoire avant application en production.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "de803566a021"
down_revision: str | None = "c119812f7d7b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RLS_USING = "store_id = NULLIF(current_setting('app.current_store_id', true), '')::uuid"
_ADMIN = "current_setting('app.is_platform_admin', true) = 'on'"

# Ordre imposé par les clés étrangères (enfants avant parents). Version
# précédente : a7c3e9f1b2d4_add_cash_count_lines.
_PURGE_TABLES_BEFORE = (
    "stock_movements",
    "sale_return_items",
    "sale_returns",
    "sale_items",
    "sales",
    "cash_movements",
    "cash_count_lines",
    "cash_sessions",
    "product_images",
    "products",
    "categories",
    "store_logos",
)
_PURGE_TABLES_AFTER = (*_PURGE_TABLES_BEFORE, "store_members")


def _create_purge_store(tables: tuple[str, ...]) -> None:
    deletes = "\n".join(
        f"            DELETE FROM {table} WHERE store_id = p_store_id;" for table in tables
    )
    op.execute(f"""
        CREATE OR REPLACE FUNCTION purge_store(p_store_id uuid)
        RETURNS void
        SECURITY INVOKER
        AS $$
        DECLARE
            deleted_stores integer;
        BEGIN
            PERFORM set_config('app.purging_store_id', p_store_id::text, true);
{deletes}
            DELETE FROM stores WHERE id = p_store_id;
            GET DIAGNOSTICS deleted_stores = ROW_COUNT;
            PERFORM set_config('app.purging_store_id', '', true);
            IF deleted_stores = 0 THEN
                RAISE EXCEPTION 'purge_store: store % not deleted (not found or not visible)',
                    p_store_id;
            END IF;
        END;
        $$ language 'plpgsql';
    """)


def upgrade() -> None:
    op.execute("CREATE TYPE member_role AS ENUM ('owner', 'manager', 'cashier');")
    op.execute("CREATE TYPE member_disabled_reason AS ENUM ('manual', 'plan_downgrade');")
    op.execute("ALTER TABLE stores ADD COLUMN roster_version BIGINT NOT NULL DEFAULT 1;")

    op.execute("""
        CREATE TABLE store_members (
            id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            store_id                UUID NOT NULL
                CONSTRAINT fk_store_members_store REFERENCES stores(id) ON DELETE RESTRICT,
            user_id                 UUID NULL
                CONSTRAINT fk_store_members_user REFERENCES users(id) ON DELETE SET NULL,
            display_name            VARCHAR(80) NOT NULL,
            role                    member_role NOT NULL,
            is_active               BOOLEAN NOT NULL DEFAULT true,
            roster_version          BIGINT NOT NULL,
            disabled_at             TIMESTAMPTZ NULL,
            disabled_roster_version BIGINT NULL,
            disabled_reason         member_disabled_reason NULL,
            disabled_by_member_id   UUID NULL,
            created_by_member_id    UUID NULL,
            created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_store_members_display_name CHECK (btrim(display_name) <> ''),
            CONSTRAINT uq_store_members_store_id_id UNIQUE (store_id, id),
            CONSTRAINT ck_store_members_disabled CHECK (
                (is_active AND disabled_at IS NULL AND disabled_roster_version IS NULL
                     AND disabled_reason IS NULL)
                OR (NOT is_active AND disabled_at IS NOT NULL
                     AND disabled_roster_version IS NOT NULL AND disabled_reason IS NOT NULL)),
            CONSTRAINT ck_store_members_owner_not_plan_disabled CHECK (
                role <> 'owner' OR disabled_reason IS DISTINCT FROM 'plan_downgrade'),
            CONSTRAINT ck_store_members_owner_account CHECK (
                role <> 'owner' OR user_id IS NOT NULL),
            CONSTRAINT fk_store_members_disabled_by FOREIGN KEY (store_id, disabled_by_member_id)
                REFERENCES store_members(store_id, id),
            CONSTRAINT fk_store_members_created_by FOREIGN KEY (store_id, created_by_member_id)
                REFERENCES store_members(store_id, id)
        );
    """)
    op.execute("CREATE INDEX ix_store_members_store_id ON store_members(store_id);")
    # Un seul propriétaire actif par boutique.
    op.execute("""
        CREATE UNIQUE INDEX uq_store_members_one_owner ON store_members(store_id)
            WHERE role = 'owner' AND is_active;
    """)
    # Un compte au plus une fois par boutique.
    op.execute("""
        CREATE UNIQUE INDEX uq_store_members_store_user ON store_members(store_id, user_id)
            WHERE user_id IS NOT NULL;
    """)
    # V1 : un compte n'est membre actif que d'une boutique (login sans choix de boutique).
    op.execute("""
        CREATE UNIQUE INDEX uq_store_members_user_single_store ON store_members(user_id)
            WHERE user_id IS NOT NULL AND is_active;
    """)
    # Noms distincts parmi les membres actifs (sélecteur de profil, reçus).
    op.execute("""
        CREATE UNIQUE INDEX uq_store_members_active_name
            ON store_members(store_id, lower(display_name)) WHERE is_active;
    """)

    op.execute("ALTER TABLE store_members ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE store_members FORCE ROW LEVEL SECURITY;")
    op.execute(f"""
        CREATE POLICY rls_store_members_tenant_isolation ON store_members
            USING ({_RLS_USING})
            WITH CHECK ({_RLS_USING});
    """)
    op.execute(f"""
        CREATE POLICY rls_store_members_platform_admin_read ON store_members
            FOR SELECT USING ({_ADMIN});
    """)

    op.execute("""
        CREATE TRIGGER trg_store_members_updated_at
            BEFORE UPDATE ON store_members
            FOR EACH ROW
            EXECUTE FUNCTION update_updated_at_column();
    """)
    # Un membre reste l'auteur de l'historique : jamais supprimé, sauf purge_store.
    op.execute("""
        CREATE OR REPLACE FUNCTION prevent_store_members_delete()
        RETURNS TRIGGER AS $$
        BEGIN
            IF OLD.store_id = NULLIF(current_setting('app.purging_store_id', true), '')::uuid
            THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'store_members: DELETE not allowed'
                USING ERRCODE = 'feature_not_supported';
        END;
        $$ language 'plpgsql';
    """)
    op.execute("""
        CREATE TRIGGER trg_store_members_prevent_delete
            BEFORE DELETE ON store_members
            FOR EACH ROW
            EXECUTE FUNCTION prevent_store_members_delete();
    """)

    # Appartenance active d'un compte, avant de connaître la boutique (login).
    # Seuls les identifiants et le rôle sortent ; la suite se lit sous RLS.
    op.execute("""
        CREATE FUNCTION active_membership_for_user(p_user_id uuid)
        RETURNS TABLE (store_id uuid, member_id uuid, role member_role)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT m.store_id, m.id, m.role
            FROM store_members m
            WHERE m.user_id = p_user_id AND m.is_active
        $$;
    """)
    op.execute("REVOKE EXECUTE ON FUNCTION active_membership_for_user(uuid) FROM PUBLIC;")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'pos_app') THEN
                GRANT EXECUTE ON FUNCTION active_membership_for_user(uuid) TO pos_app;
            END IF;
        END $$;
    """)

    _create_purge_store(_PURGE_TABLES_AFTER)

    # Données : un propriétaire par boutique. Sans RLS : sous FORCE RLS et sans
    # contexte, un rôle non superutilisateur ne verrait aucune boutique.
    op.execute("SET LOCAL row_security = off;")
    op.execute("""
        INSERT INTO store_members (store_id, user_id, display_name, role, roster_version)
        SELECT s.id, s.owner_id,
               COALESCE(NULLIF(btrim(u.display_name), ''), 'Propriétaire'),
               'owner', s.roster_version
        FROM stores s
        JOIN users u ON u.id = s.owner_id
        ON CONFLICT DO NOTHING;
    """)
    op.execute("""
        DO $$
        DECLARE
            n_stores bigint;
            n_owners bigint;
        BEGIN
            SELECT count(*) INTO n_stores FROM stores;
            SELECT count(*) INTO n_owners FROM store_members
                WHERE role = 'owner' AND is_active;
            IF n_stores <> n_owners THEN
                RAISE EXCEPTION 'store_members: % boutique(s) pour % propriétaire(s) actif(s)',
                    n_stores, n_owners;
            END IF;
        END $$;
    """)


def downgrade() -> None:
    op.execute("SET LOCAL row_security = off;")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM store_members WHERE role <> 'owner') THEN
                RAISE EXCEPTION 'Downgrade refusé : des employés existent (ADR-0019).';
            END IF;
        END $$;
    """)

    _create_purge_store(_PURGE_TABLES_BEFORE)

    op.execute("DROP FUNCTION IF EXISTS active_membership_for_user(uuid);")
    op.execute("DROP TABLE store_members;")
    op.execute("DROP FUNCTION IF EXISTS prevent_store_members_delete();")
    op.execute("ALTER TABLE stores DROP COLUMN roster_version;")
    op.execute("DROP TYPE member_disabled_reason;")
    op.execute("DROP TYPE member_role;")
