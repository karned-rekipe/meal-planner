# 2026-12-28 — Avertissement sur les personnes des repas importés

## Contexte
Les repas conservés peuvent mentionner une personne supprimée du foyer.
Une simulation doit signaler ce cas sans effacer les repas.

## Changement
La simulation compare les personnes des créneaux et éléments de repas avec
les personnes importées et celles déjà présentes dans le foyer cible. Elle
produit un avertissement quand une référence reste absente des deux.

## Impact
Meal Planner : le rapport de simulation change, sans modifier les données ni
autoriser la stratégie d'import dans un foyer neuf. Les vérifications des
références aux recettes et ingrédients restent distinctes.
