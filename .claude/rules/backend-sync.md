---
paths:
  - "app/modules/{sync,activity,attribution}/**/*.py"
  - "app/modules/{sales,returns,inventory,cash_register}/{service,router}.py"
  - "app/core/{attribution,pagination}.py"
  - "tests/modules/{sync,activity,attribution}/**/*.py"
  - "app/modules/devices/service.py"
  - "tests/**/*{sync,attribution,activity,checkpoint,offline}*.py"
  - "tests/test_business_scenarios.py"
  - "docs/mobile/business-handoff.md"
---

# Synchronisation et attribution

- Préserver les contrats de `docs/mobile/business-handoff.md`. Pour les lots de ventes,
  retours et événements, isoler chaque élément avec `begin_nested()`. Conserver les succès
  d’un lot mixte. Pour une vente ou un retour en lot, une session de caisse invisible
  donne un échec réessayable. Distinguer les refus définitifs.
- Vérifier les droits de la route puis l’idempotence de l’opération avant de résoudre
  son auteur. `AttributionService.resolve` contrôle aussi les droits de l’auteur et sa
  session sur l’installation. L’enveloppe `author` ne peut pas élargir les permissions.
  Conserver le traitement des anciens clients (`legacy` ou 426).
- Préserver `record_device_contact`, `device_checkpoints` et `X-Min-Next-Seq`.
  Après désactivation ou révocation, `classify` utilise `device_seq` et les bornes h0/h1
  du serveur. Ignorer l’horloge du téléphone pour ce classement. Conserver `offline_window`
  ou le refus avec anomalie enregistrée hors du point de sauvegarde annulé.
- Catalogue en état complet. Réutiliser `_client_wins` et `_ts_equal` (tolérance de 1 ms)
  et respecter les suppressions logiques. Préserver le curseur et l’ordre des phases de
  `/sync/changes` — catégories, produits, ventes, retours. Conserver le delta `roster`
  lors du renouvellement d’appareil et sur la première page du pull.
- Garder `store_activity_log` immuable. Le flux `GET /activity` réunit événements et
  opérations par `UNION ALL` avec permission et droit de formule. Conserver
  `GET /operations/to-review` pour les anomalies.
- Tester les doublons, lots partiellement refusés, reprises à la frontière de deux
  pages et opérations hors ligne reçues après révocation.
