"""store_members : PIN, code d'activation, barème.

Revision ID: 77454967b426
Revises: 026b9d9a9391
Create Date: 2026-12-04

Phase 4 de Ma Caisse Business (ADR-0020). Colonnes ajoutées à store_members,
toutes vides ou à leur valeur par défaut : aucune donnée existante modifiée.

- pin_hash : Argon2id(HMAC-SHA256(PIN_PEPPER, member_id ‖ PIN)) ; NULL = à définir ;
- credential_version : +1 à chaque PIN défini ou réinitialisé ;
- activated_at : premier PIN défini ;
- pin_failed_count, pin_locked_until : barème progressif (persistant) ;
- activation_code_hash, activation_expires_at, activation_failed_count : code
  d'activation à usage unique (TD-1).

Downgrade : refusé si un PIN ou un code d'activation existe (les membres
perdraient leur PIN) ; sinon les colonnes sont retirées.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "77454967b426"
down_revision: str | None = "026b9d9a9391"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    "pin_hash",
    "credential_version",
    "activated_at",
    "pin_failed_count",
    "pin_locked_until",
    "activation_code_hash",
    "activation_expires_at",
    "activation_failed_count",
)


def upgrade() -> None:
    op.execute("""
        ALTER TABLE store_members
            ADD COLUMN pin_hash TEXT NULL,
            ADD COLUMN credential_version INTEGER NOT NULL DEFAULT 1,
            ADD COLUMN activated_at TIMESTAMPTZ NULL,
            ADD COLUMN pin_failed_count SMALLINT NOT NULL DEFAULT 0,
            ADD COLUMN pin_locked_until TIMESTAMPTZ NULL,
            ADD COLUMN activation_code_hash CHAR(64) NULL,
            ADD COLUMN activation_expires_at TIMESTAMPTZ NULL,
            ADD COLUMN activation_failed_count SMALLINT NOT NULL DEFAULT 0,
            ADD CONSTRAINT ck_store_members_pin_failed CHECK (pin_failed_count >= 0),
            ADD CONSTRAINT ck_store_members_activation_failed
                CHECK (activation_failed_count >= 0),
            ADD CONSTRAINT ck_store_members_activation CHECK (
                (activation_code_hash IS NULL) = (activation_expires_at IS NULL));
    """)


def downgrade() -> None:
    op.execute("SET LOCAL row_security = off;")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM store_members
                       WHERE pin_hash IS NOT NULL OR activation_code_hash IS NOT NULL) THEN
                RAISE EXCEPTION 'Downgrade refusé : des PIN sont définis (ADR-0020).';
            END IF;
        END $$;
    """)
    op.execute(
        "ALTER TABLE store_members "
        "DROP CONSTRAINT ck_store_members_activation, "
        "DROP CONSTRAINT ck_store_members_activation_failed, "
        "DROP CONSTRAINT ck_store_members_pin_failed, "
        + ", ".join(f"DROP COLUMN {c}" for c in _COLUMNS)
        + ";"
    )
