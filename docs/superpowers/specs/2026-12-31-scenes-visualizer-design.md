# Des scènes en rythme sur l'écran, et une copie synchronisée

## But

Quand un titre n'a pas de clip, le visualizer de `/screen` montre des scènes vidéo fournies par
l'installateur, coupées sur le rythme. On peut le détacher sur un second écran, et le recopier en
même temps sur un second ordinateur, y compris à distance.

## Ce que ça donne

- **Touche V** (ou page hôte) : comme aujourd'hui. Éteint : aucun calcul, aucun téléchargement.
- **Clip ou scènes** : le clip du titre s'il est prêt au début du titre, sinon les scènes, et on n'en
  change plus avant le titre suivant. Sans scènes installées : la pochette, comme aujourd'hui.
- **Détacher** : un bouton ouvre le visualizer dans sa propre fenêtre, à mettre en plein écran
  (double-clic ou F). `/screen` revient alors à son thème. Fenêtre fermée : le visualizer y revient.
- **Copie** : `/screen?copie` sur un autre ordinateur, sans son. PIN demandé la première fois.
- **Options du visualizer**, sur chaque écran et mémorisées par appareil :
  - « Tout garder sur cet appareil » : taille annoncée avant, progression, arrêt, effacement ;
  - décalage son/image, avec la mire sonore et visuelle de réglage (touche S).

## Réglage

`SCENES_DIR`, facultatif : un dossier avec `plans.json` et `films/*.mp4`, monté en lecture seule.
Vide : rien ne change. Aucune vidéo, liste ou titre d'œuvre dans ce dépôt, ni dans ses tests.

## Approches pour la copie

1. **Suivre les ordres de la page maître (retenue).** Chaque écran lit ses propres vidéos. Marche à
   distance et avec peu de données ; petit écart possible.
2. **Envoyer l'image de la maître.** Copie exacte, mais compressée, en retard, et lourde pour la maître.
3. **Mêmes règles et même hasard partout.** La copie n'entend pas le son : elle finirait par diverger.

## Comment

- **Accès** : liste et vidéos exigent le PIN (cookie du lecteur ou de l'hôte), jamais le seul code
  invité. Même règle pour envoyer ou recevoir des ordres. Lecture par morceaux acceptée.
- **Maître** : la page qui joue le son ; à défaut, le premier écran ouvert avec le visualizer. Une
  seule à la fois. Si elle disparaît, une autre reprend au plan suivant.
- **Ordres** : par WebSocket, relayés par le serveur sans être enregistrés. Un ordre porte le film ou
  le clip, la position, l'effet, la couleur et l'instant voulu, à l'heure du serveur. Pour les scènes,
  il part environ une seconde avant, sur le prochain temps prévu. Pour les clips, la position est
  annoncée d'avance et la coupe part au moment du coup de basse.
- **Horloge** : chaque écran mesure son écart avec le serveur par aller-retour. La maître donne aussi
  le retard réel de son son, pour que les barres de la copie tombent au même moment.
- **Fenêtre détachée** : c'est une copie comme une autre. La maître continue de décider sans dessiner.
- **Retard ou coupure** : un film pas prêt est remplacé par un autre des trois films du titre. Sans
  ordre depuis 10 s, la copie continue seule, puis se recale au premier ordre reçu.
- **Cache** : films du titre et du suivant, 1,5 Go au plus. « Tout garder » lève cette limite, après
  avoir vérifié la place libre.
- **Code** : le visualizer actuel garde les clips et les pochettes ; les scènes, les ordres et le
  cache vont dans des fichiers séparés, chargés à la première activation.

## Limites

- Rythme et moments calmes trouvés en direct, sans analyse préalable du titre.
- La page maître doit rester visible : un navigateur ralentit une page cachée.
- Choisir l'écran automatiquement n'existe que dans Chrome ; ailleurs, on déplace la fenêtre.

## Validation

- Tests : accès refusé sans PIN (liste, vidéo, ordres), dossier absent, nom de fichier piégé,
  relais des ordres, changement de maître, aucun téléchargement quand c'est éteint.
- Deux navigateurs côte à côte : écart mesuré entre les coupes, visé sous 50 ms sur le même réseau.
- Coupure du réseau et retour, fenêtre fermée puis rouverte, « tout garder » interrompu puis repris.
- Contrôle anti-fuite avant tout envoi vers le dépôt public.

## Hors sujet

Publier des vidéos, choisir les scènes depuis Pauliste, analyser les titres à l'avance.
