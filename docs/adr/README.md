# Architecture Decision Records (ADR)

Ce dossier regroupe les décisions d'architecture importantes prises au cours du projet, dans l'ordre chronologique.

## Qu'est-ce qu'un ADR ?

Un ADR est un document court qui trace une décision d'architecture avec son **contexte** (pourquoi on s'est posé la question), la **décision** prise, les **alternatives considérées**, et les **conséquences** acceptées.

Pourquoi écrire des ADRs :

- **Mémoire à long terme** : dans 6 mois, tu te demanderas pourquoi tu as fait tel choix. L'ADR est la réponse.
- **Onboarding** : si quelqu'un rejoint le projet, lire les ADRs lui donne le raisonnement, pas seulement le résultat.
- **Pression sur la rigueur** : écrire un ADR force à clarifier sa pensée avant de coder.
- **Réversibilité explicite** : un ADR peut être marqué comme `superseded` par un autre, sans réécrire l'histoire.

## Liste

| # | Titre | Statut | Date |
|---|---|---|---|
| [0001](0001-monolithe-modulaire.md) | Monolithe modulaire FastAPI | Accepté | 2026-04-29 |
| [0002](0002-multi-tenancy-rls.md) | Multi-tenancy via store_id + Row-Level Security PostgreSQL | Accepté | 2026-04-29 |
| [0003](0003-sync-hybride.md) | Synchronisation hybride événementiel + état | Accepté | 2026-04-29 |
| [0004](0004-auth-email-pin.md) | Authentification email + mot de passe + PIN local | Accepté | 2026-04-29 |
| [0005](0005-stack-flutter-fastapi.md) | Stack Flutter + FastAPI + PostgreSQL 100% open source | Accepté | 2026-04-29 |
| [0007](0007-stock-movements.md) | Traçabilité du stock via un ledger append-only (stock_movements) | Accepté | 2026-08-02 |
| [0008](0008-categories-images-recus.md) | Catégories produit, images (produit + logo) et reçus enrichis | Accepté | 2026-09-27 |
| [0009](0009-prix-achat-remises-marge.md) | Prix d'achat, réductions et marge, instantané dans les ventes | Accepté | 2026-09-27 |
| [0010](0010-retours-clients.md) | Retours clients, remboursement manuel et validation serveur | Accepté | 2026-10-17 |
| [0011](0011-suppression-de-compte.md) | Suppression de compte depuis l'app et purge de la boutique | Accepté | 2026-10-17 |
| [0012](0012-acces-administrateur-plateforme.md) | Accès administrateur plateforme (backoffice) | Accepté | 2026-10-31 |
| [0014](0014-lien-reset-par-le-support.md) | Lien de réinitialisation du mot de passe généré par le support | Accepté | 2026-11-05 |
| [0013](0013-email-obligatoire-verifie.md) | Email obligatoire et vérifié pour la récupération du compte | Proposé | 2026-11-05 |
| [0015](0015-sessions-de-caisse.md) | Sessions de caisse par appareil | Accepté | 2026-11-10 |
| [0016](0016-billetterie-de-caisse.md) | Billetterie de caisse (comptage par coupure) | Accepté | 2026-11-14 |
| [0017](0017-abonnements-paiement-wave-manuel.md) | Abonnements avec paiement Wave manuel | Accepté | 2026-11-26 |
| [0018](0018-hebergement-vps-contabo.md) | Hébergement sur VPS Contabo, PostgreSQL local, DuckDNS | Accepté | 2026-11-27 |
| [0019](0019-membres-appareils-operateurs.md) | Membres, appareils et opérateurs (Ma Caisse Business) | Accepté | 2026-12-04 |
| [0020](0020-pin-des-membres.md) | PIN des membres et sessions d'opérateur (Ma Caisse Business) | Accepté | 2026-12-04 |
| [0021](0021-roles-et-permissions.md) | Rôles et permissions des membres (Ma Caisse Business) | Accepté | 2026-12-05 |
| [0022](0022-premier-pin-sans-ressaisie.md) | Premier PIN sans ressaisie du mot de passe | Accepté | 2026-12-27 |

## Comment écrire un nouvel ADR

1. Copier le template `_template.md` (à créer)
2. Numéroter incrémentalement : si le dernier est `0006`, ton ADR sera `0007-mon-titre.md`
3. Utiliser des kebab-case courts dans le nom de fichier
4. Mettre à jour la table ci-dessus
5. Statut initial : `Proposé` tant que ce n'est pas tranché, puis `Accepté`, `Rejeté`, ou `Superseded by ADR-XYZ`

## Quand écrire un ADR

À écrire pour toute décision qui :

- A un impact long terme et coûte cher à inverser
- Implique un trade-off non trivial
- Sera questionnée plus tard ("pourquoi on a fait X et pas Y ?")
- Concerne la sécurité, la perf, ou l'évolutivité

À ne PAS écrire pour :

- Les choix de bibliothèque mineurs (ex: choix entre 2 packages d'utilitaires)
- Les détails d'implémentation
- Les conventions de style de code (à mettre dans un `STYLE_GUIDE.md` séparé)
