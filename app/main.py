"""Point d'entrée de l'application FastAPI."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from pydantic import BaseModel

from app.core.config import settings
from app.core.db import check_db_role_on_startup
from app.core.exceptions import register_exception_handlers
from app.core.logging import setup_logging
from app.core.middleware import StoreContextMiddleware
from app.core.seed import seed_platform_admin, seed_superadmin
from app.modules.activity.router import router as activity_router
from app.modules.admin.router import router as admin_router
from app.modules.attribution.router import router as operations_router
from app.modules.auth.deeplink_router import router as deeplink_router
from app.modules.auth.router import router as auth_router, users_router
from app.modules.cash_register.router import router as cash_router
from app.modules.catalog.router import categories_router, router as catalog_router
from app.modules.devices.router import router as devices_router
from app.modules.inventory.router import router as inventory_router
from app.modules.members.router import router as members_router
from app.modules.sales.router import router as sales_router
from app.modules.stores.router import router as stores_router
from app.modules.subscriptions.router import router as subscriptions_router
from app.modules.sync.router import router as sync_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:  # noqa: ARG001
    """Hook de cycle de vie de l'application : startup et shutdown."""
    setup_logging()
    await check_db_role_on_startup()
    await seed_superadmin()
    await seed_platform_admin()
    yield


app = FastAPI(
    title="POS Mobile API",
    description="API for the POS Mobile mobile app",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

# Middlewares (ordre important : du plus externe au plus interne)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(StoreContextMiddleware)

# Gestion centralisée des exceptions
register_exception_handlers(app)

# Routes
api_v1_prefix = "/api/v1"
app.include_router(admin_router, prefix=f"{api_v1_prefix}/admin", tags=["admin"])
app.include_router(auth_router, prefix=f"{api_v1_prefix}/auth", tags=["auth"])
app.include_router(users_router, prefix=f"{api_v1_prefix}/users", tags=["users"])
app.include_router(stores_router, prefix=f"{api_v1_prefix}/stores", tags=["stores"])
app.include_router(devices_router, prefix=f"{api_v1_prefix}/devices", tags=["devices"])
app.include_router(members_router, prefix=f"{api_v1_prefix}/members", tags=["members"])
app.include_router(catalog_router, prefix=f"{api_v1_prefix}/products", tags=["catalog"])
app.include_router(categories_router, prefix=f"{api_v1_prefix}/categories", tags=["catalog"])
app.include_router(sales_router, prefix=f"{api_v1_prefix}/sales", tags=["sales"])
app.include_router(cash_router, prefix=f"{api_v1_prefix}/cash-sessions", tags=["cash"])
app.include_router(sync_router, prefix=f"{api_v1_prefix}/sync", tags=["sync"])
app.include_router(inventory_router, prefix=f"{api_v1_prefix}/inventory", tags=["inventory"])
app.include_router(operations_router, prefix=f"{api_v1_prefix}/operations", tags=["operations"])
app.include_router(activity_router, prefix=f"{api_v1_prefix}/activity", tags=["activity"])
app.include_router(
    subscriptions_router, prefix=f"{api_v1_prefix}/subscriptions", tags=["subscriptions"]
)
# Hors /api/v1 : chemins imposés par Android App Links et par le lien de l'email.
app.include_router(deeplink_router)


def _custom_openapi() -> dict[str, Any]:
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    schema.setdefault("components", {})["securitySchemes"] = {
        "BearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
    }
    for path_item in schema.get("paths", {}).values():
        for operation in path_item.values():
            if isinstance(operation, dict):
                operation.setdefault("security", [{"BearerAuth": []}])
    app.openapi_schema = schema
    return app.openapi_schema


app.openapi = _custom_openapi  # type: ignore[method-assign]


@app.get("/health", tags=["system"])
async def health() -> dict[str, str | int]:
    """Health check utilisé par Docker, Caddy et l'app mobile.

    L'app l'appelle au lancement (réveil du serveur) et y lit
    ``min_app_build`` pour imposer une mise à jour.
    """
    return {
        "status": "ok",
        "version": app.version,
        "min_app_build": settings.min_app_build,
    }


class SupportContact(BaseModel):
    """Coordonnées du support (mêmes valeurs que l'erreur STORE_SUSPENDED)."""

    support_contact: str | None
    support_whatsapp: str | None


@app.get(
    f"{api_v1_prefix}/support",
    response_model=SupportContact,
    status_code=status.HTTP_200_OK,
    tags=["system"],
    summary="Coordonnées du support",
)
async def support_contact() -> SupportContact:
    """Public : l'app les affiche avant connexion (mot de passe oublié, lien invalide).

    ``support_contact`` est un email ou un numéro ; null si non configuré.
    """
    return SupportContact(
        support_contact=settings.support_contact or None,
        support_whatsapp=settings.support_whatsapp or None,
    )


@app.get("/", tags=["system"])
async def root() -> dict[str, str]:
    """Endpoint racine."""
    return {
        "name": "POS Mobile API",
        "version": app.version,
        "docs": "/docs",
    }
