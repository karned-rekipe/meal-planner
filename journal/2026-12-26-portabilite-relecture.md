# 2026-12-26 — Relecture après import

## Contexte
L'import annonçait une vérification sans relire les objets créés ou modifiés.

## Changement
Une relecture vérifie la présence et les champs métier après chaque écriture. Un écart arrête l'import au lieu d'annoncer un résultat vérifié.

## Impact
Les tests couvrent les échecs silencieux en création et en mise à jour. Les références entre domaines et la compensation d'un import partiel restent hors de cette correction.
