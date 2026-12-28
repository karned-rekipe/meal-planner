# 2026-12-28 — Nettoyage après annulation d'une réception

## Contexte
Une annulation asynchrone peut interrompre une réception avant son retour et
laisser son fichier temporaire partiel sur disque.

## Changement
Le nettoyage s'applique aussi aux annulations asynchrones et propage toujours
l'annulation. Un transfert terminé reste disponible pour la validation.

## Impact
La réception de portabilité supprime son fichier ou répertoire temporaire lors
d'une annulation ou erreur. Une interruption brutale du processus demande
toujours une politique de stockage et de nettoyage distincte.
