# 2026-12-27 — Précontrôle du foyer pour l’import

## Contexte
La simulation doit identifier un foyer contenant déjà des données avant que l’orchestrateur ne lance des invitations ou écrive dans un domaine.

## Changement
Le rapport de simulation indique le nombre d’objets présents et si leur contenu autorise un import dans un foyer neuf ou la reprise d’une opération partielle. Les réglages uniques du planning restent remplaçables.

## Impact
La simulation reste sans écriture. L’état peut changer ensuite : l’orchestrateur doit recontrôler les domaines et les services conservent leurs vérifications à l’application.
