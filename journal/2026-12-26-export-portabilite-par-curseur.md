# 2026-12-26 — Export de portabilité Meal Planner par curseur

## Contexte
L'export chargeait des collections complètes avant de transmettre les objets.

## Changement
Les collections MongoDB sont lues progressivement avec un curseur trié ; les préférences et la configuration de présence restent des objets uniques. Le nombre d'objets transmis est comparé au nombre annoncé.

## Impact
Les plans historiques conservent leur filtre de type. La cohérence inter-domaines et la taille des règles regroupées dans la configuration de présence restent à vérifier séparément.

## Validation
Un export depuis MongoDB local de 5 000 plans de test a produit 5 000 lignes en excluant une entrée historique d'un autre type ; le pic mesuré avec tracemalloc est de 0,3 Mio. La base temporaire a été supprimée et son absence vérifiée. Le résultat ne prouve pas la cohérence inter-domaines.
