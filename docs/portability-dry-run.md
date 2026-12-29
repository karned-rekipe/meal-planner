# Simulation de portabilité

Le rapport de simulation comprend `planned.create`, `planned.update` et `planned.unchanged` : les deux premiers sont des changements possibles en cas de fusion. `target_state_sha256` représente les contenus cibles lus lors de l'analyse et permet à l'orchestrateur de détecter un changement avant application, même si la version n'a pas été incrémentée. La simulation ne modifie aucune donnée ; les chiffres sont des estimations liées à cet état, pas une transaction inter-domaines.

`linked_membership_ids` liste les adhésions associées aux personnes importées.
Une adhésion associée à plusieurs personnes est refusée pendant la simulation.
Une association est également refusée si une autre personne du foyer cible
utilise déjà le même compte. La revalidation avant confirmation détecte aussi
un conflit apparu depuis la première simulation ; l'unicité reste imposée par
le stockage en cas de modification concurrente après cette vérification.
L'orchestrateur confronte ces identifiants à l'inventaire du foyer cible : le
planning ne déduit pas lui-même l'identité ni les droits d'un compte.

La simulation signale les personnes mentionnées dans des repas mais absentes
à la fois de l'archive et du foyer cible. Ces références sont conservées afin
de ne pas supprimer l'historique ; une personne répétée est comptée une seule
fois. Ce contrôle ne vérifie pas les références aux recettes ou aux ingrédients.

Les préférences et la configuration de présence sont des singletons : un
singleton existant est une collision même si l'archive utilise un autre UUID.
Le rapport indique l'UUID source et `target_uuid`, l'identifiant local qui sera
conservé. L'empreinte inclut le contenu complet de l'objet cible. Une
seconde entrée du même singleton est refusée, même avec un UUID différent.

La stratégie interne de foyer vide accepte les réglages uniques déjà présents
et les remplace par ceux de l'archive après confirmation. Les autres données
présentes doivent être un sous-ensemble identique à l'archive : toute donnée
supplémentaire ou différente bloque avant écriture. Le flux et ses identifiants
sont validés entièrement avant l'application. Cette reprise ne constitue pas
une transaction entre domaines et reste désactivée par l'orchestrateur tant que
le parcours complet n'est pas prêt.

Pour préparer un import dans un foyer neuf ou la reprise d’une opération, `target_counts` indique les objets présents et `empty_import_ready` précise si leur contenu permet cette stratégie. Ce résultat est un instantané : il doit être revérifié avant écriture. Les réglages uniques du planning peuvent être remplacés ; les médias déjà présents doivent également avoir leurs fichiers intègres.

La réception supprime ses fichiers temporaires si le transfert échoue ou si la tâche est annulée. Une interruption brutale du processus nécessite une politique de nettoyage du stockage temporaire distincte.

Pour les volumes importants, `collision_count` contient le nombre exact de
collisions et `collisions` présente au plus les 100 premières ;
`collisions_truncated` indique si d'autres éléments existent. Le contrôle de
l'état cible reste calculé sur l'ensemble des objets, même non affichés.
