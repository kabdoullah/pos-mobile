"""Routes du module catalog."""

from typing import Annotated, Literal
from uuid import UUID

import structlog
from fastapi import APIRouter, Header, Query, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import TenantDbSession
from app.core.dependencies import CurrentStoreId, CurrentUserId, permission
from app.core.exceptions import AppError
from app.core.images import MAX_UPLOAD_BYTES, image_response
from app.core.pagination import CursorPage
from app.core.permissions import Permission
from app.modules.catalog.bulk_import import (
    build_csv_template,
    build_xlsx_template,
    parse_bulk_import_file,
)
from app.modules.catalog.schemas import (
    CategoryCreate,
    CategoryResponse,
    CategoryUpdate,
    ProductBulkCreateRequest,
    ProductBulkCreateResponse,
    ProductBulkItemResult,
    ProductCreate,
    ProductResponse,
    ProductUpdate,
)
from app.modules.catalog.service import CategoryService, ProductService
from app.modules.inventory.service import InventoryService

router = APIRouter()
categories_router = APIRouter()
logger = structlog.get_logger()


async def _create_bulk_item(
    db: AsyncSession, store_id: UUID, user_id: UUID, index: int, item: ProductCreate
) -> ProductBulkItemResult:
    """Crée un produit dans son propre SAVEPOINT ; ne relance jamais.

    Réutilisé par l'import JSON (`POST /bulk`) et l'import fichier (`POST /bulk/file`).
    """
    try:
        async with db.begin_nested():
            product = await ProductService(db).create_product(store_id, item)
            if item.current_stock is not None:
                await InventoryService(db).record_catalog_update(
                    store_id, product.id, item.current_stock, user_id
                )
        return ProductBulkItemResult(
            index=index, status="created", product=ProductResponse.model_validate(product)
        )
    except AppError as exc:
        return ProductBulkItemResult(
            index=index, status="failed", error=exc.message, field=exc.field
        )
    except Exception as exc:
        logger.warning("bulk_product_import_item_failed", index=index, error=str(exc))
        return ProductBulkItemResult(index=index, status="failed", error=str(exc))


def _build_bulk_response(results: list[ProductBulkItemResult]) -> ProductBulkCreateResponse:
    created_count = sum(1 for r in results if r.status == "created")
    return ProductBulkCreateResponse(
        processed=len(results),
        created_count=created_count,
        failed_count=len(results) - created_count,
        results=results,
    )


@router.get(
    "",
    response_model=CursorPage[ProductResponse],
    summary="Lister les produits",
    dependencies=[permission(Permission.CATALOG_VIEW)],
)
async def list_products(
    db: TenantDbSession,
    store_id: CurrentStoreId,
    cursor: str | None = Query(None),
    limit: int = Query(50, ge=1, le=100),
    search: str | None = Query(None),
    low_stock_only: bool = Query(
        False, description="Ne retourner que les produits sous leur seuil de réapprovisionnement"
    ),
) -> CursorPage[ProductResponse]:
    """Liste paginée des produits actifs de la boutique."""
    return await ProductService(db).list_products(
        store_id=store_id,
        cursor=cursor,
        limit=limit,
        search=search,
        low_stock_only=low_stock_only,
    )


@router.post(
    "",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Créer un produit",
    dependencies=[permission(Permission.CATALOG_EDIT)],
)
async def create_product(
    payload: ProductCreate,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    user_id: CurrentUserId,
) -> ProductResponse:
    """Crée un nouveau produit dans le catalogue. 409 si le barcode est déjà utilisé."""
    product = await ProductService(db).create_product(store_id, payload)
    if payload.current_stock is not None:
        await InventoryService(db).record_catalog_update(
            store_id, product.id, payload.current_stock, user_id
        )
    return ProductResponse.model_validate(product)


@router.post(
    "/bulk",
    response_model=ProductBulkCreateResponse,
    status_code=status.HTTP_200_OK,
    summary="Import en masse de produits (migration depuis un système existant)",
    dependencies=[permission(Permission.CATALOG_EDIT)],
)
async def create_products_bulk(
    payload: ProductBulkCreateRequest,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    user_id: CurrentUserId,
) -> ProductBulkCreateResponse:
    """Crée plusieurs produits en une fois, en best-effort ligne par ligne.

    Chaque item est traité dans son propre SAVEPOINT : une ligne en échec (barcode
    déjà pris, erreur inattendue) n'annule pas les autres. Toujours 200 ; le détail
    succès/échec est dans `results`. Un stock initial génère un mouvement tracé
    dans stock_movements, comme pour POST /products.
    """
    results = [
        await _create_bulk_item(db, store_id, user_id, index, item)
        for index, item in enumerate(payload.items)
    ]
    return _build_bulk_response(results)


