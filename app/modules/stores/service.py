"""Logique métier du module stores."""

from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.core.images import LOGO_MAX_WIDTH, normalize_image
from app.modules.members.service import MemberService
from app.modules.stores import schemas
from app.modules.stores.models import Store, StoreLogo
from app.modules.stores.repository import StoreRepository

_DEFAULT_STORE_NAME = "Ma boutique"


class StoreService:
    """Service métier de la gestion des boutiques."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = StoreRepository(db)
        self.members = MemberService(db)

    async def create_for_user(
        self, user_id: UUID, payload: schemas.StoreCreate, owner_display_name: str | None
    ) -> Store:
        """Crée une boutique et son membre propriétaire. Erreur si le compte a déjà une boutique."""
        if await self.members.active_membership(user_id) is not None:
            raise ConflictError("A store already exists for this user.", field="owner_id")

        # Sous RLS, l'insertion n'est acceptée que dans le contexte de la boutique.
        store = Store(
            id=uuid4(),
            owner_id=user_id,
            name=payload.name,
            address=payload.address,
            ncc=payload.ncc,
            vat_subject=payload.vat_subject,
            receipt_footer_text=payload.receipt_footer_text,
        )
        return await self._create_with_owner(store, owner_display_name)

    async def create_default_for_user(
        self, user_id: UUID, owner_display_name: str | None = None
    ) -> Store:
        """Crée une boutique vide avec les valeurs par défaut. Appelé à l'inscription."""
        store = Store(owner_id=user_id, name=_DEFAULT_STORE_NAME, id=uuid4())
        return await self._create_with_owner(store, owner_display_name)

    async def _create_with_owner(self, store: Store, owner_display_name: str | None) -> Store:
        """Insère la boutique puis son membre propriétaire, dans la même transaction."""
        await self.repo.set_store_context(store.id)
        store = await self.repo.create(store)
        await self.members.create_owner(
            store.id, store.owner_id, owner_display_name, store.roster_version
        )
        return store

    async def get_for_user(self, user_id: UUID) -> Store:
        """Boutique dont le compte est membre actif, ou NotFoundError.

        Pose aussi le contexte RLS de cette boutique pour la suite de la transaction.
        """
        membership = await self.members.active_membership(user_id)
        if membership is None:
            raise NotFoundError("Store not found.")
        await self.repo.set_store_context(membership.store_id)
        store = await self.repo.get_by_id(membership.store_id)
        if store is None:
            raise NotFoundError("Store not found.")
        return store

    async def purge_for_user(self, user_id: UUID) -> None:
        """Supprime définitivement la boutique de l'utilisateur et toutes ses
        données (ADR-0011). Sans effet s'il n'a pas de boutique."""
        store = await self.repo.get_by_owner_id(user_id)
        if store is not None:
            await self.repo.purge(store)

    async def get_by_id(self, store_id: UUID) -> Store:
        """Retourne une boutique par son id ou lève NotFoundError."""
        store = await self.repo.get_by_id(store_id)
        if store is None:
            raise NotFoundError("Store not found.")
        return store

    async def update_for_user(self, user_id: UUID, payload: schemas.StoreUpdate) -> Store:
        """Met à jour les champs fournis de la boutique (PATCH partiel)."""
        store = await self.get_for_user(user_id)
        updates = payload.model_dump(exclude_unset=True)
        return await self.repo.update(store, updates)

    async def set_logo_for_user(self, user_id: UUID, raw: bytes) -> Store:
        """Normalise le logo (WebP, 384 px de large max, sans EXIF) et l'enregistre.

        La hauteur n'est bornée que par le ratio (logos larges ou carrés). 413 au-delà
        de 5 Mo, 422 si ce n'est pas une image JPEG/PNG/WebP.
        """
        store = await self.get_for_user(user_id)
        image = normalize_image(raw, max_width=LOGO_MAX_WIDTH, max_height=LOGO_MAX_WIDTH * 2)
        return await self.repo.upsert_logo(store, image)

    async def get_logo_for_user(self, user_id: UUID) -> StoreLogo:
        """Logo de la boutique, ou NotFoundError."""
        store = await self.get_for_user(user_id)
        logo = await self.repo.get_logo(store.id)
        if logo is None:
            raise NotFoundError("Store logo not found.")
        return logo

    async def delete_logo_for_user(self, user_id: UUID) -> Store:
        """Retire le logo de la boutique."""
        store = await self.get_for_user(user_id)
        return await self.repo.delete_logo(store)

    async def get_logo_content(self, store_id: UUID) -> bytes | None:
        """Contenu du logo (pour le reçu PDF), ou None sans logo."""
        logo = await self.repo.get_logo(store_id)
        return logo.content if logo is not None else None

    async def set_suspension(self, store_id: UUID, suspended: bool, reason: str | None) -> None:
        """Suspend ou réactive une boutique (usage backoffice, session admin).

        Suspendre une boutique déjà suspendue conserve la date ; la raison n'est
        remplacée que si une nouvelle est fournie.
        """
        if not await self.repo.set_suspension(store_id, suspended, reason):
            raise NotFoundError("Store not found.")
