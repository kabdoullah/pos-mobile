"""Auteur des opérations, séquence d'appareil et points de contrôle.

Revision ID: 5c1e8a2f4b90
Revises: 77454967b426
Create Date: 2026-12-05

Phase 6a de Ma Caisse Business (ADR-0019, §5.3 et §5.4 du document de
conception). Schéma uniquement, aucune donnée existante modifiée (pas de
backfill : les triggers d'immuabilité l'interdisent, l'historique se lit par
created_by → store_members.user_id) :

- sales, sale_returns : performed_by_member_id, device_id, device_seq,
  auth_level, attribution_status ;
- cash_sessions : opened_by_member_id, closed_by_member_id, open_device_seq,
  close_device_seq, attribution_status, close_attribution_status ;
- cash_movements : performed_by_member_id, device_id, device_seq,
  attribution_status ;
- stock_movements : performed_by_member_id, device_id (auteur de la vente ou
  du retour ; sinon, par trigger, le membre de la requête) ;
- products, categories : updated_by_member_id, posé par un trigger depuis
  app.actor_member_id (membre de la requête ou auteur de l'opération) ;
- store_devices.last_seq_head ; table device_checkpoints (RLS) ;
- FK composites (store_id, membre) et (store_id, appareil) : la base refuse un
  membre ou un appareil d'une autre boutique. Créées NOT VALID puis validées
  (colonnes neuves, toutes NULL : validation immédiate, sans verrou long) ;
- purge_store recréée : device_checkpoints avant store_devices.

Downgrade : refusé si une opération porte un auteur ou si un point de contrôle
existe ; sinon tout est retiré.

ATTENTION : SQL raw (RLS, triggers, fonctions) non détecté par autogenerate.
Sauvegarde obligatoire avant application en production.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5c1e8a2f4b90"
down_revision: str | None = "77454967b426"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RLS_USING = "store_id = NULLIF(current_setting('app.current_store_id', true), '')::uuid"
_ADMIN = "current_setting('app.is_platform_admin', true) = 'on'"

_AUTH_LEVEL = "auth_level IS NULL OR auth_level IN ('server', 'device', 'legacy')"
_STATUS = "('verified', 'offline_window', 'legacy')"

# Tables à auteur complet.
_OPERATION_TABLES = ("sales", "sale_returns")

# Ordre imposé par les clés étrangères (enfants avant parents). Version
# précédente : 1bb4101967a3_store_devices_activity_log.
_PURGE_TABLES_BEFORE = (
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
    "device_checkpoints",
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


def _member_fk(table: str, column: str, name: str) -> None:
    op.execute(
        f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY (store_id, {column}) "
        "REFERENCES store_members(store_id, id) NOT VALID;"
    )
    op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {name};")


def _device_fk(table: str, column: str, name: str) -> None:
    op.execute(
        f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY (store_id, {column}) "
        "REFERENCES store_devices(store_id, id) NOT VALID;"
    )
    op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {name};")


def upgrade() -> None:
    for table in _OPERATION_TABLES:
        op.execute(f"""
            ALTER TABLE {table}
                ADD COLUMN performed_by_member_id UUID NULL,
                ADD COLUMN device_id UUID NULL,
                ADD COLUMN device_seq BIGINT NULL,
                ADD COLUMN auth_level VARCHAR(8) NULL,
                ADD COLUMN attribution_status VARCHAR(16) NULL,
                ADD CONSTRAINT chk_{table}_auth_level CHECK ({_AUTH_LEVEL}),
                ADD CONSTRAINT chk_{table}_attribution_status
                    CHECK (attribution_status IS NULL OR attribution_status IN {_STATUS}),
                ADD CONSTRAINT chk_{table}_device_seq CHECK (device_seq IS NULL OR device_seq > 0);
        """)
        _member_fk(table, "performed_by_member_id", f"fk_{table}_performed_by_member")
        _device_fk(table, "device_id", f"fk_{table}_device")
    # Ventes d'un membre (caissier : ses ventes du jour, TD-6).
    op.execute(
        "CREATE INDEX ix_sales_store_member_created ON sales "
        "(store_id, performed_by_member_id, created_at) "
        "WHERE performed_by_member_id IS NOT NULL;"
    )

    op.execute(f"""
        ALTER TABLE cash_sessions
            ADD COLUMN opened_by_member_id UUID NULL,
            ADD COLUMN closed_by_member_id UUID NULL,
            ADD COLUMN open_device_seq BIGINT NULL,
            ADD COLUMN close_device_seq BIGINT NULL,
            ADD COLUMN attribution_status VARCHAR(16) NULL,
            ADD COLUMN close_attribution_status VARCHAR(16) NULL,
            ADD CONSTRAINT chk_cash_sessions_attribution_status
                CHECK (attribution_status IS NULL OR attribution_status IN {_STATUS}),
            ADD CONSTRAINT chk_cash_sessions_close_attribution_status
                CHECK (close_attribution_status IS NULL OR close_attribution_status IN {_STATUS});
    """)
    _member_fk("cash_sessions", "opened_by_member_id", "fk_cash_sessions_opened_by_member")
    _member_fk("cash_sessions", "closed_by_member_id", "fk_cash_sessions_closed_by_member")

    op.execute(f"""
        ALTER TABLE cash_movements
            ADD COLUMN performed_by_member_id UUID NULL,
            ADD COLUMN device_id UUID NULL,
            ADD COLUMN device_seq BIGINT NULL,
            ADD COLUMN attribution_status VARCHAR(16) NULL,
            ADD CONSTRAINT chk_cash_movements_attribution_status
                CHECK (attribution_status IS NULL OR attribution_status IN {_STATUS});
    """)
    _member_fk("cash_movements", "performed_by_member_id", "fk_cash_movements_performed_by_member")
    _device_fk("cash_movements", "device_id", "fk_cash_movements_device")

    op.execute("""
        ALTER TABLE stock_movements
            ADD COLUMN performed_by_member_id UUID NULL,
            ADD COLUMN device_id UUID NULL;
    """)
    _member_fk(
        "stock_movements", "performed_by_member_id", "fk_stock_movements_performed_by_member"
    )
    _device_fk("stock_movements", "device_id", "fk_stock_movements_device")
    # Auteur par défaut d'un mouvement de stock : membre de la requête. Une
    # vente ou un retour pose explicitement son propre auteur.
    op.execute("""
        CREATE OR REPLACE FUNCTION default_stock_movement_member()
        RETURNS TRIGGER AS $$
        BEGIN
            IF NEW.performed_by_member_id IS NULL THEN
                NEW.performed_by_member_id := actor_member_of(NEW.store_id);
            END IF;
            RETURN NEW;
        END;
        $$ language 'plpgsql';
    """)
    op.execute("""
        CREATE TRIGGER trg_stock_movements_default_member
            BEFORE INSERT ON stock_movements
            FOR EACH ROW EXECUTE FUNCTION default_stock_movement_member();
    """)

    for table in ("products", "categories"):
        op.execute(f"ALTER TABLE {table} ADD COLUMN updated_by_member_id UUID NULL;")
        _member_fk(table, "updated_by_member_id", f"fk_{table}_updated_by_member")
    # Membre de la requête (app.actor_member_id, posé par l'API), seulement
    # s'il appartient à la boutique de la ligne (sinon NULL : jamais d'erreur
    # de FK ni d'attribution à un membre d'une autre boutique).
    op.execute("""
        CREATE OR REPLACE FUNCTION actor_member_of(p_store_id uuid)
        RETURNS uuid
        STABLE
        AS $$
            SELECT m.id FROM store_members m
            WHERE m.id = NULLIF(current_setting('app.actor_member_id', true), '')::uuid
              AND m.store_id = p_store_id;
        $$ language 'sql';
    """)
    # Dernier auteur d'un produit ou d'une catégorie.
    op.execute("""
        CREATE OR REPLACE FUNCTION set_updated_by_member()
        RETURNS TRIGGER AS $$
        BEGIN
            NEW.updated_by_member_id := coalesce(
                actor_member_of(NEW.store_id), NEW.updated_by_member_id
            );
            RETURN NEW;
        END;
        $$ language 'plpgsql';
    """)
    for table in ("products", "categories"):
        op.execute(f"""
            CREATE TRIGGER trg_{table}_updated_by_member
                BEFORE INSERT OR UPDATE ON {table}
                FOR EACH ROW EXECUTE FUNCTION set_updated_by_member();
        """)

    op.execute("""
        ALTER TABLE store_devices
            ADD COLUMN last_seq_head BIGINT NOT NULL DEFAULT 0,
            ADD CONSTRAINT chk_store_devices_last_seq_head CHECK (last_seq_head >= 0);
    """)
    op.execute("""
        CREATE TABLE device_checkpoints (
            id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            store_id       UUID NOT NULL,
            device_id      UUID NOT NULL,
            seq_head       BIGINT NOT NULL CHECK (seq_head >= 0),
            roster_version BIGINT NOT NULL CHECK (roster_version >= 0),
            kind           VARCHAR(16) NOT NULL DEFAULT 'contact'
                CHECK (kind IN ('contact', 'revocation_seen')),
            recorded_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT fk_device_checkpoints_device FOREIGN KEY (store_id, device_id)
                REFERENCES store_devices(store_id, id)
        );
    """)
    op.execute(
        "CREATE INDEX ix_device_checkpoints_device_time "
        "ON device_checkpoints(device_id, recorded_at);"
    )
    op.execute(
        "CREATE INDEX ix_device_checkpoints_device_roster "
        "ON device_checkpoints(device_id, roster_version);"
    )
    op.execute("ALTER TABLE device_checkpoints ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE device_checkpoints FORCE ROW LEVEL SECURITY;")
    op.execute(f"""
        CREATE POLICY rls_device_checkpoints_tenant_isolation ON device_checkpoints
            USING ({_RLS_USING})
            WITH CHECK ({_RLS_USING});
    """)
    op.execute(f"""
        CREATE POLICY rls_device_checkpoints_platform_admin_read ON device_checkpoints
            FOR SELECT USING ({_ADMIN});
    """)
    # Journal des contacts : jamais modifié, supprimé seulement par purge_store.
    op.execute("""
        CREATE OR REPLACE FUNCTION prevent_device_checkpoints_modification()
        RETURNS TRIGGER AS $$
        BEGIN
            IF TG_OP = 'DELETE'
               AND OLD.store_id = NULLIF(current_setting('app.purging_store_id', true), '')::uuid
            THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'device_checkpoints: % not allowed', TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$ language 'plpgsql';
    """)
    op.execute("""
        CREATE TRIGGER trg_device_checkpoints_immutable
            BEFORE UPDATE OR DELETE ON device_checkpoints
            FOR EACH ROW EXECUTE FUNCTION prevent_device_checkpoints_modification();
    """)
    _create_purge_store(_PURGE_TABLES_AFTER)


def downgrade() -> None:
    op.execute("SET LOCAL row_security = off;")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM device_checkpoints)
               OR EXISTS (SELECT 1 FROM sales WHERE performed_by_member_id IS NOT NULL)
               OR EXISTS (SELECT 1 FROM sale_returns WHERE performed_by_member_id IS NOT NULL)
               OR EXISTS (SELECT 1 FROM cash_sessions WHERE opened_by_member_id IS NOT NULL)
               OR EXISTS (SELECT 1 FROM cash_movements WHERE performed_by_member_id IS NOT NULL)
            THEN
                RAISE EXCEPTION 'Downgrade refusé : des opérations portent un auteur (phase 6).';
            END IF;
        END $$;
    """)
    _create_purge_store(_PURGE_TABLES_BEFORE)
    op.execute("DROP TABLE device_checkpoints;")
    op.execute("DROP FUNCTION prevent_device_checkpoints_modification();")
    op.execute(
        "ALTER TABLE store_devices DROP CONSTRAINT chk_store_devices_last_seq_head, "
        "DROP COLUMN last_seq_head;"
    )
    for table in ("products", "categories"):
        op.execute(f"DROP TRIGGER trg_{table}_updated_by_member ON {table};")
        op.execute(
            f"ALTER TABLE {table} DROP CONSTRAINT fk_{table}_updated_by_member, "
            "DROP COLUMN updated_by_member_id;"
        )
    op.execute("DROP FUNCTION set_updated_by_member();")
    op.execute("DROP TRIGGER trg_stock_movements_default_member ON stock_movements;")
    op.execute("DROP FUNCTION default_stock_movement_member();")
    op.execute("DROP FUNCTION actor_member_of(uuid);")
    op.execute(
        "ALTER TABLE stock_movements "
        "DROP CONSTRAINT fk_stock_movements_device, "
        "DROP CONSTRAINT fk_stock_movements_performed_by_member, "
        "DROP COLUMN performed_by_member_id, DROP COLUMN device_id;"
    )
    op.execute(
        "ALTER TABLE cash_movements "
        "DROP CONSTRAINT fk_cash_movements_device, "
        "DROP CONSTRAINT fk_cash_movements_performed_by_member, "
        "DROP CONSTRAINT chk_cash_movements_attribution_status, "
        "DROP COLUMN performed_by_member_id, DROP COLUMN device_id, "
        "DROP COLUMN device_seq, DROP COLUMN attribution_status;"
    )
    op.execute(
        "ALTER TABLE cash_sessions "
        "DROP CONSTRAINT fk_cash_sessions_opened_by_member, "
        "DROP CONSTRAINT fk_cash_sessions_closed_by_member, "
        "DROP CONSTRAINT chk_cash_sessions_attribution_status, "
        "DROP CONSTRAINT chk_cash_sessions_close_attribution_status, "
        "DROP COLUMN opened_by_member_id, DROP COLUMN closed_by_member_id, "
        "DROP COLUMN open_device_seq, DROP COLUMN close_device_seq, "
        "DROP COLUMN attribution_status, DROP COLUMN close_attribution_status;"
    )
    op.execute("DROP INDEX ix_sales_store_member_created;")
    for table in _OPERATION_TABLES:
        op.execute(
            f"ALTER TABLE {table} "
            f"DROP CONSTRAINT fk_{table}_device, "
            f"DROP CONSTRAINT fk_{table}_performed_by_member, "
            f"DROP CONSTRAINT chk_{table}_auth_level, "
            f"DROP CONSTRAINT chk_{table}_attribution_status, "
            f"DROP CONSTRAINT chk_{table}_device_seq, "
            "DROP COLUMN performed_by_member_id, DROP COLUMN device_id, DROP COLUMN device_seq, "
            "DROP COLUMN auth_level, DROP COLUMN attribution_status;"
        )
