# 2026-12-29 — Rapport borné des collisions du planning

## Contexte
La simulation accumulait en mémoire toutes les collisions, même si seule une partie est affichée.

## Changement
Le rapport conserve le total exact, limite l'échantillon à 100 et indique explicitement sa troncature. L'empreinte continue de couvrir toutes les données cibles.

## Impact
Le contrat ajoute deux champs compatibles avec l'orchestrateur récent ; aucune donnée n'est modifiée par la simulation.
