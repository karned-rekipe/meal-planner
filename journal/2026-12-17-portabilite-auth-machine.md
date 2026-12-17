# 2026-12-17 — Authentification machine de portabilité

## Contexte

Le client machine de portabilité possède un scope dédié mais ne porte pas la licence d'un utilisateur. Le contrôle de licence commun bloquait donc les exports et imports pourtant correctement authentifiés.

## Changement

La dépendance dédiée à `/v1/portability/*` réutilise le décodage JWT normal sans exiger la licence utilisateur. Les routes ordinaires conservent leur validation de licence. Un test couvre explicitement cette séparation.

## Impact

Seule la surface machine de portabilité de `meal-planner` est concernée. Les contrôles d'issuer, d'audience, de scope, de tenant et de politique de surface restent actifs.
