"""device_member_sessions : membres ayant ouvert une session en ligne sur une installation.

Revision ID: 9d4b7e1a3c62
Revises: 5c1e8a2f4b90
Create Date: 2026-12-05

Phase 6b de Ma Caisse Business. Le PIN hors ligne n'existe sur un appareil
qu'après une vérification en ligne : un auteur d'opération qui n'a jamais
ouvert de session en ligne sur l'installation est refusé
(`author_not_seen_on_device`). Le propriétaire qui a enregistré l'appareil
est toujours accepté.

- table device_member_sessions (store_id, installation_id, member_id,
  first_seen_at), unique par (store_id, installation_id, member_id), FK
  composite vers store_members, RLS tenant + lecture admin ;
- alimentation depuis store_activity_log (activation, premier PIN du
  propriétaire, changement de PIN : événements qui portent l'appareil) ;
- trigger BEFORE DELETE sur store_members : purge_store supprime les membres,
  leurs sessions vues partent avec eux.

Downgrade : la table est supprimée (simple registre des sessions vues).

ATTENTION : SQL raw (RLS, trigger) non détecté par autogenerate. Sauvegarde
obligatoire avant application en production.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9d4b7e1a3c62"
down_revision: str | None = "5c1e8a2f4b90"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RLS_USING = "store_id = NULLIF(current_setting('app.current_store_id', true), '')::uuid"
_ADMIN = "current_setting('app.is_platform_admin', true) = 'on'"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE device_member_sessions (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            store_id        UUID NOT NULL,
            installation_id UUID NOT NULL,
            member_id       UUID NOT NULL,
            first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_device_member_sessions UNIQUE (store_id, installation_id, member_id),
            CONSTRAINT fk_device_member_sessions_member FOREIGN KEY (store_id, member_id)
                REFERENCES store_members(store_id, id)
        );
    """)
    op.execute("ALTER TABLE device_member_sessions ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE device_member_sessions FORCE ROW LEVEL SECURITY;")
    op.execute(f"""
        CREATE POLICY rls_device_member_sessions_tenant_isolation ON device_member_sessions
            USING ({_RLS_USING})
            WITH CHECK ({_RLS_USING});
    """)
    op.execute(f"""
        CREATE POLICY rls_device_member_sessions_platform_admin_read ON device_member_sessions
            FOR SELECT USING ({_ADMIN});
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION delete_member_device_sessions()
        RETURNS TRIGGER AS $$
        BEGIN
            DELETE FROM device_member_sessions
            WHERE store_id = OLD.store_id AND member_id = OLD.id;
            RETURN OLD;
        END;
        $$ language 'plpgsql';
    """)
    op.execute("""
        CREATE TRIGGER trg_store_members_delete_device_sessions
            BEFORE DELETE ON store_members
            FOR EACH ROW EXECUTE FUNCTION delete_member_device_sessions();
    """)
    op.execute("SET LOCAL row_security = off;")
    op.execute("""
        INSERT INTO device_member_sessions (store_id, installation_id, member_id, first_seen_at)
        SELECT l.store_id, d.installation_id, l.actor_member_id, min(l.recorded_at)
        FROM store_activity_log l
        JOIN store_devices d ON d.id = l.device_id AND d.store_id = l.store_id
        WHERE l.event_type IN ('member_activated', 'owner_pin_initialized', 'pin_changed')
          AND l.actor_member_id IS NOT NULL
        GROUP BY l.store_id, d.installation_id, l.actor_member_id
        ON CONFLICT DO NOTHING;
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_store_members_delete_device_sessions ON store_members;")
    op.execute("DROP FUNCTION delete_member_device_sessions();")
    op.execute("DROP TABLE device_member_sessions;")
