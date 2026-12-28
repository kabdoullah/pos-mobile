---
description: Crée un module FastAPI et ses tests sous app/modules et tests.
argument-hint: "[nom_du_module] [premier cas d’usage]"
---

# /new-module

1. Déduire de `$ARGUMENTS` le nom anglais en `snake_case` et le premier cas d’usage.
   Vérifier que le module n’existe pas. Clarifier seulement les informations manquantes.
2. Lire les règles de conventions, sécurité et isolation dans `.claude/rules/`.
   Comparer à `app/modules/stores/`. Définir la route, son contrat et sa permission.
3. Créer `app/modules/<nom>/__init__.py` et les couches nécessaires au cas d’usage
   (`router.py`, `schemas.py`, `service.py`, `repository.py`, `models.py`).
   Réutiliser les erreurs de `app/core/exceptions.py`. Ne pas publier de route factice.
4. Enregistrer le routeur dans `app/main.py` sous `api_v1_prefix`. Pour une route métier
   de boutique, injecter `TenantDbSession` et déclarer `permission(Permission.X)`.
   Vérifier les rôles et les restrictions de formule. Si des modèles sont ajoutés,
   les importer dans `alembic/env.py` et prévoir la migration correspondante.
5. Écrire les tests dans `tests/test_<nom>.py` ou le dossier de tests du module.
   Couvrir succès, validation, refus et isolation entre boutiques. Inclure
   `tests/test_permissions.py` dans les vérifications. Suivre les précautions de
   `/check-quality`, puis résumer les fichiers, tests et étapes restantes.
