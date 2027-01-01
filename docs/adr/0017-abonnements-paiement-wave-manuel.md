# ADR-0017 : Abonnements avec paiement Wave manuel

## Statut

Accepté — 26 novembre 2026

## Contexte

Ma Caisse passe à trois formules : Découverte (gratuite), Starter (2 000 FCFA/mois), Business (4 000 FCFA/mois). Aucune passerelle de paiement n'est intégrée : le commerçant envoie l'argent depuis son application Wave, puis demande la validation dans Ma Caisse. Un administrateur vérifie le transfert et active la formule.

Contraintes :

- le client ne doit jamais pouvoir activer lui-même une formule ;
- une même transaction Wave ne doit jamais activer deux abonnements ;
- l'app fonctionne hors connexion : une restriction ne doit pas faire perdre une opération légitime faite hors ligne ;
- Render gratuit : pas de tâche planifiée fiable pour faire expirer les abonnements ;
- le numéro Wave de réception doit changer sans redéploiement.

## Décision

- **Grille dans le code, une seule source.** `app/modules/subscriptions/plans.py` définit `Plan`, `Feature`, prix (entiers FCFA), rang et fonctionnalités. `GET /subscriptions/plans` l'expose ; l'app n'en garde aucune copie, elle ne connaît que les clés `Feature`.
- **Statut calculé, jamais stocké.** `subscriptions` contient une ligne immuable par période payée (`starts_at`, `expires_at` = même jour le mois suivant). La formule effective à un instant est celle de plus haut rang parmi les périodes qui le couvrent, sinon Découverte. L'expiration est donc automatique, sans tâche planifiée, et ne supprime aucune donnée. Le statut affiché (`free`, `pending`, `active`, `rejected`, `expired`) combine la période en cours et la dernière demande.
- **Demande de paiement** (`payment_requests`, RLS tenant) : formule, montant, numéro de l'expéditeur, référence Wave facultative, date du paiement, justificatif facultatif (ré-encodé en WebP sans métadonnées, stocké en base comme les logos). Le serveur refuse un montant différent du prix de la formule. Une seule demande `pending` par boutique (index unique partiel).
- **Doublons.** Index unique sur `lower(wave_reference)` pour les demandes non rejetées, toutes boutiques confondues : une référence rejetée (faute de frappe) peut être resoumise. `subscriptions.payment_request_id` est unique : une demande n'active qu'une période.
- **Validation admin uniquement.** `POST /admin/payment-requests/{id}/approve|reject`, dans la session admin (ADR-0012). La demande est verrouillée (`SELECT … FOR UPDATE`) : une demande déjà traitée répond 409 `PAYMENT_REQUEST_ALREADY_REVIEWED`. Le commerçant n'a qu'une politique SELECT sur `subscriptions` : même un bug applicatif ne peut pas y insérer depuis une session commerçant. Validation et rejet sont écrits dans `admin_audit_log` dans la même transaction.
- **Début de période.** Immédiat pour une formule supérieure à la formule en vigueur (pas de prorata) ; sinon à la fin de la dernière période payée (renouvellement anticipé, changement vers une formule inférieure), jamais dans le passé.
- **Réglages Wave en base.** `subscription_settings` (ligne unique, RLS : lecture pour tous, mise à jour par l'admin seul), modifiable depuis le backoffice (`PUT /admin/subscription-settings`, journalisé). Numéro vide : la souscription est indisponible (409 `SUBSCRIPTIONS_UNAVAILABLE`).
- **Contrôle serveur des droits.** `SubscriptionService.require(store_id, feature, at)` lève 403 `PLAN_REQUIRED` (`details: {feature, required_plan}`). `at` est l'heure de l'opération pour ce qui est créé hors connexion (retour, mouvement, comptage) : un appareil resté hors ligne n'est pas pénalisé par une expiration survenue avant sa synchro. Cette heure n'est crue que sur 7 jours (`OFFLINE_GRACE`) : au-delà, les droits d'aujourd'hui s'appliquent. Contrôles actuels : retours (`POST /sync/returns`, refus `rejected` / `plan_required`), entrées-sorties de caisse, billetterie à l'ouverture et à la clôture. `GET /sales` est limité à 30 jours en Découverte.
- **Caisse de base gratuite.** Ouvrir et clôturer la caisse reste possible en Découverte, car une vente exige une session ouverte (ADR-0015). Starter débloque la billetterie, les écarts, les entrées-sorties et l'historique des sessions.
- **Synchronisation pour tous.** La synchro des ventes est au cœur de l'app (ADR-0003) ; « sauvegarde cloud » ne fait pas partie de la grille.

## Alternatives considérées

### Statut stocké et tâche d'expiration

Rejetée : Render gratuit n'a pas de cron fiable, et un statut stocké peut diverger des périodes.

### Passerelle de paiement (Wave Checkout, mobile money)

Écartée pour l'instant à la demande du produit. La table `payment_requests` pourra recevoir des demandes validées automatiquement plus tard.

### Contrôle des droits côté app seulement

Rejetée : le client est modifiable. L'app filtre pour l'ergonomie, le serveur décide.

## Conséquences

### Positives

- Aucune migration de données : toutes les boutiques existantes sont en Découverte.
- Historique complet et immuable des périodes et des décisions admin.
- Le numéro Wave change sans déploiement.

### Négatives

- Activation non instantanée : dépend de la disponibilité de l'administrateur.
- Pas de prorata lors d'un passage à une formule supérieure.
- Les fonctionnalités Business (employés, rôles, rapports avancés) et Starter (dépenses, rapports) qui n'existent pas encore sont déclarées mais sans effet tant qu'elles ne sont pas développées.
- Mise à jour du 2026-12-01 : les dépenses et les rapports de ventes restent dans les droits du Starter (`Feature.expenses`, `Feature.sales_reports`) mais ne figurent plus dans ses points forts (`highlights`) tant que les modules n'existent pas. Les points forts Business annoncent encore des fonctionnalités non développées : à traiter après un audit dédié.
- Mise à jour du 2026-12-01 (audit Business) : aucun avantage Business propre n'existe (employés, rôles, suivi par employé et rapports avancés supposent plusieurs utilisateurs par boutique, cf. ADR-0006 et 0015 ; l'assistance prioritaire n'a aucun support). Business est **retiré de la vente** (`PlanSpec.on_sale = False`) : absent de `GET /subscriptions/plans`, nouvelle demande refusée (422, `field: plan`). Sa définition, son prix et ses droits restent dans `plans.py` : une période déjà payée garde ses droits jusqu'à expiration et une demande déjà soumise reste validable par l'admin. Aucun abonnement ni aucune demande Business n'existaient en production au moment du retrait. Remettre en vente quand les employés existeront (nouvelle ADR sur l'authentification multi-utilisateur).
- L'heure d'opération envoyée par un client hors ligne est déclarative : un client modifié peut antidater une opération à une période payée des 7 derniers jours. Risque accepté ; au-delà, refus.

## Critères qui justifieraient de revisiter cette décision

- Volume de demandes trop élevé pour une validation manuelle.
- Intégration d'une passerelle de paiement.
- Besoin de prorata ou de facturation annuelle.

## Amendement — 5 décembre 2026 (Business, phase 7b : déclassement)

- La fin d'une période n'était pas un événement. `MemberService.reconcile_plan` (§9.8, TD-3) en fait un : Business perdu avec des employés actifs → ils passent en `plan_downgrade` (`disabled_at` = fin de la dernière période Business, heure serveur), `stores.members_plan_suspended_at` posé, une incrémentation de `roster_version`, événement `members_plan_suspended` ; retour en Business → seuls les `plan_downgrade` sont réactivés (`members_plan_restored`). Les membres désactivés à la main ne sont jamais touchés.
- Déclencheurs : connexion, refresh d'appareil, `/auth/operator`, `/auth/activate`, toute requête `/sync/*` (avant le classement des opérations), gestion des membres, validation d'un paiement par l'admin ; et une tâche horaire (`python -m app.jobs.reconcile_plans`, cron du compte `deploy`, ADR-0018) pour les boutiques sans activité.
- Verrou de la ligne `stores` après une lecture rapide sans verrou : deux réconciliations concurrentes n'écrivent qu'une fois, et les requêtes sans changement ne prennent aucun verrou.
- `SubscriptionService.allows` et `feature_ended_at` complètent `require` ; `allows` passe par `require`, donc par les mêmes règles (et le même neutralisant de test).

## Amendement — 13 décembre 2026 (Business remis en vente)

- Les employés, les rôles et le suivi par employé existent (ADR-0019 à 0021) : `PlanSpec.on_sale` repasse à vrai pour Business.
- Les rapports avancés et l'assistance prioritaire restent dans ses droits (`Feature.advanced_reports`, `Feature.priority_support`) mais ne figurent plus dans ses points forts (`highlights`) tant qu'ils n'existent pas, comme pour le Starter.
- À déployer en production seulement quand l'app 1.8.1 (17) est disponible sur les deux stores et que `MEMBERS_MIN_APP_BUILD=17` est réglé (runbook, « Lancement de Business en production »).

## Amendement — 1er janvier 2027 (paiement reçu sans demande)

- Un commerçant peut envoyer l'argent sans soumettre la demande dans l'app. L'admin n'avait alors rien à valider. `POST /admin/stores/{id}/payments` enregistre le paiement directement comme validé et crée la période, avec les mêmes règles que la validation (prix serveur, début de période, référence Wave unique).
- L'activation reste réservée à l'admin. `payment_requests` n'a pas de politique INSERT pour l'admin : l'écriture passe par le contexte RLS de la boutique visée, posé pour la transaction. Aucune migration.
- L'UUID est généré par le backoffice et la ligne de la boutique est verrouillée : un envoi rejoué n'active pas un second mois.
- Refus (409 `PAYMENT_REQUEST_PENDING`) tant qu'une demande attend : elle doit être validée ou rejetée elle-même, pour ne pas compter deux fois le même transfert.
- Journal : action `payment_approved`, avec la mention « saisi au backoffice » et la note facultative de l'admin. `user_id` est NULL sur ces paiements.
