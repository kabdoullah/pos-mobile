"""add subscriptions.

Revision ID: b5d8e2f4a6c1
Revises: a7c3e9f1b2d4
Create Date: 2026-11-26

Abonnements avec paiement Wave manuel (ADR-0017) :
- payment_requests : table tenant (RLS). Une seule demande `pending` par
  boutique ; une référence Wave ne sert qu'une fois (hors demandes rejetées),
  toutes boutiques confondues. Le justificatif est stocké en base (WebP).
- subscriptions : table tenant, IMMUABLE (historique des périodes). Le
  commerçant n'a qu'une politique SELECT : seul l'admin (flag
  app.is_platform_admin) peut INSERT. payment_request_id unique : une demande
  n'active jamais deux périodes.
- subscription_settings : ligne unique plateforme (numéro et nom Wave), lue par
  tous, modifiée par l'admin seul (RLS).
- Politiques admin : lecture et mise à jour de payment_requests, lecture et
  insertion de subscriptions.
- admin_audit_log accepte payment_approved, payment_rejected,
  subscription_settings_updated.

Suppression de compte (ADR-0011) : les clés étrangères vers stores sont en
ON DELETE CASCADE ; l'immuabilité de subscriptions laisse passer le DELETE de la
boutique en cours de purge (prevent_sale_returns_modification).

Schéma uniquement : aucune donnée existante n'est modifiée (toutes les
boutiques restent sur la formule gratuite Découverte).

Downgrade : refusé s'il existe des demandes de paiement (pièces comptables).

ATTENTION : SQL raw (RLS, triggers, index partiels) non détecté par autogenerate.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
revision: str = "b5d8e2f4a6c1"
down_revision: str | None = "a7c3e9f1b2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RLS_USING = "store_id = NULLIF(current_setting('app.current_store_id', true), '')::uuid"
_ADMIN = "current_setting('app.is_platform_admin', true) = 'on'"

_OLD_ACTIONS = (
    "action IN ('login', 'store_suspended', 'store_reactivated', 'user_password_reset_link')"
)
_NEW_ACTIONS = (
    "action IN ('login', 'store_suspended', 'store_reactivated', 'user_password_reset_link', "
    "'payment_approved', 'payment_rejected', 'subscription_settings_updated')"
)


def _timestamps() -> list[sa.Column]:  # type: ignore[type-arg]
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    ]


def upgrade() -> None:
    # ============================================================
    # payment_requests
    # ============================================================
    op.create_table(
        "payment_requests",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("store_id", UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", UUID(as_uuid=True), nullable=True),
        sa.Column("plan", sa.String(20), nullable=False),
        sa.Column("amount_fcfa", sa.Integer, nullable=False),
        sa.Column("sender_phone", sa.String(20), nullable=False),
        sa.Column("wave_reference", sa.String(64), nullable=True),
        sa.Column("paid_on", sa.Date, nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="pending"),
        sa.Column("rejection_reason", sa.String(500), nullable=True),
        sa.Column("reviewed_by_admin_id", UUID(as_uuid=True), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("proof_content", sa.LargeBinary, nullable=True),
        sa.Column("proof_content_type", sa.String(30), nullable=True),
        sa.Column("proof_sha256", sa.String(64), nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["store_id"], ["stores.id"], name="fk_payment_requests_store", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by_admin_id"],
            ["platform_admins.id"],
            name="fk_payment_requests_admin",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint("plan IN ('starter', 'business')", name="chk_payment_requests_plan"),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')", name="chk_payment_requests_status"
        ),
        sa.CheckConstraint("amount_fcfa > 0", name="chk_payment_requests_amount_positive"),
        sa.CheckConstraint(
            "(status = 'rejected') = (rejection_reason IS NOT NULL)",
            name="chk_payment_requests_rejection_reason",
        ),
        sa.CheckConstraint(
            "(status = 'pending') = (reviewed_at IS NULL)",
            name="chk_payment_requests_reviewed",
        ),
    )
    op.create_index("idx_payment_requests_store_id", "payment_requests", ["store_id"])
    op.create_index(
        "idx_payment_requests_status_created", "payment_requests", ["status", "created_at"]
    )
    op.execute("""
        CREATE UNIQUE INDEX uq_payment_requests_one_pending
            ON payment_requests (store_id) WHERE status = 'pending';
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_payment_requests_wave_reference
            ON payment_requests (lower(wave_reference))
            WHERE wave_reference IS NOT NULL AND status <> 'rejected';
    """)
    op.execute("""
        CREATE TRIGGER trg_payment_requests_updated_at
            BEFORE UPDATE ON payment_requests
            FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
    """)
    op.execute("ALTER TABLE payment_requests ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE payment_requests FORCE ROW LEVEL SECURITY;")
    op.execute(f"""
        CREATE POLICY rls_payment_requests_tenant_isolation ON payment_requests
            USING ({_RLS_USING}) WITH CHECK ({_RLS_USING});
    """)
    op.execute(f"""
        CREATE POLICY rls_payment_requests_platform_admin_read ON payment_requests
            FOR SELECT USING ({_ADMIN});
    """)
    op.execute(f"""
        CREATE POLICY rls_payment_requests_platform_admin_update ON payment_requests
            FOR UPDATE USING ({_ADMIN}) WITH CHECK ({_ADMIN});
    """)

    # ============================================================
    # subscriptions (immuable)
    # ============================================================
    op.create_table(
        "subscriptions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("store_id", UUID(as_uuid=True), nullable=False),
        sa.Column("plan", sa.String(20), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payment_request_id", UUID(as_uuid=True), nullable=False),
        sa.Column("activated_by_admin_id", UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["store_id"], ["stores.id"], name="fk_subscriptions_store", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["payment_request_id"],
            ["payment_requests.id"],
            name="fk_subscriptions_request",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["activated_by_admin_id"],
            ["platform_admins.id"],
            name="fk_subscriptions_admin",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("payment_request_id", name="uq_subscriptions_payment_request"),
        sa.CheckConstraint("plan IN ('starter', 'business')", name="chk_subscriptions_plan"),
        sa.CheckConstraint("expires_at > starts_at", name="chk_subscriptions_period"),
    )
    op.create_index("idx_subscriptions_store_period", "subscriptions", ["store_id", "expires_at"])
    # UPDATE toujours refusé ; DELETE seulement pendant la purge de la boutique.
    for operation in ("update", "delete"):
        op.execute(f"""
            CREATE TRIGGER trg_subscriptions_immutable_{operation}
                BEFORE {operation.upper()} ON subscriptions
                FOR EACH ROW EXECUTE FUNCTION prevent_sale_returns_modification();
        """)
    op.execute("ALTER TABLE subscriptions ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE subscriptions FORCE ROW LEVEL SECURITY;")
    # Le commerçant lit ses périodes, il n'en crée jamais.
    op.execute(f"""
        CREATE POLICY rls_subscriptions_tenant_read ON subscriptions
            FOR SELECT USING ({_RLS_USING});
    """)
    op.execute(f"""
        CREATE POLICY rls_subscriptions_platform_admin_read ON subscriptions
            FOR SELECT USING ({_ADMIN});
    """)
    op.execute(f"""
        CREATE POLICY rls_subscriptions_platform_admin_insert ON subscriptions
            FOR INSERT WITH CHECK ({_ADMIN});
    """)

    # ============================================================
    # subscription_settings (ligne unique plateforme)
    # ============================================================
    op.create_table(
        "subscription_settings",
        sa.Column("id", sa.SmallInteger, primary_key=True),
        sa.Column("wave_receiver_phone", sa.String(20), nullable=True),
        sa.Column("wave_receiver_name", sa.String(100), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("id = 1", name="chk_subscription_settings_single_row"),
    )
    op.execute("INSERT INTO subscription_settings (id) VALUES (1);")
    op.execute("""
        CREATE TRIGGER trg_subscription_settings_updated_at
            BEFORE UPDATE ON subscription_settings
            FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
    """)
    op.execute("ALTER TABLE subscription_settings ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE subscription_settings FORCE ROW LEVEL SECURITY;")
    op.execute("""
        CREATE POLICY rls_subscription_settings_read ON subscription_settings
            FOR SELECT USING (true);
    """)
    op.execute(f"""
        CREATE POLICY rls_subscription_settings_platform_admin_update ON subscription_settings
            FOR UPDATE USING ({_ADMIN}) WITH CHECK ({_ADMIN});
    """)

    # ============================================================
    # Journal admin
    # ============================================================
    op.drop_constraint("chk_admin_audit_log_action", "admin_audit_log", type_="check")
    op.create_check_constraint("chk_admin_audit_log_action", "admin_audit_log", _NEW_ACTIONS)


def downgrade() -> None:
    op.execute("SET LOCAL row_security = off;")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM payment_requests) THEN
                RAISE EXCEPTION 'Downgrade refusé : des demandes de paiement existent (ADR-0017).';
            END IF;
        END $$;
    """)
    op.execute("ALTER TABLE admin_audit_log DISABLE TRIGGER trg_admin_audit_log_immutable;")
    op.execute(
        "DELETE FROM admin_audit_log WHERE action IN "
        "('payment_approved', 'payment_rejected', 'subscription_settings_updated');"
    )
    op.execute("ALTER TABLE admin_audit_log ENABLE TRIGGER trg_admin_audit_log_immutable;")
    op.drop_constraint("chk_admin_audit_log_action", "admin_audit_log", type_="check")
    op.create_check_constraint("chk_admin_audit_log_action", "admin_audit_log", _OLD_ACTIONS)

    op.drop_table("subscription_settings")
    op.drop_table("subscriptions")
    op.drop_table("payment_requests")
