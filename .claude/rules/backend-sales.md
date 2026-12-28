---
paths:
  - "app/modules/{sales,returns,cash_register,inventory,catalog,subscriptions}/**/*.py"
  - "app/modules/sync/{service,schemas}.py"
  - "tests/modules/{sales,returns,cash_register,inventory,catalog,subscriptions}/**/*.py"
  - "tests/**/*{sale,return,cash,discount,amount,receipt,catalog,inventory,subscription}*.py"
  - "tests/test_bulk_import_parsing.py"
---

# Montants, ventes et caisse

- Utiliser `decimal.Decimal` dans les schémas Pydantic et les calculs. Si l’entrée est
  textuelle, utiliser `Decimal(texte)`. Éviter tout passage par `float`. Respecter le format
  JSON du contrat mobile et tester la réponse sérialisée. Les prix du catalogue et montants
  de vente sont en PostgreSQL `NUMERIC(12, 2)` via `Mapped[Decimal]` et `Numeric(12, 2)`.
- Réutiliser les validations de `sales/schemas.py` pour les lignes, totaux, remises et
  paiements mixtes. Conserver l’arrondi `ROUND_HALF_UP` au franc des remises en pourcentage
  et la tolérance de validation de 0,01. Tester les limites et les montants fractionnaires.
- Dans `SaleService.create_sale`, retrouver d’abord l’UUID dans la boutique. Si la vente
  existe, la restituer sans réappliquer ses effets. Pour une création HTTP, résoudre ensuite
  l’auteur. Conserver `create_sale_atomic` et conditionner les mouvements de stock à
  `was_created`. Tester un rejeu et deux requêtes concurrentes.
- Ne jamais modifier une vente enregistrée. Gérer les retours séparément. Si un produit
  est absent ou supprimé (`deleted_at`), conserver le nom et les prix historiques avec
  `product_id=None`. Ne pas créer de mouvement pour cette référence absente.
- Pour un retour, verrouiller la vente puis revérifier l’UUID après attente du verrou.
  Tenir compte des quantités déjà retournées avant tout nouveau mouvement de stock.
- Sans `SALES_VIEW_ALL`, limiter `SALES_VIEW_OWN` aux ventes du membre pour la journée
  en cours à Abidjan. Vérifier liste, résumé, détail et reçu, y compris le 404 hors périmètre.
- Une caisse est liée à un appareil (ADR 0015). Vérifier l’appartenance des sessions,
  préserver l’atomicité de la clôture et recalculer le solde côté serveur. Couvrir
  espèces, mobile money, paiements mixtes, mouvements et écarts.
