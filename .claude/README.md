# Claude Code pour le backend Ma Caisse

Le fichier `CLAUDE.md` à la racine contient les consignes communes. Les règles dans
`.claude/rules/` utilisent `paths`, avec des chemins relatifs à la racine de `pos-mobile`.
Les règles se cumulent quand un fichier correspond à plusieurs sujets.

| Tâche | Règles à consulter | Exemple de fichier |
| --- | --- | --- |
| Module FastAPI ou tests | `backend-conventions.md` | `app/modules/stores/service.py` |
| Identité, rôles, formules | `backend-security.md` | `app/core/permissions.py` |
| Isolation entre boutiques | `backend-tenancy.md` | `app/core/db.py` |
| Montants, stock et caisse | `backend-sales.md` | `app/modules/sales/schemas.py` |
| Lots, attribution et reprise | `backend-sync.md` | `app/modules/sync/service.py` |
| Schéma et migrations | `migrations-safety.md` | `alembic/versions/0001_initial_schema.py` |
| Déploiement et serveur | `backend-deployment.md` | `scripts/deploy-staging.sh` |

Par exemple, une modification de `app/modules/sales/service.py` combine les conventions
Python, les ventes et la synchronisation. Pour une intervention transversale ou une édition
par shell, ouvrir aussi les règles utiles avant d’agir. Les consignes Flutter sont
dans le dépôt `pos-mobile-app`.

## Commandes et audit

| Commande | Usage |
| --- | --- |
| `/new-module` | Créer un module et ses tests, puis le raccorder à l’API |
| `/implement-service` | Implémenter une opération et ses consommateurs |
| `/new-migration` | Générer et vérifier une révision sur une base locale jetable |
| `/new-adr` | Proposer une décision et mettre à jour l’index des ADR |
| `/check-quality` | Contrôler le diff et les tests sans modifier l’index Git |

L’agent `architecture-auditor` examine la conformité du code et compare les options
de conception aux ADR. Il travaille en lecture seule avec `Read`, `Grep` et `Glob`.
Pour rédiger une décision à partir de ses conclusions, utiliser `/new-adr`.

## Hooks et permissions

Lancer Claude Code à la racine de `pos-mobile`. Les hooks dans `settings.json` utilisent
`python3` (3.9 ou plus récent) et lisent l’événement JSON sur l’entrée standard.

- Avant Bash, `hooks/check_command.py` bloque notamment les pushs forcés explicites sur
  `main`, la suppression de volumes Compose, certains `rm` récursifs et les suppressions
  SQL de ventes. Il demande confirmation pour un `reset --hard`, un `DROP TABLE` ou une
  rétrogradation partielle. Un échec du hook bloque Bash. Les commandes ordinaires
  restent soumises aux permissions de Claude Code.
- Après édition, `hooks/auto_format.py` applique les corrections sûres de Ruff puis
  le formatage au seul fichier Python concerné, en respectant les exclusions du projet.
  Ruff vient de `.venv/bin` ou du `PATH`. Un échec est signalé sans annuler l’édition.
- Les permissions personnelles restent dans `settings.local.json`, ignoré par Git.
  Les refus de lecture des fichiers d’environnement visent les outils de fichiers.
  Le filtre Bash est une aide contre les erreurs courantes. Il ne peut pas analyser
  le contenu des scripts appelés ou toutes les expansions du shell.

## Contrôles pratiques

Après `make install`, lancer `python3 .claude/tests/test_hooks.py -v`. Ces tests
utilisent un répertoire temporaire, le vrai Ruff et des événements Bash simulés.
Ils n’appellent ni PostgreSQL ni les commandes contenues dans les événements.

Pour vérifier le chargement des règles dans Claude Code, procéder ainsi.

1. Depuis la racine, ouvrir une nouvelle session Claude Code et consulter `/memory`.
2. Demander la lecture de `app/modules/sales/service.py` puis vérifier les règles chargées.
3. Dans une autre session, lire uniquement une migration. Vérifier le chargement des
   règles de migration et d’isolation.

Consulter la documentation Claude Code sur les [règles](https://code.claude.com/docs/en/memory),
les [hooks](https://code.claude.com/docs/en/hooks) et les [permissions](https://code.claude.com/docs/en/permissions).
