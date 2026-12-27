# 2026-12-27 — Reprise du planning dans un foyer neuf

## Contexte
La stratégie de foyer vide refusait les réglages créés automatiquement et un
rejeu après import partiel des données de planning.

## Changement
Le flux et son checksum sont contrôlés avant écriture. Les réglages uniques
peuvent être remplacés en conservant leur identifiant local ; les autres objets
présents doivent former un sous-ensemble identique à l'archive. Les doublons et
liens de comptes incohérents sont refusés avant application.

## Impact
La reprise ne supprime pas d'objet métier et ne remplace que les réglages
uniques prévus. La stratégie reste désactivée dans l'orchestrateur jusqu'à la
validation croisée et l'intégration complète du parcours entre foyers.
