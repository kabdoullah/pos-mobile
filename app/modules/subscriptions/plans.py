"""Formules d'abonnement : source de vérité unique (ADR-0017).

Prix, durée et fonctionnalités de chaque formule vivent ici. L'API les expose
(`GET /subscriptions/plans`) : l'app mobile n'a aucune copie de ces règles,
elle ne connaît que les clés de fonctionnalités (`Feature`).
"""

import calendar
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class Plan(StrEnum):
    """Formule d'abonnement."""

    discovery = "discovery"
    starter = "starter"
    business = "business"


class Feature(StrEnum):
    """Fonctionnalité soumise à une formule.

    Certaines n'existent pas encore dans l'app (dépenses, employés, rôles,
    rapports) : elles sont déclarées pour que la grille tarifaire soit complète
    et qu'elles soient restreintes dès leur arrivée.
    """

    unlimited_history = "unlimited_history"
    expenses = "expenses"
    returns = "returns"
    cash_movements = "cash_movements"
    cash_count = "cash_count"
    sales_reports = "sales_reports"
    employees = "employees"
    roles = "roles"
    employee_activity = "employee_activity"
    advanced_reports = "advanced_reports"
    priority_support = "priority_support"


@dataclass(frozen=True)
class PlanSpec:
    """Définition d'une formule."""

    plan: Plan
    name: str
    price_fcfa: int
    rank: int
    features: frozenset[Feature]
    highlights: tuple[str, ...]
    on_sale: bool = True
    """Faux : absente du catalogue et refusée aux nouvelles demandes. Les périodes
    déjà payées gardent leurs droits jusqu'à expiration."""


FREE_HISTORY_DAYS = 30
"""Profondeur d'historique de la formule gratuite."""

_STARTER_FEATURES = frozenset(
    {
        Feature.unlimited_history,
        Feature.expenses,
        Feature.returns,
        Feature.cash_movements,
        Feature.cash_count,
        Feature.sales_reports,
    }
)

PLANS: dict[Plan, PlanSpec] = {
    Plan.discovery: PlanSpec(
        plan=Plan.discovery,
        name="Découverte",
        price_fcfa=0,
        rank=0,
        features=frozenset(),
        highlights=(
            "Enregistrement des ventes",
            "Catalogue produits",
            "Gestion basique du stock",
            "Ouverture et fermeture de caisse",
            f"Historique des {FREE_HISTORY_DAYS} derniers jours",
            "Fonctionnement hors connexion",
        ),
    ),
    Plan.starter: PlanSpec(
        plan=Plan.starter,
        name="Starter",
        price_fcfa=2000,
        rank=1,
        features=_STARTER_FEATURES,
        # Dépenses et rapports de ventes ne sont pas annoncés tant qu'ils
        # n'existent pas dans l'app (ADR-0017).
        highlights=(
            "Tout Découverte",
            "Historique illimité",
            "Retours clients",
            "Entrées et sorties de caisse",
            "Billetterie et écarts de caisse",
        ),
    ),
    Plan.business: PlanSpec(
        plan=Plan.business,
        name="Business",
        price_fcfa=4000,
        rank=2,
        features=_STARTER_FEATURES
        | {
            Feature.employees,
            Feature.roles,
            Feature.employee_activity,
            Feature.advanced_reports,
            Feature.priority_support,
        },
        highlights=(
            "Tout Starter",
            "Gestion des employés",
            "Rôles et permissions",
            "Suivi des activités par employé",
            "Rapports avancés",
            "Assistance prioritaire",
        ),
        # Retirée de la vente tant que ses fonctionnalités n'existent pas (ADR-0017).
        on_sale=False,
    ),
}


def required_plan(feature: Feature) -> Plan:
    """Formule la moins chère qui inclut [feature]."""
    return min(
        (spec for spec in PLANS.values() if feature in spec.features), key=lambda s: s.rank
    ).plan


def add_one_month(moment: datetime) -> datetime:
    """Même jour le mois suivant, ramené au dernier jour si besoin (31 jan → 28/29 fév)."""
    year = moment.year + moment.month // 12
    month = moment.month % 12 + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)
