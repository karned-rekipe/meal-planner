# Configuration de la planification

Ce document décrit le contrat de configuration utilisé par `gwel` et par les agents MCP. La configuration active repose exclusivement sur des personnes nommées.

## Invariant métier

- Au moins une personne doit exister avant d'utiliser les écrans de planification.
- Une règle de présence contient de un à vingt `member_ids` connus.
- `headcount` est une donnée dérivée de `member_ids`; il n'est pas accepté dans une écriture de planning.
- Le mode public est toujours `schedule_mode: "members"`.
- Les anciennes données `headcount` peuvent être lues en interne pour compatibilité, mais elles ne pilotent plus le planning actif et doivent être reconfigurées avec des personnes.

## Contrat REST

Toutes les routes sont tenant-aware et utilisent les conventions de `docs/http-conventions.md`. Les mises à jour et suppressions existantes utilisent `If-Match` avec la version exposée par `ETag`.

| Besoin | Méthode et route |
|---|---|
| Lister les personnes | `GET /v1/household-members/` |
| Créer une personne | `POST /v1/household-members/` |
| Modifier une personne | `PUT /v1/household-members/{uuid}` |
| Modifier son avatar | `PUT /v1/household-members/{uuid}/avatar` |
| Supprimer une personne | `DELETE /v1/household-members/{uuid}` |
| Lire zone et présences | `GET /v1/household-schedule/` |
| Définir seulement la zone | `PUT /v1/household-schedule/school-zone` |
| Remplacer les règles de présence | `PUT /v1/household-schedule/` |
| Lister les périodes de vacances | `GET /v1/school-vacation-periods/` |
| Ajouter une période manuelle | `POST /v1/school-vacation-periods/` |
| Synchroniser le calendrier officiel | `POST /v1/school-vacation-periods/sync-official` |
| Modifier une période | `PUT /v1/school-vacation-periods/{uuid}` |
| Supprimer une période | `DELETE /v1/school-vacation-periods/{uuid}` |

Exemple minimal de règle de présence :

```json
{
  "school_zone": "A",
  "schedule_mode": "members",
  "rules": [
    {
      "week_parity": "even",
      "school_period_type": "regular",
      "day_of_week": "monday",
      "meal_slot_code": "dinner",
      "member_ids": ["019b1111-2222-7333-8444-555555555555"]
    }
  ]
}
```

Les valeurs exactes des enums sont publiées dans l'OpenAPI du service. Une mise à jour contenant une personne inconnue est rejetée.

## Outils MCP

L'agent dispose des outils suivants pour couvrir le même périmètre :

- `list_household_members`
- `create_household_member`
- `update_household_member`
- `update_household_member_avatar`
- `delete_household_member`
- `get_household_schedule`
- `set_household_school_zone`
- `update_household_schedule`
- `list_school_vacation_periods`
- `create_school_vacation_period`
- `sync_official_school_vacation_periods`
- `update_school_vacation_period`
- `delete_school_vacation_period`
- `get_tenant_preferences`
- `update_tenant_preferences`

Les outils d'écriture exigent une authentification. Les mises à jour et suppressions prennent `expected_version` pour le verrouillage optimiste.

## Habitudes récurrentes par membre

Une `MemberMealRoutine` décrit une consommation récurrente appartenant à une personne nommée. Elle référence soit une recette Recipe, soit un ensemble d'ingrédients normalisés par UUID. Le nombre de répétitions est explicite et une quantité d'ingrédient absente n'est jamais estimée : la projection courses produit alors un avertissement `to_check`.

Les occurrences ne sont pas copiées durablement dans les items manuels du planning. Elles sont matérialisées sur l'horizon demandé après résolution des présences, avec un UUID déterministe, une provenance `generated`, le membre, la routine et la date. Cette projection rend les recalculs idempotents et garantit qu'un changement de présence, de période ou de routine ne supprime aucun item manuel.

Une exception `skip` est persistée dans la routine pour désactiver une occurrence précise. Sa suppression remet l'occurrence sous calcul automatique. Les modifications d'une routine conservent ses exceptions locales ; un rafraîchissement explicite permet de reprendre les snapshots et libellés détenus par Recipe.

### Contrat REST

| Besoin | Méthode et route |
|---|---|
| Lister les routines | `GET /v1/member-meal-routines/?member_id={uuid}` |
| Créer une routine | `POST /v1/member-meal-routines/` |
| Lire une routine | `GET /v1/member-meal-routines/{uuid}` |
| Modifier une routine | `PUT /v1/member-meal-routines/{uuid}` |
| Supprimer une routine | `DELETE /v1/member-meal-routines/{uuid}` |
| Désactiver une occurrence | `POST /v1/member-meal-routines/{uuid}/exceptions` |
| Restaurer le calcul automatique | `DELETE /v1/member-meal-routines/{uuid}/exceptions/{date}` |
| Rafraîchir la source Recipe | `POST /v1/member-meal-routines/{uuid}/refresh-source` |
| Prévisualiser occurrences et courses | `GET /v1/member-meal-routines/{uuid}/preview?date_from=...&date_to=...` |

Les écritures existantes exigent `If-Match`. La lecture du calendrier expose les occurrences dans `MealSlot.routine_occurrences`, séparément de `MealSlot.items` pour que l'interface puisse les regrouper sans masquer les recettes principales.

### Outils MCP

- `list_member_meal_routines`
- `get_member_meal_routine`
- `create_member_meal_routine`
- `update_member_meal_routine`
- `delete_member_meal_routine`
- `skip_member_routine_occurrence`
- `restore_member_routine_occurrence`
- `refresh_member_meal_routine_source`
- `preview_member_meal_routine`
- `get_meal_calendar`
- `patch_calendar`
- `get_calendar_shopping_projection`

