"""Logique métier du module members (ADR-0019).

Phase 2 de Ma Caisse Business : chaque boutique a son membre propriétaire et
la boutique d'un compte se résout par son appartenance. Phase 4 : PIN des
membres et sessions d'opérateur (ADR-0020). Phase 7 : gestion des employés
par le propriétaire et delta de la liste des membres pour les appareils.
"""

import hashlib
import hmac
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    NotFoundError,
    PermissionDeniedError,
    PinLockedError,
    ValidationError,
)
from app.core.permissions import Permission, permissions_for
from app.core.security import (
    access_token_lifetime,
    create_operator_token,
    hash_pin,
    operator_session_expired,
    verify_pin,
)
from app.modules.activity.schemas import ActivityEvent
from app.modules.activity.service import ActivityService
from app.modules.attribution.service import AttributionService
from app.modules.members import schemas
from app.modules.members.exceptions import (
    ActivationInvalidError,
    DevicesOutdatedError,
    MemberNameTakenError,
    OwnerNotEditableError,
    OwnerPinMigrationRequiredError,
    PinAlreadySetError,
    PinBlockedError,
    PinInvalidError,
    PinNotSetError,
    PinTooWeakError,
)
from app.modules.members.models import StoreMember
from app.modules.members.pin_policy import pin_weakness
from app.modules.members.repository import MemberRepository
from app.modules.subscriptions.plans import Feature
from app.modules.subscriptions.service import SubscriptionService


