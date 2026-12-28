---
description: Rédige un ADR numéroté au statut Proposé et actualise son index.
argument-hint: "[titre et contexte de la décision]"
---

# /new-adr

1. Lire les ADR 0001 à 0006 dans l’ordre, puis ceux du domaine. Partir de
   `$ARGUMENTS` et demander uniquement le contexte ou la décision qui manque.
2. Lister les fichiers numérotés de `docs/adr/`. Prendre le plus grand numéro
   existant plus un, sur quatre chiffres. Vérifier aussi les entrées de l’index.
3. Utiliser `docs/adr/_template.md` pour créer `docs/adr/NNNN-titre-court.md` en
   kebab-case sans écraser de fichier. Inscrire le statut **Proposé** et la date.
   Conserver les sections du modèle et signaler les points restant à établir.
4. Ajouter la ligne correspondante dans `docs/adr/README.md`, vérifier le lien et
   mentionner tout ADR remplacé. Laisser la décision d’acceptation à l’utilisateur.