`patch_calendar` applique une liste d'operations `add_item`, `remove_item` ou
`update_item` sur les dates demandees. Contrairement a la modification bornee
d'un `MealPlan`, il etend le calendrier perpetuel lorsqu'une date future n'est
pas encore materialisee. Chaque operation porte son propre `expected_version`
quand elle modifie un item existant ; l'ensemble des operations est applique
atomiquement.

La projection courses agrège les unités compatibles tout en conservant une ligne de provenance `member_routine` par occurrence. Une routine et un item manuel représentant le même besoin restent donc deux intentions traçables. Les unités incompatibles restent séparées et produisent un avertissement.

## Calendrier scolaire officiel

La source par défaut est le jeu de données `fr-en-calendrier-scolaire` du portail open data de l'Éducation nationale. Deux variables permettent de surcharger la source sans stocker de secret :

- `SCHOOL_VACATION_CALENDAR_API_URL`
- `SCHOOL_VACATION_CALENDAR_DATASET`

La durée d'une lecture du calendrier ou d'un aperçu de routine est limitée à 366 jours par défaut afin d'éviter une matérialisation non bornée. Cette limite peut être ajustée avec `MEAL_PLANNER_MAX_CALENDAR_DAYS` (entier strictement positif).

La synchronisation utilise la zone configurée si le payload n'en fournit pas. Par défaut, elle couvre du 1er janvier de l'année courante au 31 décembre de l'année courante + 2.

Pour la plage demandée et la zone choisie, elle :

1. récupère et déduplique les périodes officielles par nom et dates ;
2. crée ou met à jour les périodes officielles ;
3. retire uniquement les périodes officielles devenues obsolètes ;
4. préserve toujours les périodes manuelles ;
5. refuse toute réconciliation si la source renvoie une liste vide.

Une indisponibilité ou une réponse invalide de la source est exposée en REST avec un statut `502` et remonte comme erreur MCP, sans fuite du payload brut du fournisseur.

## Rétroplanning des préparations

Chaque définition de créneau (`meal_slots`) possède une heure locale `local_time` et les préférences du tenant portent un fuseau IANA `timezone`. Les valeurs par défaut restent `12:00` pour `lunch`, `20:00` pour `dinner` et `Europe/Paris`. Une occurrence de recette peut fournir un `service_time` propre qui surcharge l'heure du créneau. Le service résout alors `service_at` en UTC et le restitue sur l'item.

Chaque créneau porte aussi `preparation_minutes`, un entier de 0 à 1440 minutes, utilisé par Gwel pour distinguer la préparation du repas de celle à anticiper. Les anciens créneaux reçoivent 90 minutes à la lecture, sans migration des données. Une mise à jour omettant ce champ conserve la valeur existante du créneau ; une nouvelle définition utilise 90 minutes par défaut. Cette préférence ne modifie pas les tâches calculées ni enregistrées.

Le snapshot détenu par Meal Planner copie les contraintes structurées exposées par Recipe. Une contrainte contient une clé stable, une durée, son type actif ou passif, ses dépendances, son étape source et éventuellement une avance de rappel. Le calcul remonte depuis `service_at` en suivant le graphe de dépendances. Les durées sont des durées écoulées en UTC : une attente de 24 heures reste bien égale à 24 heures lors d'un changement d'heure.

Pour chaque occurrence de recette, les tâches générées ont un UUID déterministe lié au plan, à l'item, à la recette, à la contrainte et au type de tâche. Cette identité rend la réconciliation idempotente et permet de déplacer un repas sans recréer artificiellement ses tâches. Chaque tâche conserve la version et la date du snapshot Recipe qui l'a produite.

Règles de réconciliation :

- une tâche automatique non terminée suit les changements de date, de créneau, d'heure de service, de fuseau et de snapshot ;
- une tâche automatique non terminée disparaît si son occurrence source disparaît ;
- une tâche terminée est conservée comme historique et produit un avertissement si sa source ou sa date calculée change ;
- un horaire ajusté manuellement est conservé tandis que `calculated_scheduled_at` continue de refléter le calcul courant ; l'action de rétablissement retire explicitement cet override ;
- les items manuels et notes du planning ne sont jamais modifiés par la réconciliation ;
- une dépendance absente, un cycle, une heure locale ambiguë ou inexistante bloque uniquement les tâches incertaines et produit un avertissement nécessitant une décision humaine ;
- un délai déjà dépassé produit `insufficient_lead_time` sans inventer un nouvel horaire.

### Contrat REST

| Besoin | Méthode et route |
|---|---|
| Prévisualiser avant ajout | `POST /v1/preparation-tasks/preview` |
| Lister les tâches par période ou statut | `GET /v1/preparation-tasks/` |
| Lister les avertissements | `GET /v1/preparation-tasks/warnings` |
| Terminer, déplacer ou rétablir une tâche | `PATCH /v1/preparation-tasks/{uuid}` |
| Forcer une réconciliation idempotente | `POST /v1/preparation-tasks/reconcile/{meal_plan_uuid}` |

Les deux écritures exigent `If-Match` avec la version du plan. La liste des tâches expose `plan_version` pour fournir ce verrou au client. Les tâches peuvent être demandées avant le début de la période visible du planning : la marinade du mercredi reste donc accessible quand le repas est prévu le jeudi.

### Outils MCP

- `preview_recipe_preparation`
- `list_preparation_tasks`
- `list_preparation_warnings`
- `update_preparation_task`
- `reconcile_preparation_tasks`

Les outils d'écriture exigent l'authentification et un `expected_version`. Les lectures et écritures restent tenant-aware comme les autres surfaces Meal Planner.