class MemberService:
    """Service des membres d'une boutique."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = MemberRepository(db)

    async def active_membership(self, user_id: UUID) -> schemas.Membership | None:
        """Appartenance active du compte, ou None (compte sans boutique)."""
        row = await self.repo.find_active_membership(user_id)
        if row is None:
            return None
        store_id, member_id, role = row
        return schemas.Membership(
            store_id=store_id, member_id=member_id, role=schemas.MemberRole(role)
        )

    async def create_owner(
        self,
        store_id: UUID,
        user_id: UUID,
        user_display_name: str | None,
        roster_version: int,
    ) -> schemas.Membership:
        """Crée le membre propriétaire d'une boutique qui vient d'être créée.

        Le contexte boutique doit déjà être posé (RLS) : l'appelant vient
        d'insérer la boutique dans la même transaction.
        """
        member = await self.repo.create(
            StoreMember(
                store_id=store_id,
                user_id=user_id,
                display_name=schemas.owner_display_name(user_display_name),
                role=schemas.MemberRole.OWNER,
                roster_version=roster_version,
            )
        )
        return schemas.Membership(
            store_id=store_id, member_id=member.id, role=schemas.MemberRole.OWNER
        )

    async def employee_name(self, member_id: UUID) -> str | None:
        """Nom affiché d'un employé (reçus) ; None pour le propriétaire ou un inconnu.

        Le propriétaire garde le nom de son compte (users.display_name, éventuellement
        absent) : son nom de membre par défaut n'est pas un nom de vendeur.
        """
        member = await self.repo.get_by_id(member_id)
        if member is None or member.role == schemas.MemberRole.OWNER:
            return None
        return member.display_name

    async def belongs_to_store(self, member_id: UUID) -> bool:
        """Membre (actif ou non) de la boutique du contexte (RLS)."""
        return await self.repo.get_by_id(member_id) is not None

    async def account_of(self, member_id: UUID) -> UUID | None:
        """Compte (users.id) d'un membre actif, ou None. Contexte boutique requis."""
        member = await self.repo.get_by_id(member_id)
        if member is None or not member.is_active:
            return None
        return member.user_id

    async def sync_owner_display_name(self, user_id: UUID, user_display_name: str | None) -> None:
        """Reporte le nom affiché du compte sur son membre propriétaire.

        Sans effet si le compte n'est propriétaire d'aucune boutique.
        """
        membership = await self.active_membership(user_id)
        if membership is None or membership.role is not schemas.MemberRole.OWNER:
            return
        await self.repo.set_store_context(membership.store_id)
        member = await self.repo.get_by_id(membership.member_id)
        if member is not None:
            await self.repo.update_display_name(
                member, schemas.owner_display_name(user_display_name)
            )

    # --- Gestion des employés (phase 7, propriétaire) ------------------------------

    async def list_members(self) -> list[schemas.MemberSummary]:
        """Tous les membres de la boutique, désactivés compris."""
        return [member_summary(m) for m in await self.repo.list_all()]

    async def roster_delta(self, store_id: UUID, since: int | None) -> schemas.RosterDelta:
        """Membres changés depuis la version `since` annoncée par l'appareil (§7.3)."""
        version = await self.repo.roster_version(store_id)
        members = (
            [] if since is not None and since >= version else await self.repo.changed_since(since)
        )
        return schemas.RosterDelta(
            roster_version=version, members=[member_summary(m) for m in members]
        )

    async def create_employee(
        self,
        store_id: UUID,
        owner_member_id: UUID,
        device_id: UUID | None,
        payload: schemas.MemberCreate,
    ) -> schemas.MemberCreatedResponse:
        """Crée un employé (sans PIN) et son code d'activation de 24 h (TD-1).

        Refus : formule sans employés (PLAN_REQUIRED), PIN du propriétaire
        absent (RC-1), appareil trop ancien (§9.7), homonyme actif.
        """
        await self.reconcile_plan(store_id)
        await SubscriptionService(self.db).require(store_id, Feature.employees)
        if not await self.repo.owner_has_pin():
            raise OwnerPinMigrationRequiredError
        await self._require_devices_up_to_date()
        version = await self.repo.bump_roster_version(store_id)
        member = StoreMember(
            store_id=store_id,
            display_name=payload.display_name,
            role=payload.role.value,
            roster_version=version,
            created_by_member_id=owner_member_id,
        )
        code, expires_at = _new_activation(member)
        await self._save(lambda: self.repo.create(member))
        await ActivityService(self.db).record(
            store_id,
            ActivityEvent.MEMBER_CREATED,
            actor_member_id=owner_member_id,
            target_member_id=member.id,
            device_id=device_id,
            details={"role": member.role},
        )
        return schemas.MemberCreatedResponse(
            member=member_summary(member), activation_code=code, expires_at=expires_at
        )

    async def update_employee(
        self,
        store_id: UUID,
        owner_member_id: UUID,
        device_id: UUID | None,
        target_id: UUID,
        payload: schemas.MemberUpdate,
    ) -> schemas.MemberSummary:
        """Renomme, change le rôle, désactive ou réactive un employé.

        Une désactivation reste possible sans la formule Business (par exemple
        pour passer un membre de `plan_downgrade` à `manual`) ; le reste
        l'exige. Chaque modification effective incrémente une fois la version
        de la liste et est journalisée.
        """
        await self.reconcile_plan(store_id)
        member = await self.repo.get_by_id(target_id, for_update=True)
        if member is None:
            raise NotFoundError("Member not found.")
        if member.role == schemas.MemberRole.OWNER.value:
            raise OwnerNotEditableError

        events: list[tuple[ActivityEvent, dict[str, Any]]] = []
        name = payload.display_name
        if name is not None and name != member.display_name:
            events.append((ActivityEvent.MEMBER_RENAMED, {}))
        role = payload.role.value if payload.role is not None else None
        if role is not None and role != member.role:
            events.append((ActivityEvent.MEMBER_ROLE_CHANGED, {"from": member.role, "to": role}))
        disable = payload.is_active is False and (
            member.is_active or member.disabled_reason != schemas.MemberDisabledReason.MANUAL
        )
        reactivate = payload.is_active is True and not member.is_active
        if not events and not disable and not reactivate:
            return member_summary(member)
        if events or reactivate:
            await SubscriptionService(self.db).require(store_id, Feature.employees)
        if reactivate:
            await self._require_devices_up_to_date()

        version = await self.repo.bump_roster_version(store_id)
        member.roster_version = version
        if name is not None:
            member.display_name = name
        if role is not None:
            member.role = role
        if disable:
            events.append((ActivityEvent.MEMBER_DISABLED, {"from": member.disabled_reason}))
            member.disabled_at = member.disabled_at or datetime.now(UTC)
            member.disabled_roster_version = member.disabled_roster_version or version
            member.disabled_reason = schemas.MemberDisabledReason.MANUAL.value
            member.disabled_by_member_id = owner_member_id
            member.is_active = False
            PinService._clear_activation(member)
        if reactivate:
            events.append((ActivityEvent.MEMBER_REACTIVATED, {}))
            member.is_active = True
            member.disabled_at = None
            member.disabled_roster_version = None
            member.disabled_reason = None
            member.disabled_by_member_id = None
        await self._save(self.repo.flush)
        activity = ActivityService(self.db)
        for event, details in events:
            await activity.record(
                store_id,
                event,
                actor_member_id=owner_member_id,
                target_member_id=member.id,
                device_id=device_id,
                details={k: v for k, v in details.items() if v is not None},
            )
        return member_summary(member)

    async def reconcile_plan(self, store_id: UUID) -> None:
        """Aligne les employés sur la formule (§9.8, TD-3) ; idempotent.

        Business perdu avec des employés actifs : ils passent en
        `plan_downgrade`, `disabled_at` = fin des droits Business (serveur),
        une seule incrémentation de `roster_version`, marqueur posé, événement
        `members_plan_suspended`. Retour en Business avec le marqueur : seuls
        les membres `plan_downgrade` sont réactivés, `members_plan_restored`.
        Lecture rapide sans verrou, puis décision revue sous verrou de la
        boutique : deux réconciliations concurrentes n'écrivent qu'une fois.
        """
        await self.repo.set_store_context(store_id)
        subscriptions = SubscriptionService(self.db)
        allowed = await subscriptions.allows(store_id, Feature.employees)
        if allowed:
            if await self.repo.plan_suspended_at(store_id) is None:
                return
        elif not await self.repo.has_active_employees(store_id):
            return

        suspended = await self.repo.plan_suspended_at(store_id, for_update=True)
        activity = ActivityService(self.db)
        if not allowed and await self.repo.has_active_employees(store_id):
            ended_at = await subscriptions.feature_ended_at(store_id, Feature.employees)
            version = await self.repo.bump_roster_version(store_id)
            members = await self.repo.suspend_employees(
                store_id, ended_at or datetime.now(UTC), version
            )
            await self.repo.set_plan_suspended_at(store_id, suspended or datetime.now(UTC))
            await activity.record(
                store_id,
                ActivityEvent.MEMBERS_PLAN_SUSPENDED,
                details={
                    "members": [str(m) for m in members],
                    "ended_at": (ended_at or datetime.now(UTC)).isoformat(),
                },
            )
        elif allowed and suspended is not None:
            version = await self.repo.bump_roster_version(store_id)
            members = await self.repo.restore_employees(store_id, version)
            await self.repo.set_plan_suspended_at(store_id, None)
            await activity.record(
                store_id,
                ActivityEvent.MEMBERS_PLAN_RESTORED,
                details={"members": [str(m) for m in members]},
            )
        await self.repo.flush()

    async def _require_devices_up_to_date(self) -> None:
        if settings.members_min_app_build == 0:
            return
        outdated = await self.repo.outdated_device_count(settings.members_min_app_build)
        if outdated:
            raise DevicesOutdatedError(outdated)

    async def _save(self, write: Callable[[], Awaitable[object]]) -> None:
        """Écrit dans un savepoint : un homonyme actif devient MEMBER_NAME_TAKEN."""
        try:
            async with self.db.begin_nested():
                await write()
        except IntegrityError as exc:
            if "uq_store_members_active_name" in str(exc.orig):
                raise MemberNameTakenError from exc
            raise


