"""Rôles et permissions des membres d'une boutique (ADR-0021).

Code pur, sans import de module : la matrice est déclarée une seule fois ici.
Une route déclare sa permission avec `RequirePermission` (core/dependencies.py) ;
le rôle est relu en base à chaque requête. L'app ne reçoit que la liste des
clés accordées au membre, jamais la matrice.
"""

from enum import StrEnum


class Role(StrEnum):
    """Rôle d'un membre dans sa boutique (type PostgreSQL member_role)."""

    OWNER = "owner"
    MANAGER = "manager"
    CASHIER = "cashier"


class Permission(StrEnum):
    """Action protégée, accordée par rôle (§8.1 du document de conception)."""

    CATALOG_VIEW = "catalog.view"
    CATALOG_EDIT = "catalog.edit"
    SALES_CREATE = "sales.create"
    SALES_VIEW_ALL = "sales.view_all"
    # Ses propres ventes du jour (caissier, phase 6) ; view_all les inclut.
    SALES_VIEW_OWN = "sales.view_own"
    RETURNS_CREATE = "returns.create"
    CASH_OPEN = "cash.open"
    CASH_CLOSE = "cash.close"
    CASH_MOVEMENT = "cash.movement"
    CASH_VIEW = "cash.view"
    STOCK_ADJUST = "stock.adjust"
    STORE_VIEW = "store.view"
    STORE_SETTINGS = "store.settings"
    SUBSCRIPTION_MANAGE = "subscription.manage"
    MEMBERS_MANAGE = "members.manage"
    DEVICES_ENROLL = "devices.enroll"
    DEVICES_REVOKE = "devices.revoke"
    ACCOUNT_MANAGE = "account.manage"
    STORE_DELETE = "store.delete"
    # Opérations à vérifier (fenêtres hors ligne, phase 6b), puis journal (phase 9).
    ACTIVITY_VIEW = "activity.view"


_CASHIER = frozenset(
    {
        Permission.CATALOG_VIEW,
        Permission.SALES_CREATE,
        Permission.SALES_VIEW_OWN,
        Permission.CASH_OPEN,
        Permission.CASH_CLOSE,
        Permission.STORE_VIEW,
    }
)
_MANAGER = _CASHIER | {
    Permission.CATALOG_EDIT,
    Permission.SALES_VIEW_ALL,
    Permission.RETURNS_CREATE,
    Permission.CASH_MOVEMENT,
    Permission.CASH_VIEW,
    Permission.STOCK_ADJUST,
    Permission.ACTIVITY_VIEW,
}

# Jeton d'appareil seul (sans session d'opérateur ni mot de passe récent) dans une
# boutique qui a des employés actifs (phase 7b, §7.3) : pousser la file, dont
# chaque opération porte un auteur contrôlé avec SA permission, et recevoir les
# changements. Tout le reste exige une session d'opérateur.
DEVICE_ONLY_PERMISSIONS: frozenset[Permission] = frozenset(
    {
        Permission.SALES_CREATE,
        Permission.RETURNS_CREATE,
        Permission.CASH_OPEN,
        Permission.CASH_CLOSE,
        Permission.CASH_MOVEMENT,
        Permission.CATALOG_VIEW,
        Permission.STORE_VIEW,
    }
)

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.OWNER: frozenset(Permission),
    Role.MANAGER: frozenset(_MANAGER),
    Role.CASHIER: _CASHIER,
}


def permissions_for(role: str | None) -> frozenset[Permission]:
    """Permissions d'un rôle ; aucune pour un rôle inconnu ou absent."""
    try:
        return ROLE_PERMISSIONS[Role(role)] if role is not None else frozenset()
    except ValueError:
        return frozenset()
