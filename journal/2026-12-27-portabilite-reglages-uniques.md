# 2026-12-27 — Réglages uniques du planning importé

## Contexte
Les préférences et la configuration de présence sont uniques par foyer et leurs
identifiants diffèrent entre le foyer source et le foyer cible. Les considérer
comme de nouvelles entités masquait le remplacement du singleton cible et pouvait
faire échouer la relecture après écriture.

## Changement
La simulation recherche le singleton cible, déclare son remplacement et inclut
son identifiant dans l'empreinte. La relecture compare la configuration métier
en conservant l'identifiant local et en adaptant les références des règles.
Une archive contenant plusieurs exemplaires d'un singleton est refusée.

## Impact
Les stratégies existantes distinguent correctement création, collision et rejeu.
L'import vers un foyer neuf reste désactivé tant que tous les domaines et le
remappage des comptes ne sont pas prêts. Aucun schéma de données n'est migré.
