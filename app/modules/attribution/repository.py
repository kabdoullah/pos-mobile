"""Accès aux données de l'attribution (phase 6).

Lit store_members et store_devices en SQL paramétré (sans importer leurs
modèles), écrit device_checkpoints. Toutes ces tables sont sous RLS : la
session porte déjà le contexte de la boutique (get_tenant_db).
"""

from datetime import datetime
from typing import Any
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
    ) -> Row[Any] | None:
        """Auteur annoncé et appareil de l'opération, vus dans la boutique du contexte.

        None si l'appareil de l'opération n'est ni celui du jeton ni un autre
        enregistrement de la même installation. Sinon : installation, révocation
        et propriétaire de l'appareil ; rôle, statut et désactivation du membre
        (NULL s'il n'est pas dans la boutique, RLS) ; session en ligne déjà vue.
        """
        return (
            await self.db.execute(
                text(
                    "SELECT d.installation_id, d.revoked_at, d.enrolled_by_member_id, "
                    "m.id AS member_id, m.role::text AS role, m.is_active, m.disabled_at, "
                    "m.disabled_roster_version, "
                    "EXISTS (SELECT 1 FROM device_member_sessions s "
                    "        WHERE s.installation_id = d.installation_id "
                    "          AND s.member_id = :mid) AS seen "
                    "FROM store_devices d "
                    "JOIN store_devices t ON t.id = :tid AND t.installation_id = d.installation_id "
                    "LEFT JOIN store_members m ON m.id = :mid "
                    "WHERE d.id = :did"
                ),
                {"did": device_id, "tid": token_device_id, "mid": member_id},
            )
        ).one_or_none()

    async def seq_head_before(self, device_id: UUID, before: datetime) -> int:
        """h0 : plus grande séquence annoncée par l'appareil avant `before` (0 sinon)."""
        head: int = (
            await self.db.execute(
                text(
                    "SELECT coalesce(max(seq_head), 0) FROM device_checkpoints "
                    "WHERE device_id = :did AND recorded_at < :before"
                ),
                {"did": device_id, "before": before},
            )
        ).scalar_one()
        return head

    async def first_seq_head_knowing_roster(self, device_id: UUID, roster: int) -> int | None:
        """h1 d'une désactivation : séquence du premier contact avec roster_version ≥ `roster`."""
        head: int | None = (
            await self.db.execute(
                text(
                    "SELECT seq_head FROM device_checkpoints "
                    "WHERE device_id = :did AND roster_version >= :r "
                    "ORDER BY recorded_at, seq_head LIMIT 1"
                ),
                {"did": device_id, "r": roster},
            )
        ).scalar_one_or_none()
        return head

    async def first_seq_head_knowing_revocation(self, device_id: UUID) -> int | None:
        """h1 d'une révocation : séquence du premier point `revocation_seen`."""
        head: int | None = (
            await self.db.execute(
                text(
                    "SELECT seq_head FROM device_checkpoints "
                    "WHERE device_id = :did AND kind = 'revocation_seen' "
                    "ORDER BY recorded_at, seq_head LIMIT 1"
                ),
                {"did": device_id},
            )
        ).scalar_one_or_none()
        return head

    async def add_member_session(self, store_id: UUID, device_id: UUID, member_id: UUID) -> None:
        """Le membre a ouvert une session en ligne sur l'installation de `device_id`."""
        await self.db.execute(
            text(
                "INSERT INTO device_member_sessions (store_id, installation_id, member_id) "
                "SELECT :sid, d.installation_id, :mid FROM store_devices d WHERE d.id = :did "
                "ON CONFLICT DO NOTHING"
            ),
            {"sid": store_id, "did": device_id, "mid": member_id},
        )

    async def has_revocation_seen(self, device_id: UUID) -> bool:
        """Un point `revocation_seen` existe déjà pour cet appareil."""
        found: bool = (
            await self.db.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM device_checkpoints "
                    "WHERE device_id = :did AND kind = 'revocation_seen')"
                ),
                {"did": device_id},
            )
        ).scalar_one()
        return found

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
        self,
        store_id: UUID,
        device_id: UUID,
        seq_head: int,
        roster_version: int,
        kind: str = "contact",
    ) -> None:
        """Point de contrôle à l'heure du serveur."""
        await self.db.execute(
            text(
                "INSERT INTO device_checkpoints "
                "(store_id, device_id, seq_head, roster_version, kind) "
                "VALUES (:sid, :did, :h, :r, :k)"
            ),
            {"sid": store_id, "did": device_id, "h": seq_head, "r": roster_version, "k": kind},
        )

    async def to_review(self, limit: int, before: tuple[datetime, UUID] | None) -> list[Row[Any]]:
        """Opérations en fenêtre hors ligne, de la plus récemment reçue à la plus ancienne.

        Lecture des tables d'opérations en SQL (sans leurs modèles). Clé de tri :
        heure SERVEUR de réception, puis id.
        """
        union = (
            "SELECT 'sale' AS kind, id, performed_by_member_id AS member_id, device_id, "
            "  device_seq, created_at, total_amount AS amount, synced_at AS received_at "
            "  FROM sales WHERE attribution_status = 'offline_window' "
            "UNION ALL "
            "SELECT 'return', id, performed_by_member_id, device_id, device_seq, created_at, "
            "  refund_amount, synced_at FROM sale_returns "
            "  WHERE attribution_status = 'offline_window' "
            "UNION ALL "
            "SELECT 'cash_movement', id, performed_by_member_id, device_id, device_seq, "
            "  created_at, amount, synced_at FROM cash_movements "
            "  WHERE attribution_status = 'offline_window' "
            "UNION ALL "
            "SELECT 'cash_open', id, opened_by_member_id, store_device_id, open_device_seq, "
            "  opened_at, opening_amount, created_at FROM cash_sessions "
            "  WHERE attribution_status = 'offline_window' "
            "UNION ALL "
            "SELECT 'cash_close', id, closed_by_member_id, store_device_id, close_device_seq, "
            "  closed_at, counted_amount, closure_recorded_at FROM cash_sessions "
            "  WHERE close_attribution_status = 'offline_window'"
        )
        where = "WHERE (received_at, id) < (:at, :id) " if before is not None else ""
        params: dict[str, Any] = {"limit": limit}
        if before is not None:
            params["at"], params["id"] = before
        return list(
            (
                await self.db.execute(
                    text(
                        f"SELECT * FROM ({union}) AS ops {where}"  # noqa: S608 (texte fixe)
                        "ORDER BY received_at DESC, id DESC LIMIT :limit"
                    ),
                    params,
                )
            ).all()
        )
