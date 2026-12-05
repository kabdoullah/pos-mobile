"""Accès aux données de l'attribution (phase 6).

Lit store_members et store_devices en SQL paramétré (sans importer leurs
modèles), écrit device_checkpoints. Toutes ces tables sont sous RLS : la
session porte déjà le contexte de la boutique (get_tenant_db).
"""

from uuid import UUID

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession


class AttributionRepository:
    """Requêtes de l'attribution des opérations et des points de contrôle."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def active_member_count(self) -> int:
        """Nombre de membres actifs de la boutique du contexte."""
        count: int = (
            await self.db.execute(text("SELECT count(*) FROM store_members WHERE is_active"))
        ).scalar_one()
        return count

    async def author_context(
        self, member_id: UUID, device_id: UUID, token_device_id: UUID
    ) -> Row[tuple[bool, str | None, bool | None]]:
        """(même installation ?, rôle, actif) de l'auteur annoncé.

        Même installation : `device_id` est l'appareil du jeton ou un autre
        enregistrement de la même installation (réenrôlement). Rôle et actif
        valent NULL si le membre n'est pas dans la boutique (RLS).
        """
        return (
            await self.db.execute(
                text(
                    "SELECT coalesce(("
                    "  SELECT d.installation_id = t.installation_id "
                    "  FROM store_devices d, store_devices t "
                    "  WHERE d.id = :did AND t.id = :tid), false), "
                    "m.role::text, m.is_active "
                    "FROM (SELECT 1) AS one LEFT JOIN store_members m ON m.id = :mid"
                ),
                {"did": device_id, "tid": token_device_id, "mid": member_id},
            )
        ).one()

    async def raise_seq_head(self, device_id: UUID, seq_head: int) -> int:
        """last_seq_head = max(actuel, seq_head) ; renvoie la nouvelle valeur."""
        head: int = (
            await self.db.execute(
                text(
                    "UPDATE store_devices SET last_seq_head = GREATEST(last_seq_head, :h) "
                    "WHERE id = :did RETURNING last_seq_head"
                ),
                {"h": seq_head, "did": device_id},
            )
        ).scalar_one()
        return head

    async def last_checkpoint(self, device_id: UUID) -> Row[tuple[int, int]] | None:
        """(seq_head, roster_version) du dernier point de contrôle de l'appareil."""
        return (
            await self.db.execute(
                text(
                    "SELECT seq_head, roster_version FROM device_checkpoints "
                    "WHERE device_id = :did ORDER BY recorded_at DESC, id DESC LIMIT 1"
                ),
                {"did": device_id},
            )
        ).one_or_none()

    async def add_checkpoint(
        self, store_id: UUID, device_id: UUID, seq_head: int, roster_version: int
    ) -> None:
        """Point de contrôle à l'heure du serveur."""
        await self.db.execute(
            text(
                "INSERT INTO device_checkpoints (store_id, device_id, seq_head, roster_version) "
                "VALUES (:sid, :did, :h, :r)"
            ),
            {"sid": store_id, "did": device_id, "h": seq_head, "r": roster_version},
        )
