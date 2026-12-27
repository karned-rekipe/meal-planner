# 2026-12-27 — Conflit de compte du planning à l'import

## Contexte
Un compte présent dans le foyer cible peut être déjà associé à une personne
différente de celle de l'archive, même si l'archive ne contient pas de doublon.

## Changement
La simulation consulte le propriétaire actuel de chaque association et refuse
le conflit avant écriture. Elle accepte le rejeu de la même personne et échoue
si cette vérification est indisponible.

## Impact
Le contrôle utilise le repository du planning et conserve sa contrainte
d'unicité pour les modifications concurrentes après simulation. Aucune donnée
persistée ni aucun schéma ne sont migrés.
