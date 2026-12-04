"""store_devices, store_activity_log, cash_sessions.store_device_id.

Revision ID: 1bb4101967a3
Revises: de803566a021
Create Date: 2026-12-04

Phase 3 de Ma Caisse Business (ADR-0019). Schéma uniquement, aucune donnée
existante modifiée :

- store_devices : un enregistrement d'appareil (id attribué par le serveur),
  secret de rafraîchissement haché (courant et précédent), révocation ; une
  installation n'a qu'un enregistrement actif par boutique ; FK composites vers
  store_members. Les colonnes de séquence et la table device_checkpoints
  arrivent en phase 6 ;
- store_activity_log : journal immuable (trigger : ni UPDATE ni DELETE, sauf
  purge_store), créé dès cette phase (décision A5) ;
- cash_sessions.store_device_id (nullable) + FK composite vers store_devices ;
- users.legacy_refresh_cutoff_at (nullable) : refresh JWT historiques émis
  avant le dernier enregistrement d'appareil refusés ;
- RLS tenant + lecture admin sur les deux tables, trigger updated_at ;
- purge_store recréée (journal, puis appareils avant les membres).

Downgrade : refusé si un appareil a été enregistré (les apps perdraient leur
enregistrement) ; sinon tout est retiré.

ATTENTION : SQL raw (RLS, triggers, fonctions) non détecté par autogenerate.
Sauvegarde obligatoire avant application en production.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "1bb4101967a3"
down_revision: str | None = "de803566a021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RLS_USING = "store_id = NULLIF(current_setting('app.current_store_id', true), '')::uuid"
_ADMIN = "current_setting('app.is_platform_admin', true) = 'on'"

# Ordre imposé par les clés étrangères (enfants avant parents). Version
# précédente : de803566a021_store_members.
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
    "store_members",
)
_PURGE_TABLES_AFTER = (
    "store_activity_log",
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
    "store_devices",
    "store_members",
)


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


def _enable_rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")
    op.execute(f"""
        CREATE POLICY rls_{table}_tenant_isolation ON {table}
            USING ({_RLS_USING})
            WITH CHECK ({_RLS_USING});
    """)
    op.execute(f"""
        CREATE POLICY rls_{table}_platform_admin_read ON {table}
            FOR SELECT USING ({_ADMIN});
    """)


def upgrade() -> None:
    op.execute("""
        CREATE TABLE store_devices (
            id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            store_id              UUID NOT NULL
                CONSTRAINT fk_store_devices_store REFERENCES stores(id) ON DELETE RESTRICT,
            installation_id       UUID NOT NULL,
            name                  VARCHAR(60) NOT NULL,
            platform              VARCHAR(16) NOT NULL,
            app_build             INTEGER NOT NULL,
            enrolled_by_member_id UUID NOT NULL,
            enrolled_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            refresh_hash          CHAR(64) NOT NULL,
            refresh_prev_hash     CHAR(64) NULL,
            refresh_rotated_at    TIMESTAMPTZ NOT NULL,
            last_seen_at          TIMESTAMPTZ NOT NULL,
            revoked_at            TIMESTAMPTZ NULL,
            revoked_by_member_id  UUID NULL,
            revoke_reason         VARCHAR(32) NULL,
            created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_store_devices_name CHECK (btrim(name) <> ''),
            CONSTRAINT ck_store_devices_platform CHECK (platform IN ('android', 'ios')),
            CONSTRAINT ck_store_devices_app_build CHECK (app_build >= 0),
            CONSTRAINT ck_store_devices_revocation CHECK (
                (revoked_at IS NULL AND revoke_reason IS NULL AND revoked_by_member_id IS NULL)
                OR (revoked_at IS NOT NULL AND revoke_reason IS NOT NULL)),
            CONSTRAINT ck_store_devices_revoke_reason CHECK (revoke_reason IN (
                'owner_revoked', 'refresh_reuse', 'password_reset', 'unenrolled',
                'replaced', 'inactive')),
            CONSTRAINT uq_store_devices_store_id_id UNIQUE (store_id, id),
            CONSTRAINT fk_store_devices_enrolled_by FOREIGN KEY (store_id, enrolled_by_member_id)
                REFERENCES store_members(store_id, id),
            CONSTRAINT fk_store_devices_revoked_by FOREIGN KEY (store_id, revoked_by_member_id)
                REFERENCES store_members(store_id, id)
        );
    """)
    op.execute("CREATE INDEX ix_store_devices_store_id ON store_devices(store_id);")
    # Une installation n'a qu'un enregistrement actif par boutique.
    op.execute("""
        CREATE UNIQUE INDEX uq_store_devices_active_installation
            ON store_devices(store_id, installation_id) WHERE revoked_at IS NULL;
    """)
    _enable_rls("store_devices")
    op.execute("""
        CREATE TRIGGER trg_store_devices_updated_at
            BEFORE UPDATE ON store_devices
            FOR EACH ROW
            EXECUTE FUNCTION update_updated_at_column();
    """)

    op.execute("""
        CREATE TABLE store_activity_log (
            id                 UUID PRIMARY KEY,
            store_id           UUID NOT NULL
                CONSTRAINT fk_store_activity_log_store REFERENCES stores(id) ON DELETE RESTRICT,
            actor_member_id    UUID NULL,
            target_member_id   UUID NULL,
            device_id          UUID NULL,
            device_seq         BIGINT NULL,
            event_type         VARCHAR(48) NOT NULL,
            details            JSONB NOT NULL DEFAULT '{}'::jsonb,
            attribution_status VARCHAR(16) NOT NULL DEFAULT 'verified',
            recorded_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            client_occurred_at TIMESTAMPTZ NULL,
            CONSTRAINT fk_store_activity_log_actor FOREIGN KEY (store_id, actor_member_id)
                REFERENCES store_members(store_id, id),
            CONSTRAINT fk_store_activity_log_target FOREIGN KEY (store_id, target_member_id)
                REFERENCES store_members(store_id, id),
            CONSTRAINT fk_store_activity_log_device FOREIGN KEY (store_id, device_id)
                REFERENCES store_devices(store_id, id)
        );
    """)
    op.execute("""
        CREATE INDEX ix_store_activity_log_store_time
            ON store_activity_log(store_id, recorded_at DESC);
    """)
    op.execute("""
        CREATE INDEX ix_store_activity_log_actor_time
            ON store_activity_log(actor_member_id, recorded_at DESC);
    """)
    _enable_rls("store_activity_log")
    op.execute("""
        CREATE OR REPLACE FUNCTION prevent_store_activity_log_modification()
        RETURNS TRIGGER AS $$
        BEGIN
            IF TG_OP = 'DELETE'
               AND OLD.store_id = NULLIF(current_setting('app.purging_store_id', true), '')::uuid
            THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'store_activity_log: % not allowed', TG_OP
                USING ERRCODE = 'feature_not_supported';
        END;
        $$ language 'plpgsql';
    """)
    op.execute("""
        CREATE TRIGGER trg_store_activity_log_immutable
            BEFORE UPDATE OR DELETE ON store_activity_log
            FOR EACH ROW
            EXECUTE FUNCTION prevent_store_activity_log_modification();
    """)

    op.execute("ALTER TABLE cash_sessions ADD COLUMN store_device_id UUID NULL;")
    op.execute("""
        ALTER TABLE cash_sessions ADD CONSTRAINT fk_cash_sessions_store_device
            FOREIGN KEY (store_id, store_device_id) REFERENCES store_devices(store_id, id);
    """)

    op.execute("ALTER TABLE users ADD COLUMN legacy_refresh_cutoff_at TIMESTAMPTZ NULL;")

    _create_purge_store(_PURGE_TABLES_AFTER)


def downgrade() -> None:
    op.execute("SET LOCAL row_security = off;")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM store_devices) THEN
                RAISE EXCEPTION 'Downgrade refusé : des appareils sont enregistrés (ADR-0019).';
            END IF;
        END $$;
    """)

    _create_purge_store(_PURGE_TABLES_BEFORE)

    op.execute("ALTER TABLE cash_sessions DROP CONSTRAINT fk_cash_sessions_store_device;")
    op.execute("ALTER TABLE cash_sessions DROP COLUMN store_device_id;")
    op.execute("DROP TABLE store_activity_log;")
    op.execute("DROP FUNCTION IF EXISTS prevent_store_activity_log_modification();")
    op.execute("DROP TABLE store_devices;")
    op.execute("ALTER TABLE users DROP COLUMN legacy_refresh_cutoff_at;")
