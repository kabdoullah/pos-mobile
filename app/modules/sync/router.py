"""Routes du module sync."""

from datetime import datetime

from fastapi import APIRouter, Depends, Query, Response, status

from app.core.db import TenantDbSession
from app.core.dependencies import CurrentActor, CurrentStoreId, CurrentUserId, permission
from app.core.exceptions import ValidationError
from app.core.permissions import Permission
from app.modules.activity.schemas import ActivityBatchSyncRequest, ActivityBatchSyncResponse
from app.modules.attribution.dependencies import SeqHeader, record_device_contact
from app.modules.members.dependencies import reconcile_store_plan
from app.modules.members.service import MemberService
from app.modules.sync.schemas import (
    CategorySyncRequest,
    CategorySyncResponse,
    ProductSyncRequest,
    ProductSyncResponse,
    ReturnsBatchSyncRequest,
    ReturnsBatchSyncResponse,
    SalesBatchSyncRequest,
    SalesBatchSyncResponse,
    SyncChangesResponse,
)
from app.modules.sync.service import SyncService

# Chaque appel de synchro est un contact de l'appareil (§9.3) : X-Min-Next-Seq.
# Formule réconciliée avant tout classement d'opération (§9.8), puis contact (§9.3).
router = APIRouter(dependencies=[Depends(reconcile_store_plan), Depends(record_device_contact)])


@router.post(
    "/sales",
    response_model=SalesBatchSyncResponse,
    status_code=status.HTTP_200_OK,
    summary="Push de ventes en mode best-effort, idempotent par UUID",
    dependencies=[permission(Permission.SALES_CREATE)],
)
async def sync_sales_batch(
    payload: SalesBatchSyncRequest,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    user_id: CurrentUserId,
    actor: CurrentActor,
) -> SalesBatchSyncResponse:
    """Push de ventes en mode best-effort, idempotent par UUID.

    Insère un lot de ventes (max 50). Une vente déjà présente (même UUID) retourne
    `already_exists` sans erreur. Les échecs sont isolés par SAVEPOINT : une vente
    invalide n'annule pas les autres. Un auteur refusé est `rejected` avec un
    `error_code` (`device_mismatch`, `member_not_in_store`, `member_disabled`,
    `permission_denied`) et ne doit pas être renvoyé. Retourne 200, ou 426
    `UPGRADE_REQUIRED` si une vente n'a pas d'auteur dans une boutique à
    plusieurs membres.
    """
    return await SyncService(db).sync_sales_batch(store_id, payload, user_id, actor=actor)


@router.post(
    "/returns",
    response_model=ReturnsBatchSyncResponse,
    status_code=status.HTTP_200_OK,
    summary="Push de retours clients en mode best-effort, idempotent par UUID",
    # `returns.create` est exigé de l'expéditeur ET de l'auteur de chaque retour :
    # l'enveloppe est déclarée par l'app, elle n'élargit jamais les droits.
    dependencies=[permission(Permission.RETURNS_CREATE)],
)
async def sync_returns_batch(
    payload: ReturnsBatchSyncRequest,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    user_id: CurrentUserId,
    actor: CurrentActor,
) -> ReturnsBatchSyncResponse:
    """Push de retours clients (ADR-0010), à envoyer après les ventes.

    Insère un lot de retours (max 50). Un retour déjà présent (même UUID) retourne
    `already_exists`. La vente est verrouillée : deux retours concurrents d'une
    même vente ne peuvent pas dépasser la quantité vendue. Un refus métier est
    `rejected` avec un `error_code` (`sale_not_found`, `item_not_in_sale`,
    `quantity_exceeded`, `amount_mismatch`, ou un refus d'auteur comme pour les
    ventes) et ne doit pas être renvoyé. Retourne 200, ou 426 `UPGRADE_REQUIRED`.
    """
    return await SyncService(db).sync_returns_batch(store_id, payload, user_id, actor=actor)


