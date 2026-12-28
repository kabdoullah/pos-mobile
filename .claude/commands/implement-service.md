---
description: Implémente un service FastAPI avec les tests de ses consommateurs.
argument-hint: "[service] [opérations attendues]"
---

# /implement-service

1. Partir de `$ARGUMENTS`, des appels existants et des tests. Préciser les opérations,
   leurs erreurs et les dépendances externes. Vérifier si un service peut être étendu.
2. Lire les règles du domaine, `app/core/config.py` et `app/core/exceptions.py`.
   Placer le métier dans `app/modules/<module>/service.py` et réserver `app/core/`
   aux services transversaux.
3. Présenter le plan des fichiers, des consommateurs et des tests. Justifier toute
   nouvelle dépendance. Après validation, implémenter les E/S asynchrones, conserver
   les calculs purs synchrones et brancher les consommateurs concernés.
4. Tester le chemin nominal et les erreurs. Simuler les services externes et utiliser
   les fixtures du projet pour les accès SQL. Suivre les vérifications de
   `.claude/commands/check-quality.md`, y compris la vérification de la base avant pytest.
5. Résumer les changements, les contrôles réalisés et les limites éventuelles.
