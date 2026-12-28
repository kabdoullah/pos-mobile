---
paths:
  - "alembic/**"
  - "alembic.ini"
  - "app/modules/**/models.py"
  - "tests/**/*migration*.py"
  - ".claude/commands/new-migration.md"
---

# Migrations Alembic

## Préparer

- Vérifier le modèle, son import dans `alembic/env.py` et l’historique avec
  `make migration-history`. Générer une révision ciblée par fonctionnalité avec
  `make makemigration MSG="description"`. Suivre le format existant `<révision>_<libellé>.py`.
  Vérifier sans afficher sa valeur que `DATABASE_URL` désigne une base locale jetable.
  En ligne de commande, `alembic/env.py` utilise ce réglage directement.
- Relire chaque ligne du diff, les contraintes et le parent de la révision.
  Alembic ne génère pas les règles RLS ni les triggers du projet.
  Voir `alembic/versions/0001_initial_schema.py` et les révisions récentes du module.
- Pour une table tenant directe, ajouter `store_id UUID NOT NULL`, un index et
  `ENABLE ROW LEVEL SECURITY` dans la même migration. Définir `USING` et `WITH CHECK`
  avec le prédicat du projet, puis vérifier les droits de `pos_app`.

```sql
store_id = NULLIF(current_setting('app.current_store_id', true), '')::uuid
```

- Prévoir les triggers applicables, dont `update_updated_at_column()` sur les tables
  modifiables. Préserver l’immuabilité des ventes et la numérotation atomique des reçus.
  Inverser les dépendances dans `downgrade` sans laisser une table active sans RLS.
- Pour une reprise de données, documenter les effets et la réversibilité dans la docstring.
  Préférer du SQL autonome et transactionnel via `op.execute` aux modèles ORM évolutifs.

## Vérifier

Sur une base locale jetable à la révision précédente, appliquer `make migrate`. Pour une
révision réversible, exécuter `uv run alembic downgrade -1` et de nouveau `make migrate`.
Pour une transformation irréversible, documenter et tester la restauration. Tester l’isolation
sous `pos_app` et vérifier que les données existantes restent cohérentes.

Avant la production, suivre `docs/runbook.md` et vérifier la réussite de
`scripts/backup-now.sh` avant le redémarrage de l’API qui exécute les migrations.