@router.post(
    "/activity",
    response_model=ActivityBatchSyncResponse,
    status_code=status.HTTP_200_OK,
    summary="Push des événements de l'appareil (changement d'opérateur, PIN bloqué, passation)",
    # Tout membre peut produire ces événements ; chaque événement porte son auteur,
    # contrôlé comme une opération (appareil, appartenance, session vue, §9.4).
    dependencies=[permission(Permission.STORE_VIEW)],
)
async def sync_activity_batch(
    payload: ActivityBatchSyncRequest,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    actor: CurrentActor,
) -> ActivityBatchSyncResponse:
    """Événements mis en file par l'app (phase 9) : `operator_switched`,
    `pin_locked`, `cash_handover_skipped`. Lot de 50 au plus, idempotent par
    UUID (`already_exists`). Un refus est `rejected` avec un `error_code`
    (refus d'auteur comme pour les ventes, `member_not_in_store`,
    `cash_session_not_found`) et ne doit pas être renvoyé ; `failed` est
    réessayable. `details` n'accepte que les champs prévus (422 sinon).
    """
    return await SyncService(db).sync_activity_batch(store_id, payload, actor=actor)


@router.put(
    "/products",
    response_model=ProductSyncResponse,
    responses={
        status.HTTP_200_OK: {"description": "updated / no_change / deleted"},
        status.HTTP_201_CREATED: {"description": "created — produit inexistant côté serveur"},
        status.HTTP_409_CONFLICT: {
            "description": "conflict — état serveur plus récent, server_state retourné"
        },
    },
    summary="Synchroniser l'état d'un produit (upsert last-write-wins)",
    dependencies=[permission(Permission.CATALOG_EDIT)],
)
async def sync_product(
    payload: ProductSyncRequest,
    response: Response,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    user_id: CurrentUserId,
) -> ProductSyncResponse:
    """Applique l'état produit du client selon la règle last-write-wins.

    - **201** : produit créé (UUID inconnu du serveur)
    - **200** : mis à jour, supprimé (soft-delete), ou aucun changement nécessaire
    - **409** : conflit — le serveur a un état plus récent ; `server_state` contient
      l'état serveur actuel pour que le client puisse fusionner manuellement
    """
    result, http_status = await SyncService(db).sync_product_state(store_id, payload, user_id)
    response.status_code = http_status
    return result


@router.put(
    "/categories",
    response_model=CategorySyncResponse,
    responses={
        status.HTTP_200_OK: {"description": "updated / no_change / deleted"},
        status.HTTP_201_CREATED: {"description": "created — catégorie inconnue du serveur"},
        status.HTTP_409_CONFLICT: {
            "description": "conflict — état serveur plus récent ou nom déjà pris"
        },
    },
    summary="Synchroniser l'état d'une catégorie (upsert last-write-wins)",
    dependencies=[permission(Permission.CATALOG_EDIT)],
)
async def sync_category(
    payload: CategorySyncRequest,
    response: Response,
    db: TenantDbSession,
    store_id: CurrentStoreId,
) -> CategorySyncResponse:
    """Applique l'état catégorie du client (ADR-0008).

    À envoyer avant les produits : un produit qui référence une catégorie
    inconnue du serveur est refusé en 422.
    """
    result, http_status = await SyncService(db).sync_category_state(store_id, payload)
    response.status_code = http_status
    return result


@router.get(
    "/changes",
    response_model=SyncChangesResponse,
    summary="Pull des changements depuis une date (sync initiale ou incrémentale)",
    dependencies=[permission(Permission.CATALOG_VIEW)],
)
async def get_changes(
    db: TenantDbSession,
    store_id: CurrentStoreId,
    since: datetime | None = Query(None),
    cursor: str | None = Query(None),
    limit: int = Query(200, ge=1, le=500),
    x_roster_version: SeqHeader = None,
) -> SyncChangesResponse:
    """Retourne catégories, produits, ventes et retours modifiés depuis `since`.

    Première page (sans `cursor`) : `roster`, membres changés depuis
    `X-Roster-Version` (tous sans l'en-tête).

    - `since` absent : retourne l'intégralité de l'historique (sync initiale)
    - `since` présent : doit être timezone-aware (ISO 8601 avec offset, ex. `2024-01-01T00:00:00Z`)
    - Paginer via `next_cursor` jusqu'à `has_more=False`
    - Produits triés par `updated_at ASC`, ventes et retours par `synced_at ASC`
    """
    if since is not None and since.tzinfo is None:
        raise ValidationError("since must be timezone-aware")
    changes = await SyncService(db).get_changes(
        store_id=store_id, since=since, cursor=cursor, limit=limit
    )
    if cursor is None:
        changes.roster = await MemberService(db).roster_delta(store_id, x_roster_version)
    return changes
