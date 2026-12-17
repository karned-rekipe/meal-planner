# 2026-12-17 — Contrat de portabilité Meal Planner

## Contexte

La portabilité complète d'un tenant exige un contrat public indépendant du
schéma de stockage interne pour préférences, personnes, habitudes, calendrier, vacances et plans de repas.

## Changement

Ajout des routes machine d'export, de simulation et d'import, protégées par le
scope OAuth2 `tenant:portability`, un tenant canonique explicite et un checksum
SHA-256 vérifié avant écriture. Le flux NDJSON conserve les UUID et versions métier. La simulation ne réalise aucune écriture et l'application est rejouable.

## Impact

Nouvelles routes `/v1/portability/*`, schéma `1.0`, tests d'isolation,
d'intégrité et de rejeu. Aucun endpoint utilisateur existant ni schéma MongoDB
n'est modifié.
