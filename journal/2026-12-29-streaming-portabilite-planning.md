# 2026-12-29 — Index de portabilité Planning

## Contexte

La validation et l'application conservaient les UUID et positions de chaque
objet en mémoire ; les personnes mentionnées dans les repas historiques étaient
également conservées en mémoire jusqu'à la fin de la simulation.

## Changement

Un index temporaire privé suit les identifiants, comptes liés et personnes
historiques ; l'application relit le fichier séquentiellement. Les contrôles
sur les comptes et les avertissements concernant l'historique sont conservés.

## Impact

Les règles de collision et les réponses sont inchangées. Ce changement ne borne
pas la liste des collisions, le rapport des comptes liés, la taille d'un objet
individuel ni les autres services. Le chiffrement des temporaires reste à traiter.
