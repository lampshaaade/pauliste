# Raccourci iOS « Ajouter à la soirée »

Sur iPhone, une web app ne peut pas apparaître dans le menu **Partager** de Spotify/Deezer.
Le raccourci comble ce manque : il reçoit le lien partagé et ouvre la page de la soirée dans Safari,
qui connaît déjà l'invité (même pseudo, mêmes jetons).

## Fabrication (une fois, sur un iPhone — l'hôte ou un ami)

1. App **Raccourcis** → **+** → nommer le raccourci **Ajouter à la soirée**.
2. Touche **ⓘ** (détails) → activer **Afficher dans la feuille de partage**.
   Types acceptés : **URL** et **Texte** uniquement.
3. Actions, dans l'ordre :
   1. **Encoder en URL** : *Entrée du raccourci*.
   2. **Texte** : `https://pauliste.example.org/share?text=` suivi de la variable *Texte encodé en URL*.
   3. **Ouvrir les URL** : *Texte*.
4. Si aucune entrée : choisir « Continuer » (le raccourci ouvrira simplement la page).
5. Partager le raccourci → **Copier le lien iCloud**.
6. Mettre ce lien dans `IOS_SHORTCUT_URL` (fichier `pauliste.env`) et redémarrer `pauliste`.
   La page invité l'affiche alors aux utilisateurs d'iPhone.

## Côté invité

- Ouvrir le lien iCloud → **Ajouter le raccourci**.
- Dans Spotify / Deezer / YouTube : **Partager** → **Ajouter à la soirée**.
- La première fois, iOS demande d'autoriser l'ouverture de `pauliste.example.org` : **Autoriser**.

> Le raccourci ouvre Safari (qui a les cookies de l'invité), pas l'icône de l'écran d'accueil :
> c'est voulu, l'identité est la même des deux côtés grâce au lien `?k=` de l'icône.
