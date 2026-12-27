# ADR-0022 : Premier PIN sans ressaisie du mot de passe

## Statut

Accepté — 27 décembre 2026. Complète ADR-0020 (point 6).

## Contexte

Créer le premier PIN du propriétaire demande une authentification renforcée (`X-Step-Up-Token`, mot de passe, 5 min). À l'inscription, l'app l'obtient avec le mot de passe qui vient d'être tapé, mais ne la garde qu'en mémoire. Si l'app est fermée, ou si la configuration de la boutique dure plus de 5 minutes, le mot de passe est redemandé juste après le choix du PIN (audit, UX-01).

Rappel : à ce stade, il n'y a encore aucun PIN à protéger, et l'appareil vient d'être enregistré avec le mot de passe.

## Décision

`POST /auth/login` avec un appareil renvoie un champ facultatif `first_pin_token` tant que le propriétaire n'a pas de PIN.

- JWT de type `first_pin`, 24 h (`FIRST_PIN_TOKEN_EXPIRE_HOURS`), lié au compte (`sub`), à l'enregistrement de l'appareil (`dev`) et au membre (`mid`).
- Accepté seulement par `POST /members/me/pin/initialize`, dans l'en-tête `X-First-Pin-Token`, à la place de `X-Step-Up-Token` (toujours accepté). Partout ailleurs, son type le fait refuser.
- Sans effet dès qu'un PIN existe : l'écriture reste atomique (`WHERE pin_hash IS NULL`) et répond `409 PIN_ALREADY_SET`.
- Refusé après un changement de mot de passe (`iat` comparé à `users.password_changed_at`). Refusé aussi après la révocation de l'appareil ou une nouvelle connexion : l'enregistrement `dev` n'est plus le même.
- Jamais donné par un renouvellement (`/auth/device/refresh`) ni par `/devices/enroll` : ces routes ne prouvent pas le mot de passe.
- L'app le garde dans le stockage sécurisé, l'efface une fois le PIN créé et à la déconnexion. Absent ou refusé : elle redemande le mot de passe.

Changer un PIN, le remplacer après un oubli, gérer les employés ou révoquer un appareil demandent les mêmes preuves qu'avant.

## Alternatives considérées

### Accepter tout appareil enregistré tant qu'aucun PIN n'existe

Rejetée : une session ancienne ou volée suffirait, sans aucune preuve de mot de passe.

### Allonger l'authentification renforcée

Rejetée : ce jeton permet aussi de révoquer un appareil et de gérer les employés.

### Garder le mot de passe sur le téléphone

Rejetée : dangereux.

## Conséquences

### Positives

- L'inscription se termine sans ressaisir le mot de passe, même reprise plus tard dans la journée.
- Pas de migration. Les apps publiées ignorent le champ ; la nouvelle app fonctionne avec un ancien serveur.

### Négatives

- Risque accepté : pendant 24 h au plus, une personne qui a en main le téléphone déjà connecté, et encore sans PIN, peut en choisir un. Le propriétaire le remplace avec son mot de passe (`PUT /members/me/pin`).

### Neutres

- Un propriétaire qui se reconnecte sans avoir de PIN serveur (migration du PIN à 4 chiffres) en profite aussi.

## Critères qui justifieraient de revisiter cette décision

- Des PIN choisis par une autre personne que le propriétaire pendant ces 24 h.
- Une inscription qui n'aboutit pas dans la journée chez beaucoup de commerçants.
