# ADR-0020 : PIN des membres et sessions d'opérateur (Ma Caisse Business)

## Statut

Accepté — 4 décembre 2026. Complète ADR-0019 (phase 4). Remplace la règle « le PIN n'est jamais envoyé au backend » d'ADR-0006 et de `.claude/rules/mobile-conventions.md`.

Conception : `docs/architecture/business-employee-security-design.md`, §6 (décisions DM-1 à DM-6, TD-1, TD-2, TD-8, TD-10, A4).

Point 6 complété par [ADR-0022](0022-premier-pin-sans-ressaisie.md) : autorisation donnée à la connexion pour le premier PIN.

## Contexte

Sur un appareil partagé, chaque personne doit s'identifier. Le PIN actuel est unique par appareil, à 4 chiffres, vérifié seulement en local : il ne permet ni de bloquer durablement la force brute, ni de réinitialiser à distance, ni d'émettre un jeton lié à une personne.

## Décision

1. **PIN à 6 chiffres par membre** (DM-1), refusé s'il est prévisible : règles R1 à R6 (chiffre répété, suite, motif, liste figée, date de l'année en cours ou précédente, 1er janvier et 31 décembre). Une date de naissance d'une autre année reste acceptée. Fonction pure `members/pin_policy.py`, dont l'app garde une copie.
2. **Vérification par le serveur en ligne** (DM-4), **par l'appareil hors ligne** contre un vérificateur local créé après une vérification en ligne réussie (DM-5). Le PIN n'est envoyé qu'à `POST /auth/operator`, `POST /auth/activate`, `POST /members/me/pin/initialize` et `PUT /members/me/pin`, par TLS ; il n'est jamais stocké en clair ni journalisé.
3. **Stockage serveur** : `Argon2id(HMAC-SHA256(PIN_PEPPER, member_id ‖ PIN))` (TD-2). Le poivre est dans le `.env`, jamais en base ni dans les sauvegardes B2 ; l'API refuse de démarrer sans lui en staging et production.
4. **Barème persistant en base** (`pin_failed_count`, `pin_locked_until`) : aucune attente jusqu'à 4 échecs, puis 30 s, 1 min, 5 min, 15 min, 1 h ; bloqué au 10e. Un PIN faux répond **403** `PIN_INVALID` (un 401 ferait rafraîchir le jeton et renvoyer le même PIN) ; pendant une attente, 429 `PIN_LOCKED` ; bloqué, 403 `PIN_BLOCKED`. Limiteurs en mémoire par appareil et par IP en plus.
5. **Activation d'un employé par code** (TD-1) : 8 chiffres, 24 h, usage unique, haché ; effacé après 5 codes faux. Émis par le propriétaire (`POST /members/{id}/pin/reset`, authentification renforcée), qui ne connaît jamais le PIN (DM-3).
6. **Premier PIN du propriétaire** (TD-10, A4) : `POST /members/me/pin/initialize`, avec authentification renforcée, une seule fois (écriture atomique `WHERE pin_hash IS NULL`). **PIN oublié ou bloqué du propriétaire** (A8) : `PUT /members/me/pin` avec l'authentification renforcée à la place du PIN actuel ; le mot de passe est une preuve plus forte que le PIN.
7. **Session d'opérateur** : jeton de 15 min (`mid`, `alv=server`, `cv`, `osid`, `osat`). Renouvelé par `POST /auth/device/refresh` avec `operator_token`, qui recopie `osid` et `osat` ; refusé au-delà de 12 h (`401 OPERATOR_SESSION_EXPIRED`, TD-8). À **chaque requête**, la dépendance commune vérifie aussi, dans la même requête SQL que l'appareil, que le membre est actif et que la version de son PIN (`cv`) n'a pas changé : une réinitialisation, un changement de PIN ou une désactivation coupe la session aussitôt. Pas de table de sessions. Le jeton de step-up porte aussi `mid` : un autre opérateur du même appareil ne peut pas le réutiliser.
8. **Phase 4 : `sub` reste le compte du propriétaire de l'appareil**. Les routes métier ne lisent pas encore le membre : la phase 5 (permissions par rôle) le fera avant que la phase 7 permette de créer des employés.

## Alternatives considérées

### PIN vérifié seulement en local

Rejetée (§6.2 du document) : blocage contournable, vérificateur cassable à diffuser à chaque nouvel appareil, jeton émis sur la seule parole de l'appareil.

### Code d'activation aussi pour le propriétaire

Rejetée (A4) : une étape de plus sans gain, le mot de passe prouve déjà son identité.

### Barème progressif sur le code d'activation

Rejetée : effacer le code après 5 échecs est plus simple et plus strict (10⁸ combinaisons, 5 essais).

## Conséquences

### Positives

- Blocage qui survit aux redémarrages ; réinitialisation à distance ; une copie de la base seule ne permet pas de retrouver un PIN.
- Jeton lié à une personne, vérifiée par le serveur.

### Négatives

- Perdre le poivre invalide tous les PIN : sauvegarde séparée obligatoire (runbook, « Poivre des PIN »). Le changer impose de réactiver chaque membre.
- Le propriétaire doit choisir un nouveau PIN à 6 chiffres à la mise à jour de l'app.
- Un PIN à 6 chiffres reste cassable hors ligne à partir du vérificateur local d'un appareil compromis (§6.6) : la parade est la révocation de l'appareil et la réinitialisation des PIN.

### Neutres

- Un échec local (hors ligne) n'est pas reporté au serveur en v1.

## Critères qui justifieraient de revisiter cette décision

- Fuite du poivre ou d'une sauvegarde de `.env`.
- Besoin d'une authentification forte par personne (clé matérielle, biométrie liée au membre).
