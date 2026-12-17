# 2026-12-17 — Idempotence des personnes du foyer

## Contexte

La reprise de l’onboarding peut rejouer une création MCP après une interruption. Une requête strictement identique ne doit pas créer une seconde personne.

## Changement

La création reconnaît désormais une personne ayant les mêmes attributs de saisie, sans tenir compte de la casse du nom et de la couleur, et retourne l’entité existante. Deux homonymes qui diffèrent par au moins un attribut restent distincts.

## Impact

Le contrat REST et MCP devient idempotent pour un rejeu identique. Aucun schéma, port, secret ni format persistant ne change.