def member_summary(member: StoreMember) -> schemas.MemberSummary:
    """Vue d'un membre sans aucun secret (haché du PIN, code d'activation)."""
    return schemas.MemberSummary(
        id=member.id,
        display_name=member.display_name,
        role=schemas.MemberRole(member.role),
        is_active=member.is_active,
        disabled_reason=member.disabled_reason,
        disabled_at=member.disabled_at,
        activated_at=member.activated_at,
        pin_set=member.pin_hash is not None,
        credential_version=member.credential_version,
        roster_version=member.roster_version,
        created_at=member.created_at,
    )


def _new_activation(member: StoreMember) -> tuple[str, datetime]:
    """Code d'activation à 8 chiffres, valable 24 h, stocké haché (TD-1)."""
    if member.id is None:
        member.id = uuid4()
    code = f"{secrets.randbelow(10**8):08d}"
    expires_at = datetime.now(UTC) + timedelta(hours=settings.activation_code_ttl_hours)
    member.activation_code_hash = _code_hash(member.id, code)
    member.activation_expires_at = expires_at
    member.activation_failed_count = 0
    return code, expires_at


# Barème progressif (§6.5) : attente imposée après N échecs consécutifs ; au-delà
# de _PIN_MAX_FAILURES, le PIN est bloqué jusqu'à sa réinitialisation.
_PIN_DELAYS = {5: 30, 6: 60, 7: 300, 8: 900, 9: 3600}
_PIN_MAX_FAILURES = 10
_ACTIVATION_MAX_FAILURES = 5


