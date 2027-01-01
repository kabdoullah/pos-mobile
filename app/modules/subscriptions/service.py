"""Logique métier des abonnements (ADR-0017).

Aucun statut n'est stocké : la formule effective et le statut se calculent à
partir des périodes (`subscriptions`) et de la dernière demande. L'expiration
est donc automatique, sans tâche planifiée, et ne touche à aucune donnée.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import set_store_context
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PlanRequiredError,
    ValidationError,
)
from app.core.images import normalize_image
from app.modules.subscriptions.models import PaymentRequest, Subscription, SubscriptionSettings
from app.modules.subscriptions.plans import (
    FREE_HISTORY_DAYS,
    PLANS,
    Feature,
    Plan,
    add_one_month,
    required_plan,
)
from app.modules.subscriptions.repository import SubscriptionRepository
from app.modules.subscriptions.schemas import (
    AdminPaymentRequestItem,
    AdminPaymentRequestPage,
    AdminStoreSubscription,
    MySubscriptionResponse,
    PaymentInstructions,
    PaymentRequestCreate,
    PaymentRequestResponse,
    PlanResponse,
    PlansResponse,
    RecordPayment,
    SubscriptionHistoryResponse,
    SubscriptionMetrics,
    SubscriptionPeriodResponse,
    SubscriptionSettingsUpdate,
    SubscriptionStatus,
)

OFFLINE_GRACE = timedelta(days=7)
"""Ancienneté maximale de l'heure d'opération envoyée par un appareil hors
ligne : au-delà, les droits sont ceux d'aujourd'hui (un client modifié ne peut
pas antidater une opération à une ancienne période payée)."""

PROOF_MAX_SIDE = 1600
"""Côté maximal d'un justificatif : une capture d'écran Wave reste lisible."""


class SubscriptionsUnavailableError(ConflictError):
    """Numéro Wave de réception non configuré : aucune souscription possible."""

    code = "SUBSCRIPTIONS_UNAVAILABLE"


class PaymentRequestPendingError(ConflictError):
    """Une demande attend déjà une validation."""

    code = "PAYMENT_REQUEST_PENDING"


class WaveReferenceUsedError(ConflictError):
    """Référence Wave déjà utilisée par une autre demande."""

    code = "WAVE_REFERENCE_ALREADY_USED"


class PaymentRequestReviewedError(ConflictError):
    """Demande déjà validée ou rejetée."""

    code = "PAYMENT_REQUEST_ALREADY_REVIEWED"


class PaymentAlreadyRecordedError(ConflictError):
    """Identifiant déjà utilisé par un paiement différent."""

    code = "PAYMENT_ALREADY_RECORDED"


def _check_offer(payload: PaymentRequestCreate) -> None:
    """Refuse une formule hors vente ou un montant différent du prix serveur."""
    spec = PLANS[Plan(payload.plan)]
    if not spec.on_sale:
        raise ValidationError("This plan is not available.", field="plan")
    if payload.amount_fcfa != spec.price_fcfa:
        raise ValidationError(
            f"Amount must be {spec.price_fcfa} FCFA for this plan.", field="amount_fcfa"
        )


def _request_response(request: PaymentRequest) -> PaymentRequestResponse:
    return PaymentRequestResponse(
        id=request.id,
        plan=Plan(request.plan),
        amount_fcfa=request.amount_fcfa,
        sender_phone=request.sender_phone,
        wave_reference=request.wave_reference,
        paid_on=request.paid_on,
        status=request.status,
        rejection_reason=request.rejection_reason,
        has_proof=request.proof_sha256 is not None,
        created_at=request.created_at,
        reviewed_at=request.reviewed_at,
    )


def _best(periods: list[Subscription]) -> Subscription | None:
    """Période de plus haut rang parmi [periods] (la plus tardive à rang égal)."""
    return max(
        periods,
        key=lambda p: (PLANS[Plan(p.plan)].rank, p.expires_at),
        default=None,
    )


class SubscriptionService:
    """Formules, droits, demandes de paiement et validation admin."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = SubscriptionRepository(db)

    # ------------------------------------------------------------ droits

    async def effective_plan(self, store_id: UUID, at: datetime | None = None) -> Plan:
        """Formule en vigueur à [at] (maintenant par défaut, jamais dans le futur)."""
        now = datetime.now(UTC)
        moment = now if at is None or at < now - OFFLINE_GRACE else min(at, now)
        best = _best(await self.repo.periods_covering(store_id, moment))
        return Plan(best.plan) if best is not None else Plan.discovery

    async def require(self, store_id: UUID, feature: Feature, at: datetime | None = None) -> None:
        """Lève PlanRequiredError si [feature] n'était pas incluse à [at].

        [at] est l'heure de l'opération pour les données créées hors connexion :
        un appareil resté hors ligne n'est pas pénalisé par une expiration
        survenue avant sa synchro.
        """
        plan = await self.effective_plan(store_id, at)
        if feature not in PLANS[plan].features:
            raise PlanRequiredError(feature.value, required_plan(feature).value)

    async def allows(self, store_id: UUID, feature: Feature) -> bool:
        """[feature] est incluse dans la formule en vigueur maintenant."""
        try:
            await self.require(store_id, feature)
        except PlanRequiredError:
            return False
        return True

    async def feature_ended_at(self, store_id: UUID, feature: Feature) -> datetime | None:
        """Fin de la dernière période échue dont la formule incluait [feature] (§9.8)."""
        now = datetime.now(UTC)
        ends = [
            p.expires_at
            for p in await self.repo.list_periods(store_id)
            if p.expires_at <= now and feature in PLANS[Plan(p.plan)].features
        ]
        return max(ends, default=None)

    async def history_start(self, store_id: UUID) -> datetime | None:
        """Date la plus ancienne consultable, ou None si l'historique est illimité."""
        plan = await self.effective_plan(store_id)
        if Feature.unlimited_history in PLANS[plan].features:
            return None
        return datetime.now(UTC) - timedelta(days=FREE_HISTORY_DAYS)

    # ------------------------------------------------------------ commerçant

    async def get_plans(self) -> PlansResponse:
        """Formules et instructions de paiement Wave."""
        settings = await self.repo.get_settings()
        return PlansResponse(
            plans=[
                PlanResponse(
                    plan=spec.plan,
                    name=spec.name,
                    price_fcfa=spec.price_fcfa,
                    features=sorted(spec.features),
                    highlights=list(spec.highlights),
                )
                for spec in sorted(PLANS.values(), key=lambda s: s.rank)
                if spec.on_sale
            ],
            payment=PaymentInstructions(
                available=settings.wave_receiver_phone is not None,
                wave_receiver_phone=settings.wave_receiver_phone,
                wave_receiver_name=settings.wave_receiver_name,
            ),
            free_history_days=FREE_HISTORY_DAYS,
        )

    async def get_mine(self, store_id: UUID) -> MySubscriptionResponse:
        """Formule effective, statut, échéance et dernière demande."""
        now = datetime.now(UTC)
        current = _best(await self.repo.periods_covering(store_id, now))
        periods = await self.repo.list_periods(store_id)
        requests = await self.repo.list_requests(store_id)
        latest = requests[0] if requests else None

        if current is not None:
            status = SubscriptionStatus.active
        elif latest is not None and latest.status == "pending":
            status = SubscriptionStatus.pending
        elif latest is not None and latest.status == "rejected":
            status = SubscriptionStatus.rejected
        elif periods:
            status = SubscriptionStatus.expired
        else:
            status = SubscriptionStatus.free

        plan = Plan(current.plan) if current is not None else Plan.discovery
        spec = PLANS[plan]
        return MySubscriptionResponse(
            plan=plan,
            status=status,
            starts_at=current.starts_at if current else None,
            expires_at=current.expires_at if current else None,
            paid_until=periods[0].expires_at if periods and periods[0].expires_at > now else None,
            features=sorted(spec.features),
            history_days=None if Feature.unlimited_history in spec.features else FREE_HISTORY_DAYS,
            latest_request=_request_response(latest) if latest else None,
            server_time=now,
        )

    async def get_history(self, store_id: UUID) -> SubscriptionHistoryResponse:
        """Toutes les périodes et demandes de la boutique."""
        return SubscriptionHistoryResponse(
            periods=[
                SubscriptionPeriodResponse.model_validate(p)
                for p in await self.repo.list_periods(store_id)
            ],
            requests=[_request_response(r) for r in await self.repo.list_requests(store_id)],
        )

    async def create_request(
        self,
        store_id: UUID,
        user_id: UUID,
        payload: PaymentRequestCreate,
        proof: bytes | None,
    ) -> PaymentRequestResponse:
        """Enregistre une demande ; le montant doit être le prix serveur de la formule."""
        settings = await self.repo.get_settings()
        if settings.wave_receiver_phone is None:
            raise SubscriptionsUnavailableError("Subscriptions are not available yet.")
        _check_offer(payload)
        if await self.repo.has_pending_request(store_id):
            raise PaymentRequestPendingError("A payment request is already pending.")

        request = PaymentRequest(
            store_id=store_id,
            user_id=user_id,
            plan=Plan(payload.plan).value,
            amount_fcfa=payload.amount_fcfa,
            sender_phone=payload.sender_phone,
            wave_reference=payload.wave_reference,
            paid_on=payload.paid_on,
            status="pending",
        )
        if proof:
            image = normalize_image(proof, max_width=PROOF_MAX_SIDE, max_height=PROOF_MAX_SIDE)
            request.proof_content = image.content
            request.proof_content_type = image.content_type
            request.proof_sha256 = image.sha256

        await self._insert_request(request)
        return _request_response(request)

    async def _insert_request(self, request: PaymentRequest) -> None:
        """Insère [request] ; traduit les index uniques en erreurs métier."""
        try:
            async with self.db.begin_nested():
                self.db.add(request)
                await self.db.flush()
        except IntegrityError as exc:
            # Les autres boutiques sont masquées par le RLS : l'index unique est
            # le seul contrôle fiable des références Wave et de la demande unique.
            if "uq_payment_requests_wave_reference" in str(exc.orig):
                raise WaveReferenceUsedError(
                    "This Wave reference was already used.", field="wave_reference"
                ) from exc
            if "uq_payment_requests_one_pending" in str(exc.orig):
                raise PaymentRequestPendingError("A payment request is already pending.") from exc
            if "payment_requests_pkey" in str(exc.orig):
                raise PaymentAlreadyRecordedError("This payment was already recorded.") from exc
            raise
        await self.db.refresh(request)

    async def get_proof(self, request_id: UUID) -> tuple[bytes, str, str]:
        """Justificatif d'une demande visible (RLS), ou NotFoundError."""
        proof = await self.repo.get_proof(request_id)
        if proof is None:
            raise NotFoundError("Payment proof not found.")
        return proof

    # ------------------------------------------------------------ admin

    async def get_settings(self) -> SubscriptionSettings:
        """Réglages de paiement."""
        return await self.repo.get_settings()

    async def update_settings(self, payload: SubscriptionSettingsUpdate) -> SubscriptionSettings:
        """Met à jour le numéro et le nom Wave (session admin)."""
        settings = await self.repo.get_settings()
        settings.wave_receiver_phone = payload.wave_receiver_phone
        settings.wave_receiver_name = payload.wave_receiver_name
        await self.db.flush()
        await self.db.refresh(settings)
        return settings

    async def list_requests_admin(
        self, *, status: str | None, limit: int, offset: int
    ) -> AdminPaymentRequestPage:
        """Demandes de toutes les boutiques."""
        rows, total = await self.repo.admin_list_requests(status=status, limit=limit, offset=offset)
        return AdminPaymentRequestPage(
            items=[AdminPaymentRequestItem.model_validate(row) for row in rows], total=total
        )

    async def admin_store_subscription(self, store_id: UUID) -> AdminStoreSubscription:
        """État d'abonnement d'une boutique et toutes ses demandes (session admin)."""
        mine = await self.get_mine(store_id)
        return AdminStoreSubscription(
            plan=mine.plan,
            status=mine.status,
            expires_at=mine.expires_at,
            paid_until=mine.paid_until,
            requests=[_request_response(r) for r in await self.repo.list_requests(store_id)],
        )

    async def admin_metrics(self) -> SubscriptionMetrics:
        """Boutiques payantes par formule en vigueur, file d'attente et encaissements 30 j."""
        now = datetime.now(UTC)
        by_store: dict[UUID, list[Subscription]] = {}
        for period in await self.repo.all_periods_covering(now):
            by_store.setdefault(period.store_id, []).append(period)
        plans = [best.plan for p in by_store.values() if (best := _best(p)) is not None]
        stats = await self.repo.payment_stats(now - timedelta(days=30))
        return SubscriptionMetrics(
            stores_starter=plans.count(Plan.starter),
            stores_business=plans.count(Plan.business),
            payments_pending=stats["pending"],
            payments_approved_30d=stats["approved"],
            revenue_30d_fcfa=stats["revenue"],
        )

    async def _lock_pending(self, request_id: UUID) -> PaymentRequest:
        request = await self.repo.get_request(request_id, for_update=True)
        if request is None:
            raise NotFoundError("Payment request not found.")
        if request.status != "pending":
            raise PaymentRequestReviewedError("Payment request was already reviewed.")
        return request

    async def approve(
        self, request_id: UUID, admin_id: UUID
    ) -> tuple[PaymentRequest, Subscription]:
        """Valide une demande et crée la période d'un mois, dans la transaction courante.

        Début : immédiat pour une formule supérieure à la formule en vigueur ;
        sinon à la fin de la dernière période payée (renouvellement anticipé),
        sans jamais être dans le passé. Pas de prorata.
        """
        request = await self._lock_pending(request_id)
        return request, await self._activate(request, admin_id)

    async def _activate(self, request: PaymentRequest, admin_id: UUID) -> Subscription:
        """Marque [request] validée et crée sa période d'un mois."""
        now = datetime.now(UTC)
        plan = Plan(request.plan)
        current = await self.effective_plan(request.store_id)
        start = now
        if PLANS[plan].rank <= PLANS[current].rank:
            latest = await self.repo.latest_expiry(request.store_id)
            if latest is not None and latest > now:
                start = latest

        request.status = "approved"
        request.reviewed_by_admin_id = admin_id
        request.reviewed_at = now
        subscription = Subscription(
            store_id=request.store_id,
            plan=plan.value,
            starts_at=start,
            expires_at=add_one_month(start),
            payment_request_id=request.id,
            activated_by_admin_id=admin_id,
        )
        self.db.add(subscription)
        await self.db.flush()
        return subscription

    async def record_payment(
        self, store_id: UUID, admin_id: UUID, payload: RecordPayment
    ) -> tuple[PaymentRequest, Subscription | None]:
        """Enregistre un paiement reçu sans demande du commerçant et active la formule.

        La période est None si ce même paiement était déjà enregistré (envoi
        rejoué). Une demande en attente doit être traitée elle-même : sinon le
        même transfert pourrait activer deux mois.
        """
        _check_offer(payload)
        # L'admin n'a pas de politique INSERT sur payment_requests : l'écriture
        # passe par l'isolation de la boutique visée.
        await set_store_context(self.db, store_id)
        if not await self.repo.lock_store(store_id):
            raise NotFoundError("Store not found.")

        existing = await self.repo.get_request(payload.id)
        if existing is not None:
            same = (
                existing.store_id == store_id
                and existing.status == "approved"
                and existing.plan == payload.plan.value
                and existing.sender_phone == payload.sender_phone
                and existing.wave_reference == payload.wave_reference
                and existing.paid_on == payload.paid_on
            )
            if not same:
                raise PaymentAlreadyRecordedError("This payment was already recorded.")
            return existing, None
        if await self.repo.has_pending_request(store_id):
            raise PaymentRequestPendingError("A payment request is already pending.")

        request = PaymentRequest(
            id=payload.id,
            store_id=store_id,
            plan=payload.plan.value,
            amount_fcfa=payload.amount_fcfa,
            sender_phone=payload.sender_phone,
            wave_reference=payload.wave_reference,
            paid_on=payload.paid_on,
            status="pending",
        )
        await self._insert_request(request)
        return request, await self._activate(request, admin_id)

    async def reject(self, request_id: UUID, admin_id: UUID, reason: str) -> PaymentRequest:
        """Rejette une demande ; le commerçant pourra en soumettre une nouvelle."""
        request = await self._lock_pending(request_id)
        request.status = "rejected"
        request.rejection_reason = reason.strip()
        request.reviewed_by_admin_id = admin_id
        request.reviewed_at = datetime.now(UTC)
        await self.db.flush()
        return request

    async def admin_item(
        self, request: PaymentRequest, reviewed_by_email: str
    ) -> AdminPaymentRequestItem:
        """Demande traitée, avec sa boutique et son compte (session admin)."""
        owner = await self.store_owner(request.store_id)
        return AdminPaymentRequestItem(
            **_request_response(request).model_dump(),
            store_id=request.store_id,
            store_name=str(owner.get("store_name") or ""),
            owner_phone=owner.get("user_phone"),
            reviewed_by_email=reviewed_by_email,
        )

    async def store_owner(self, store_id: UUID) -> dict[str, Any]:
        """Nom de la boutique et propriétaire, pour le journal admin."""
        return await self.repo.store_owner(store_id) or {}
