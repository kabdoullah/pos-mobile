---
paths:
  - "app/**/*.py"
  - "tests/**/*.py"
  - "scripts/**/*.py"
  - "pyproject.toml"
  - "Dockerfile"
---

# FastAPI et Python

- Partir du contrat HTTP et du test le plus proche. Suivre le parcours depuis
  `app/main.py` et réutiliser les services et schémas Pydantic v2 existants.
- Dans `app/modules/<module>/`, réserver `router.py` au HTTP, `service.py` au métier,
  `repository.py` aux requêtes, `schemas.py` aux DTO Pydantic et `models.py` à SQLAlchemy.
  Pour du nouveau code intermodule, importer uniquement les services et les schémas.
- Typer les signatures avec `X | None` et `dict[str, X]`. Utiliser `async def` pour les
  routes et les opérations d’E/S. Garder les calculs purs synchrones.
- Enregistrer le routeur sous `/api/v1` dans `app/main.py`. Déclarer le statut et le
  modèle de réponse adapté. Réutiliser les alias `Annotated` de `app/core/db.py` et
  `app/core/dependencies.py`, notamment `CurrentUserId` et `CurrentStoreId`.
- Lever les erreurs de `app/core/exceptions.py` et laisser le gestionnaire central les traduire en HTTP.
  Préserver les codes, champs et statuts consommés par le mobile. Éviter `HTTPException` en direct.
- Utiliser `Base` de `app/core/db.py`, les clés UUID v4 et les dates du modèle de référence.
  Conserver les UUID fournis par le client pour les écritures idempotentes.
  Utiliser SQLAlchemy ou des paramètres liés pour les valeurs utilisateur.
- Utiliser `flush()` au besoin et laisser `get_db()` gérer la transaction normale.
  Lors d’un refus, préserver les compteurs de sécurité et les anomalies d’attribution
  sans valider d’écriture métier associée à l’opération refusée.

## Tests

Pytest et pytest-asyncio en mode auto. Avant tout pytest, vérifier sans révéler de secret
que `DATABASE_URL` pointe en local et que `pos_test` est jetable. La fixture de session
de `tests/conftest.py` la supprime puis la recrée, même pour un seul test.
Commencer par les tests ciblés, puis suivre `.claude/commands/check-quality.md`.
Pour une nouvelle route, couvrir succès, refus et validation. Vérifier la réponse JSON
effective, notamment les montants et les codes d’erreur. Pour une table de boutique,
tester l’isolation en lecture et en écriture. Vérifier les permissions avec
`uv run pytest tests/test_permissions.py`. Cible de couverture métier de 70 % via `make test-cov`.