@router.post(
    "/bulk/file",
    response_model=ProductBulkCreateResponse,
    status_code=status.HTTP_200_OK,
    summary="Import en masse de produits depuis un fichier CSV/Excel",
    dependencies=[permission(Permission.CATALOG_EDIT)],
)
async def create_products_bulk_from_file(
    file: UploadFile,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    user_id: CurrentUserId,
) -> ProductBulkCreateResponse:
    """Crée plusieurs produits à partir d'un fichier CSV ou Excel (.xlsx) exporté d'un
    système tiers. Détection automatique du séparateur CSV (`,`/`;`) et du format
    décimal (`.`/`,`) — courant sur les exports Excel en locale française.

    Tolérance ligne par ligne, y compris pour les erreurs de format : une ligne
    invalide est marquée `failed` sans annuler les autres. Voir aussi
    `GET /products/bulk/template` pour le format attendu.
    """
    content = await file.read()
    parsed_rows = parse_bulk_import_file(file.filename or "", content)

    results: list[ProductBulkItemResult] = []
    for index, product, error in parsed_rows:
        if product is None:
            results.append(ProductBulkItemResult(index=index, status="failed", error=error))
        else:
            results.append(await _create_bulk_item(db, store_id, user_id, index, product))

    return _build_bulk_response(results)


@router.get(
    "/bulk/template",
    summary="Télécharger un modèle de fichier pour l'import en masse",
    dependencies=[permission(Permission.CATALOG_EDIT)],
)
async def download_bulk_import_template(
    _store_id: CurrentStoreId,
    format: Literal["csv", "xlsx"] = Query("csv"),
) -> Response:
    """Modèle vierge (en-têtes + 2 lignes d'exemple) au format attendu par
    `POST /products/bulk/file` : name, barcode, purchase_price, selling_price,
    current_stock, min_stock.
    """
    if format == "xlsx":
        content = build_xlsx_template()
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = "template-import-produits.xlsx"
    else:
        content = build_csv_template()
        media_type = "text/csv"
        filename = "template-import-produits.csv"

    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/by-barcode/{barcode}",
    response_model=ProductResponse,
    summary="Chercher par code-barres",
    dependencies=[permission(Permission.CATALOG_VIEW)],
)
async def get_product_by_barcode(
    barcode: str,
    db: TenantDbSession,
    store_id: CurrentStoreId,
) -> ProductResponse:
    """Retourne un produit par son code-barres. Utilisé lors du scan mobile."""
    product = await ProductService(db).get_by_barcode(barcode, store_id)
    return ProductResponse.model_validate(product)


@router.get(
    "/{product_id}",
    response_model=ProductResponse,
    summary="Récupérer un produit",
    dependencies=[permission(Permission.CATALOG_VIEW)],
)
async def get_product(
    product_id: UUID,
    db: TenantDbSession,
    store_id: CurrentStoreId,
) -> ProductResponse:
    """Retourne un produit par son id."""
    product = await ProductService(db).get_by_id(product_id, store_id)
    return ProductResponse.model_validate(product)


@router.patch(
    "/{product_id}",
    response_model=ProductResponse,
    summary="Mettre à jour un produit",
    dependencies=[permission(Permission.CATALOG_EDIT)],
)
async def update_product(
    product_id: UUID,
    payload: ProductUpdate,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    user_id: CurrentUserId,
) -> ProductResponse:
    """Met à jour les champs fournis (PATCH partiel). 404 / 409 selon le cas."""
    product = await ProductService(db).update_product(product_id, store_id, payload)
    updates = payload.model_dump(exclude_unset=True)
    if "current_stock" in updates:
        await InventoryService(db).record_catalog_update(
            store_id, product_id, updates["current_stock"], user_id
        )
    return ProductResponse.model_validate(product)


