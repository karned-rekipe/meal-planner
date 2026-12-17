# 2026-12-17 — Préférences minimales d’onboarding

## Contexte

Le contrat de readiness doit rendre explicites et modifiables la langue, le
fuseau horaire et le système d’unités sans imposer un questionnaire exhaustif.

## Changement

Les préférences tenant portent désormais une locale canonique et un système
d’unités en plus du fuseau et des créneaux existants. Les documents historiques
sont lus avec les valeurs par défaut `fr-FR` et `metric`.

## Impact

Le contrat REST/MCP et le format de portabilité Meal Planner incluent ces deux
champs. Aucune migration destructive n’est requise grâce aux valeurs par défaut.
