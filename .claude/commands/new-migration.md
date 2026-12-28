---
description: Génère et vérifie une révision Alembic sur une base locale jetable.
argument-hint: "[description de la modification]"
disable-model-invocation: true
---

# /new-migration

1. Préciser le changement à partir de `$ARGUMENTS`, du diff et des modèles concernés.
   Lire `.claude/rules/migrations-safety.md` et `.claude/rules/backend-tenancy.md`.
2. Vérifier les imports de modèles dans `alembic/env.py`. Confirmer sans afficher
   d’identifiants que `DATABASE_URL` vise une base locale jetable à la révision parente.
   L’Alembic local lit ce réglage directement. Le conteneur le remplace au démarrage.
3. Depuis la racine, vérifier l’historique et les têtes avec `make migration-history`
   et `uv run alembic heads`. Générer avec `make makemigration MSG="add invoices"`
   en adaptant ce libellé. Utiliser des mots simples, sans interpoler une saisie brute.
4. Relire tout le fichier créé dans `alembic/versions/`. Écarter les différences hors
   périmètre. Compléter manuellement politiques RLS, droits, triggers, index et inverses
   selon les règles. Ajouter les tests d’isolation si la boutique est concernée.
5. Vérifier le cycle de migration documenté. Présenter le fichier, sa révision parente,
   les risques pour les données, les tests effectués et toute étape non vérifiée.