@router.delete(
    "/{product_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Supprimer un produit",
    dependencies=[permission(Permission.CATALOG_EDIT)],
)
async def delete_product(
    product_id: UUID,
    db: TenantDbSession,
    store_id: CurrentStoreId,
) -> None:
    """Supprime un produit (soft delete). Transparent pour le client."""
    await ProductService(db).delete_product(product_id, store_id)


# ---------------------------------------------------------------------------
# Image produit — ADR-0008 (en ligne uniquement)
# ---------------------------------------------------------------------------


@router.put(
    "/{product_id}/image",
    response_model=ProductResponse,
    summary="Définir l'image d'un produit",
    dependencies=[permission(Permission.CATALOG_EDIT)],
)
async def upload_product_image(
    product_id: UUID, file: UploadFile, db: TenantDbSession, store_id: CurrentStoreId
) -> ProductResponse:
    """Remplace l'image (JPEG, PNG ou WebP, 5 Mo max), ré-encodée en WebP 512 px.

    Retourne le produit avec son nouvel `image_version`. 413 / 422 si refusée.
    """
    # Lecture bornée : au-delà de la limite, inutile de tout charger en mémoire.
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    product = await ProductService(db).set_image(product_id, store_id, raw)
    return ProductResponse.model_validate(product)


@router.get(
    "/{product_id}/image",
    response_class=Response,
    responses={
        status.HTTP_200_OK: {"content": {"image/webp": {}}},
        status.HTTP_304_NOT_MODIFIED: {"description": "Version déjà en cache (If-None-Match)"},
        status.HTTP_404_NOT_FOUND: {"description": "Produit ou image absent"},
    },
    summary="Image d'un produit",
    dependencies=[permission(Permission.CATALOG_VIEW)],
)
async def get_product_image(
    product_id: UUID,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    if_none_match: Annotated[str | None, Header()] = None,
) -> Response:
    """Image WebP du produit, avec ETag (SHA-256) et cache long côté client."""
    image = await ProductService(db).get_image(product_id, store_id)
    return image_response(image.content, image.content_type, image.sha256, if_none_match)


@router.delete(
    "/{product_id}/image",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Retirer l'image d'un produit",
    dependencies=[permission(Permission.CATALOG_EDIT)],
)
async def delete_product_image(
    product_id: UUID, db: TenantDbSession, store_id: CurrentStoreId
) -> None:
    """Supprime l'image du produit (`image_version` repasse à null)."""
    await ProductService(db).delete_image(product_id, store_id)


# ---------------------------------------------------------------------------
# Catégories (/api/v1/categories) — ADR-0008
# ---------------------------------------------------------------------------


@categories_router.get(
    "",
    response_model=list[CategoryResponse],
    summary="Lister les catégories",
    dependencies=[permission(Permission.CATALOG_VIEW)],
)
async def list_categories(db: TenantDbSession, store_id: CurrentStoreId) -> list[CategoryResponse]:
    """Catégories actives de la boutique, triées par nom."""
    categories = await CategoryService(db).list_categories(store_id)
    return [CategoryResponse.model_validate(c) for c in categories]


@categories_router.post(
    "",
    response_model=CategoryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Créer une catégorie",
    dependencies=[permission(Permission.CATALOG_EDIT)],
)
async def create_category(
    payload: CategoryCreate, db: TenantDbSession, store_id: CurrentStoreId
) -> CategoryResponse:
    """Crée une catégorie. 409 si le nom existe déjà (casse ignorée)."""
    category = await CategoryService(db).create_category(store_id, payload)
    return CategoryResponse.model_validate(category)


@categories_router.patch(
    "/{category_id}",
    response_model=CategoryResponse,
    summary="Renommer une catégorie",
    dependencies=[permission(Permission.CATALOG_EDIT)],
)
async def rename_category(
    category_id: UUID, payload: CategoryUpdate, db: TenantDbSession, store_id: CurrentStoreId
) -> CategoryResponse:
    """Renomme une catégorie. 404 si absente, 409 si le nom est déjà pris."""
    category = await CategoryService(db).rename_category(category_id, store_id, payload)
    return CategoryResponse.model_validate(category)


@categories_router.delete(
    "/{category_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Supprimer une catégorie",
    dependencies=[permission(Permission.CATALOG_EDIT)],
)
async def delete_category(category_id: UUID, db: TenantDbSession, store_id: CurrentStoreId) -> None:
    """Supprime la catégorie (soft) et retire le lien de ses produits."""
    await CategoryService(db).delete_category(category_id, store_id)
