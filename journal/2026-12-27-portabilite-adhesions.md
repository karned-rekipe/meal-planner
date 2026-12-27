# 2026-12-27 — Associations des personnes portables

## Contexte
Un import ne doit pas créer de lien vers un compte absent ou associer plusieurs personnes au même compte.

## Changement
La simulation inventorie les adhésions référencées par les personnes et refuse les doublons avant écriture.

## Impact
L'orchestrateur compare ces identifiants à l'autorité Tenant Access sans modifier les snapshots de planning.
