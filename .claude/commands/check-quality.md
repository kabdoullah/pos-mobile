---
description: Vérifie le diff du backend avant un commit et signale les contrôles manquants.
disable-model-invocation: true
---

# /check-quality

Depuis la racine de `pos-mobile`, examiner `git status --short`, `git diff` et
`git diff --cached`. Distinguer les changements de la tâche des modifications préexistantes.

1. Pour le code Python, exécuter `make format` puis `make lint` et `make type-check`.
   Le formatage porte sur tout le dépôt. Si des modifications étrangères risquent d’être
   réécrites, limiter Ruff aux fichiers de la tâche et signaler cette restriction.
2. Pour les hooks ou leurs réglages, exécuter `python3 .claude/tests/test_hooks.py`.
3. Avant tout pytest, vérifier sans afficher de secret que la cible effective de
   `DATABASE_URL` est locale et que `pos_test` peut être recréée. La fixture de
   `tests/conftest.py` la supprime même pour un seul test. Si la cible est incertaine,
   sauter les tests concernés et le signaler. Pour le backend, lancer `make test`.
4. Pour une migration, appliquer la procédure de `.claude/rules/migrations-safety.md`
   sur une base jetable distincte. Ne jamais rétrograder une base partagée.
5. Relire le diff, lancer `git diff --check` et `git diff --cached --check`. Distinguer
   succès, échecs et contrôles omis. Proposer un message Conventional Commits si tout passe.
   Ne pas modifier l’index ni créer de commit avec cette commande.