def _code_hash(member_id: UUID, code: str) -> str:
    return hashlib.sha256(f"{member_id}:{code}".encode()).hexdigest()


def _check_strength(pin: str) -> None:
    weakness = pin_weakness(pin, datetime.now(UTC).date())
    if weakness is not None:
        raise PinTooWeakError(weakness.value)


def _profile(member: StoreMember) -> schemas.MemberProfile:
    return schemas.MemberProfile(
        id=member.id,
        display_name=member.display_name,
        role=schemas.MemberRole(member.role),
        credential_version=member.credential_version,
        pin_set=member.pin_hash is not None,
        permissions=sorted(permissions_for(member.role)),
    )


class PinService:
    """PIN des membres et sessions d'opérateur (ADR-0020).

    Le contexte boutique (RLS) doit être posé : routes sous TenantDbSession, ou
    DeviceService.refresh. Un échec qui doit compter est validé (commit) avant
    de lever l'erreur : la requête échoue, le compteur reste.
    """

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = MemberRepository(db)
        self.activity = ActivityService(db)

    # --- Profil -------------------------------------------------------------------

    async def profile(self, member_id: UUID) -> schemas.MemberProfile:
        """Profil du membre du jeton."""
        member = await self.repo.get_by_id(member_id)
        if member is None or not member.is_active:
            raise PinInvalidError
        return _profile(member)

    # --- Sessions d'opérateur ----------------------------------------------------

    async def open_session(
        self, account_id: UUID, store_id: UUID, device_id: UUID, member_id: UUID, pin: str
    ) -> schemas.OperatorTokenResponse:
        """Vérifie le PIN (barème en base) et ouvre une session d'opérateur.

        La formule est réconciliée d'abord : un employé suspendu n'ouvre rien.
        """
        await MemberService(self.db).reconcile_plan(store_id)
        member = await self._authenticate(store_id, device_id, member_id, pin)
        return await self._session(account_id, store_id, device_id, member)

    async def activate(
        self,
        account_id: UUID,
        store_id: UUID,
        device_id: UUID,
        request: schemas.ActivateRequest,
    ) -> schemas.OperatorTokenResponse:
        """Première activation d'un employé (TD-1) : code à usage unique, puis PIN choisi.

        Code faux, expiré, absent ou d'un autre membre : même réponse. Après
        5 codes faux, le code est effacé (le propriétaire en génère un autre).
        `roster_version` augmente : les appareils apprennent que l'employé a
        un PIN et cessent de lui demander un code.
        """
        _check_strength(request.pin)
        await MemberService(self.db).reconcile_plan(store_id)
        member = await self.repo.get_by_id(request.member_id, for_update=True)
        now = datetime.now(UTC)
        if (
            member is None
            or not member.is_active
            or member.activation_code_hash is None
            or member.activation_expires_at is None
            or member.activation_expires_at <= now
        ):
            raise ActivationInvalidError
        if not hmac.compare_digest(
            _code_hash(member.id, request.activation_code), member.activation_code_hash
        ):
            member.activation_failed_count += 1
            if member.activation_failed_count >= _ACTIVATION_MAX_FAILURES:
                self._clear_activation(member)
            await self.db.commit()
            raise ActivationInvalidError

        self._set_pin(member, request.pin)
        member.activated_at = member.activated_at or now
        self._clear_activation(member)
        member.roster_version = await self.repo.bump_roster_version(store_id)
        await self.repo.flush()
        await self.activity.record(
            store_id,
            ActivityEvent.MEMBER_ACTIVATED,
            actor_member_id=member.id,
            target_member_id=member.id,
            device_id=device_id,
        )
        return await self._session(account_id, store_id, device_id, member)

    async def renew_session(
        self, account_id: UUID, store_id: UUID, device_id: UUID, claims: dict[str, Any]
    ) -> tuple[schemas.OperatorTokenResponse | None, str | None]:
        """Renouvelle une session d'opérateur en recopiant `osid` et `osat` (TD-8).

        Renvoie (jeton, None) ou (None, motif) : `invalid`, `expired`,
        `member_disabled`, `credential_changed`.
        """
        if (
            claims.get("dev") != str(device_id)
            or claims.get("store_id") != str(store_id)
            or not isinstance(claims.get("osid"), str)
            or claims.get("mid") is None
        ):
            return None, "invalid"
        if operator_session_expired(claims.get("osat")):
            return None, "expired"
        member = await self.repo.get_by_id(UUID(str(claims["mid"])))
        if member is None or not member.is_active:
            return None, "member_disabled"
        if member.pin_hash is None or member.credential_version != claims.get("cv"):
            return None, "credential_changed"
        response = await self._session(
            account_id,
            store_id,
            device_id,
            member,
            osid=str(claims["osid"]),
            osat=float(claims["osat"]),
        )
        return response, None

    # --- PIN du membre -----------------------------------------------------------

    async def initialize_owner_pin(
        self, account_id: UUID, store_id: UUID, device_id: UUID, member_id: UUID, pin: str
    ) -> schemas.OperatorTokenResponse:
        """Premier PIN serveur du propriétaire (§20.9) : une seule fois, écriture atomique."""
        _check_strength(pin)
        version = await self.repo.initialize_owner_pin(member_id, hash_pin(member_id, pin))
        member = await self.repo.get_by_id(member_id)
        if version is None:
            if member is not None and member.role == schemas.MemberRole.OWNER.value:
                raise PinAlreadySetError
            # Un employé reçoit son premier PIN par code d'activation (TD-1).
            raise PermissionDeniedError(Permission.MEMBERS_MANAGE)
        assert member is not None
        await self.db.refresh(member)
        await self.activity.record(
            store_id,
            ActivityEvent.OWNER_PIN_INITIALIZED,
            actor_member_id=member_id,
            device_id=device_id,
        )
        return await self._session(account_id, store_id, device_id, member)

    async def change_pin(
        self,
        account_id: UUID,
        store_id: UUID,
        device_id: UUID,
        member_id: UUID,
        request: schemas.PinChangeRequest,
        *,
        step_up: bool,
    ) -> schemas.OperatorTokenResponse:
        """Change le PIN du membre du jeton et ouvre une nouvelle session.

        Avec le PIN actuel (barème appliqué), ou, pour le propriétaire
        seulement, avec l'authentification renforcée (PIN oublié ou bloqué, A8).
        """
        _check_strength(request.new_pin)
        if request.current_pin is not None:
            member = await self._authenticate(store_id, device_id, member_id, request.current_pin)
        else:
            member_or_none = await self.repo.get_by_id(member_id, for_update=True)
            if (
                not step_up
                or member_or_none is None
                or not member_or_none.is_active
                or member_or_none.role != schemas.MemberRole.OWNER.value
            ):
                raise PinInvalidError
            member = member_or_none
            member.activated_at = member.activated_at or datetime.now(UTC)
        self._set_pin(member, request.new_pin)
        await self.repo.flush()
        await self.activity.record(
            store_id,
            ActivityEvent.PIN_CHANGED,
            actor_member_id=member.id,
            target_member_id=member.id,
            device_id=device_id,
            details={"method": "pin" if request.current_pin is not None else "password"},
        )
        return await self._session(account_id, store_id, device_id, member)

    async def reset_pin(
        self, store_id: UUID, owner_member_id: UUID, device_id: UUID, target_id: UUID
    ) -> schemas.ActivationCodeResponse:
        """Le propriétaire efface le PIN d'un employé et obtient un code d'activation (TD-1).

        Le propriétaire ne connaît jamais le PIN (DM-3). Son propre PIN se
        change par PUT /members/me/pin avec l'authentification renforcée.
        La route exige `members.manage` (ADR-0021).
        """
        target = await self.repo.get_by_id(target_id, for_update=True)
        if target is None or not target.is_active:
            raise NotFoundError("Member not found.")
        if target.role == schemas.MemberRole.OWNER.value:
            raise ValidationError("Use PUT /members/me/pin to change the owner's PIN.")

        code, expires_at = _new_activation(target)
        target.pin_hash = None
        target.credential_version += 1
        target.pin_failed_count = 0
        target.pin_locked_until = None
        target.roster_version = await self.repo.bump_roster_version(store_id)
        await self.repo.flush()
        await self.activity.record(
            store_id,
            ActivityEvent.PIN_RESET,
            actor_member_id=owner_member_id,
            target_member_id=target.id,
            device_id=device_id,
        )
        return schemas.ActivationCodeResponse(
            member_id=target.id, activation_code=code, expires_at=expires_at
        )

    # --- Interne -------------------------------------------------------------------

    async def _authenticate(
        self, store_id: UUID, device_id: UUID, member_id: UUID, pin: str
    ) -> StoreMember:
        """Vérifie le PIN avec le barème progressif enregistré en base (§6.5)."""
        member = await self.repo.get_by_id(member_id, for_update=True)
        if member is None or not member.is_active:
            verify_pin(member_id, pin, None)  # même coût qu'une vraie vérification
            raise PinInvalidError
        if member.pin_hash is None:
            raise PinNotSetError
        if member.pin_failed_count >= _PIN_MAX_FAILURES:
            raise PinBlockedError
        now = datetime.now(UTC)
        if member.pin_locked_until is not None and member.pin_locked_until > now:
            raise PinLockedError(int((member.pin_locked_until - now).total_seconds()) + 1)

        if verify_pin(member.id, pin, member.pin_hash):
            member.pin_failed_count = 0
            member.pin_locked_until = None
            await self.repo.flush()
            return member

        member.pin_failed_count += 1
        delay = _PIN_DELAYS.get(member.pin_failed_count)
        member.pin_locked_until = now + timedelta(seconds=delay) if delay else None
        blocked = member.pin_failed_count >= _PIN_MAX_FAILURES
        if blocked:
            await self.activity.record(
                store_id, ActivityEvent.PIN_BLOCKED, target_member_id=member.id, device_id=device_id
            )
        await self.db.commit()
        if blocked:
            raise PinBlockedError
        raise PinInvalidError(delay)

    def _set_pin(self, member: StoreMember, pin: str) -> None:
        member.pin_hash = hash_pin(member.id, pin)
        member.credential_version += 1
        member.pin_failed_count = 0
        member.pin_locked_until = None

    @staticmethod
    def _clear_activation(member: StoreMember) -> None:
        member.activation_code_hash = None
        member.activation_expires_at = None
        member.activation_failed_count = 0

    async def _session(
        self,
        account_id: UUID,
        store_id: UUID,
        device_id: UUID,
        member: StoreMember,
        *,
        osid: str | None = None,
        osat: float | None = None,
    ) -> schemas.OperatorTokenResponse:
        opened_at = osat if osat is not None else datetime.now(UTC).timestamp()
        if osid is None:
            # Nouvelle session : PIN vérifié par le serveur sur cette installation (phase 6b).
            await AttributionService(self.db).record_member_session(store_id, device_id, member.id)
        token = create_operator_token(
            account_id,
            store_id,
            device_id,
            member.id,
            credential_version=member.credential_version,
            osid=osid or uuid4().hex,
            osat=opened_at,
        )
        return schemas.OperatorTokenResponse(
            access_token=token,
            expires_in=access_token_lifetime(device_id),
            operator_session_expires_at=datetime.fromtimestamp(opened_at, UTC)
            + timedelta(hours=settings.operator_session_max_hours),
            member=_profile(member),
            roster_version=await self.repo.roster_version(store_id),
        )
