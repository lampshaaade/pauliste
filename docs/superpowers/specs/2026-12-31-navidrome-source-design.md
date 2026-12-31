# Un serveur Navidrome en plus du serveur Subsonic

## But

Pauliste puise dans un serveur Navidrome exactement comme il puise déjà dans le serveur Subsonic
(gonic), les deux en même temps, sans alourdir l'installation.

## Ce que ça donne

- **Invités** : une seule « Bibliothèque », sans nouveau bouton. Elle cherche dans les deux serveurs.
  Un même titre présent des deux côtés n'apparaît qu'une fois, dans sa version Navidrome.
- **Hôte** : les playlists des deux serveurs peuvent servir de secours, avec un filtre « Navidrome »
  à côté de « Subsonic ». Une alerte par serveur, qui dit lequel ne répond pas.
- **Titres Navidrome** : pochettes, liens de partage, volume égalisé, historique, comme pour Subsonic.

## Réglages

`NAVIDROME_URL`, `NAVIDROME_USER`, `NAVIDROME_PASSWORD`, facultatifs, dans `pauliste.env` et
`mopidy.env`. Vides : rien ne change. Les `SUBSONIC_*` gardent leur sens.

## Approches

1. **Seconde instance du greffon Subidy dans les mêmes lecteurs Mopidy (retenue).** Pas de conteneur
   en plus, les deux serveurs sont interrogés en même temps. Coût : une copie adaptée du greffon.
2. **Remplacer gonic par Navidrome.** Aucun code, mais on perd le premier serveur et ses titres.
3. **Un serveur qui fusionne les deux bibliothèques.** Écartée : un service de plus à maintenir.

## Comment

- **Image Mopidy** : à la construction, le greffon `mopidy_subidy` déjà corrigé est copié en
  `mopidy_navidrome`, avec le préfixe d'adresse `navidrome:` et sa section de configuration.
  La construction échoue si le greffon a changé et que la copie n'est plus valable.
- **Démarrage** : Subidy appelle `exit()` quand son serveur ne répond pas au lancement. À corriger
  dans les deux instances, pour qu'un serveur absent n'empêche pas d'utiliser l'autre.
- **Recherche** : un seul appel à Mopidy pour les deux préfixes ; résultats des deux serveurs en
  alternance, car la liste s'arrête à 10 et un serveur cacherait l'autre. Doublon : version Navidrome.
- **App** : chaque titre est rattaché à son serveur par son préfixe (pochettes, partages, volume,
  alertes). Pour l'historique et les statistiques, la source reste `subsonic`.
- **Documentation** : les deux README et les deux fichiers `.env.example`.

## Contraintes et limites

- Les adresses `subidy:` existantes (historique, file, playlists de secours) restent valides.
- Une recherche attend le plus lent des deux serveurs.
- Pauliste ne voit que les playlists accessibles au compte Navidrome utilisé.
- Les liens de partage demandent que le partage soit activé dans Navidrome.

## Hors sujet

Plus de deux serveurs, choix du serveur par les invités, écriture dans Navidrome (favoris, écoutes).

## Vérification

Tests automatiques : recherche et doublons, pochettes, partages, volume, alertes, configuration avec
aucun, un ou deux serveurs, copie du greffon. Puis construction de l'image et essai avec un vrai
Navidrome : recherche, lecture, et démarrage avec un des deux serveurs éteint.

## Laissé au développeur

Le découpage du code et le texte exact des alertes.
