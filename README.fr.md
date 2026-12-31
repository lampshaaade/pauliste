# Pauliste

[English](README.md) · **Français**

**Vos invités sont le DJ, un jeton à la fois.**

Pauliste est un juke-box à héberger chez soi pour les soirées. Les invités scannent un code sur la télé, choisissent
un titre sur leur téléphone et dépensent un jeton. Chacun passe à son tour, les titres s'enchaînent en fondu, et le
laptop branché à l'ampli joue le tout pendant que la télé affiche ce qui passe. Ensuite, chacun peut revoir ce qui a
été joué, liker ses titres préférés et repartir avec la playlist.

<img src="docs/images/ecran.gif" alt="Écran TV en action : spectre en direct, puis fondu vers le titre suivant" width="800">

<p>
  <img src="docs/images/invite.png" alt="Page invité : titre en cours et jetons" width="200">
  <img src="docs/images/recherche.png" alt="Page invité : résultats de recherche et file d'attente" width="200">
  <img src="docs/images/hote.png" alt="Page hôte : commandes de lecture et file d'attente" width="200">
  <img src="docs/images/historique.png" alt="Page Historique : titres passés, likes et exports" width="200">
</p>

## Ce que ça fait

**Pour les invités**

- Ni compte ni magasin d'applis : on scanne le QR code, on choisit un pseudo, on cherche ou on colle un lien.
- Une fois sur l'écran d'accueil, Pauliste apparaît dans le menu Partager du téléphone, pour ajouter un titre
  directement depuis Spotify, Deezer ou YouTube (sur iPhone, avec un [raccourci](docs/ios-shortcut.md)).
- Les jetons évitent qu'une seule personne monopolise la musique : 3 au départ, un de plus toutes les 20 minutes,
  5 au maximum. Un titre coûte un jeton.
- Voir où en sont ses titres dans la file, et en retirer un : le jeton est rendu.
- Liker le titre en cours ou un titre passé, revoir tout ce qui a été joué, et repartir avec la liste, même une fois
  la soirée fermée : playlist YouTube, mail prérempli, menu Partager, fichier CSV ou texte.
- La file est équitable : les invités passent chacun leur tour, quel que soit le nombre de titres ajoutés.

**Pour l'hôte**, sur `/host` avec un code PIN

- Pause, avance dans le titre, titre suivant, volume et durée du fondu. Un voyant indique quand le titre suivant est
  chargé : passer fait alors un fondu au lieu d'une coupure.
- Retirer un titre (le jeton est rendu), donner ou retirer des jetons, bloquer ou supprimer un invité, vider la liste des
  invités, fermer la soirée.
- Redémarrer les lecteurs ou Pauliste lui-même si quelque chose reste bloqué : la file, les invités et les jetons sont gardés.
- Mettre Pauliste en veille entre deux soirées : les lecteurs, les téléchargements et l'app s'arrêtent, et `/host` ne garde qu'un
  bouton pour tout rallumer.
- Les titres de plus de 10 minutes (mixes, albums entiers en une vidéo) attendent l'accord de l'hôte. La limite se règle.
- Le même volume d'un titre à l'autre (il faut les deux lecteurs). Chacun est mesuré en entier
  avant de passer : une intro douce reste douce.
- Couper les silences entre les titres, à activer ou non à tout moment : un début vide est sauté (10 s au plus), et le
  fondu part avant que la fin ne s'éteigne (15 s au plus).
- L'historique des soirées passées, avec les mêmes exports.
- Une page de statistiques, `/stats` : une soirée par panneau à faire glisser, et le bilan de toutes les soirées.
- Publier une soirée terminée en collection sur un site Gerbeur (voir [Exporter les playlists](#exporter-les-playlists)).
- Un titre illisible est passé et remboursé, et son invité est prévenu. Si YouTube refuse une vidéo pour de bon (limite
  d'âge, vidéo privée, bloquée dans le pays), elle est passée aussitôt, avec la raison affichée.
- Des playlists de secours prennent le relais quand la file est vide. Leur prochain titre s'affiche partout, avec la
  mention « Auto ».
- Des avertissements si le serveur Subsonic est injoignable, si Spotify est déconnecté au démarrage ou si les
  cookies YouTube ont expiré.

**Sur la télé**, sur `/screen`

- Joue le son et affiche la pochette, le titre, qui l'a ajouté, la suite, le QR code et un spectre en direct.
- Six thèmes au choix.
- Un visualizer à un clic (ou touche `V`, ou depuis `/host`) : le clip officiel du titre, coupé au rythme et transformé, en
  trois styles (deux alternent, le mur de LED se choisit dans `/host`). Sans clip, la pochette passe par les mêmes effets.
- Dans « Options », le visualizer s'ouvre dans sa propre fenêtre, pour un second écran. Sur un second ordinateur,
  `/screen?copie` montre les mêmes images au même moment, sans le son (le PIN est demandé). Sur chacun, `V` passe du thème
  au visualizer et retour, pour cet écran seul. `S` affiche une mire sur tous les écrans, avec le même timecode, et le bip
  là où la musique joue : de quoi accorder l'image et le son.
- Chaque écran a son décalage (« Options », ou les flèches pendant la mire) : films, clips et thème y restent calés sur la
  musique, même avec un projecteur lent.
- Si le laptop se déconnecte, la musique se met en pause et reprend à son retour.

### Sources musicales

| Source | Recherche | Liens partagés | Playlists de secours | Son |
|---|---|---|---|---|
| YouTube / YouTube Music | oui | oui | oui | YouTube |
| Spotify | oui | oui | oui | joué depuis YouTube |
| Deezer | non | oui | non | joué depuis YouTube |
| Subsonic, Navidrome, gonic | oui | liens de partage | oui | votre serveur |
| Un site Gerbeur (`GERBEUR_URL`) | non | non | oui | YouTube et Bandcamp |

Spotify ne fournit plus le son aux lecteurs tiers : Pauliste retrouve le même titre sur YouTube. Spotify et Subsonic
sont facultatifs, YouTube marche sans compte. Pour un titre sans pochette, Pauliste la demande à votre serveur
Subsonic, sinon à la recherche publique de Deezer.

## Installation

Il faut une machine avec Docker (un petit serveur, un NAS ou le laptop lui-même) et, pour que les
invités s'y connectent depuis leur téléphone, une adresse en **HTTPS** : l'installation sur l'écran d'accueil et le
partage depuis les applis l'exigent.

```bash
git clone https://github.com/lampshaaade/pauliste.git && cd pauliste
cp deploy/pauliste.env.example pauliste.env
cp deploy/mopidy.env.example mopidy.env    # facultatif : Spotify, Subsonic
```

Dans `pauliste.env`, remplir au minimum :

| Variable | Rôle |
|---|---|
| `PARTY_CODE` | Code de la soirée, contenu dans le QR code. Le changer coupe l'accès aux anciens invités. |
| `HOST_PIN` | Code de la page `/host`. |
| `COOKIE_SECRET` | Une longue chaîne aléatoire : `python -c "import secrets;print(secrets.token_hex(32))"` |
| `PUBLIC_URL` | L'adresse publique en HTTPS, par exemple `https://pauliste.example.org`. |

Puis :

```bash
docker compose pull && docker compose up -d
```

**Pour mettre à jour**, relancez la même ligne. Si la version modifie `compose.yml`, faites d'abord `git pull`.
Les images sont construites pour x86-64 (amd64). Sur ARM, ou pour lancer un code modifié, construisez-les
vous-même : `docker compose up -d --build`.

L'app écoute sur `http://127.0.0.1:8000`. Faites pointer votre reverse proxy dessus. Avec Caddy, qui obtient le
certificat tout seul :

```
pauliste.example.org {
    reverse_proxy 127.0.0.1:8000
}
```

Avec Traefik, ajoutez au service `pauliste` le réseau de Traefik et les étiquettes habituelles
(`traefik.http.routers.pauliste.rule=Host(...)`, port `8000`), et retirez la ligne `ports`.

Pour un simple essai sur la machine, sans HTTPS : `PUBLIC_URL=http://localhost:8000` et `SECURE_COOKIES=0`
dans `pauliste.env`.

## Le jour de la soirée

1. Sur le laptop branché à l'ampli et à la télé, ouvrir l'adresse donnée sur `/host` (section « Écran TV »),
   entrer le PIN et choisir « Lancer le son ». Mettre le navigateur en plein écran.
2. Sur `/host`, choisir une playlist de secours et un thème.
3. Les invités scannent le QR code affiché sur la télé.

## Réglages

| Variable | Fichier | Par défaut | Rôle |
|---|---|---|---|
| `TOKENS_INITIAL`, `TOKENS_REFILL_MINUTES`, `TOKENS_CAP` | `pauliste.env` | 3, 20, 5 | Jetons de départ, minutes par jeton, maximum. Aussi sur `/host`. |
| `UI_LANG` | `compose.yml` | fr | Langue de toutes les pages : `fr` ou `en`. Relancer `docker compose up -d` après un changement. |
| `TRACK_MAX_MINUTES` | `pauliste.env` | 10 | Au-delà, un titre attend l'accord de l'hôte (0 = pas de limite). Sert au premier démarrage, puis se règle sur `/host`. |
| `RADIO_URL` | `compose.yml` | vide | Une adresse à part pour la page radio, par exemple `https://radio.example.org`, envoyée par le reverse proxy vers la même app. Seule la radio y répond. Sans elle : `PUBLIC_URL/radio`. |
| `RADIO_OPEN` | `compose.yml` | 0 | `1` : l'adresse de la radio suffit pour écouter, sans lien d'invitation. Toute personne qui la trouve peut alors faire jouer la musique. |
| `AUDIO_BUFFER_S` | `pauliste.env` | 1.5 | Réserve de son sur le laptop, en secondes. Plus = moins de coupures, plus de retard. |
| `FALLBACK_URIS` | `pauliste.env` | vide | Playlists de secours au démarrage. Plus simple : les choisir sur `/host`. |
| `GERBEUR_URL` | `pauliste.env` | vide | Adresse d'un site Gerbeur, où l'on partage des liens musicaux : ses playlists publiques peuvent servir de playlists de secours. Les titres YouTube et Bandcamp sont joués directement, les autres cherchés sur YouTube. |
| `GERBEUR_MCP_URL` | `pauliste.env` | vide | Adresse MCP de votre compte sur un site Gerbeur, avec droit d'écriture. Une fois la soirée fermée, `/host` peut l'y publier en collection publique : titres des invités, toute la soirée ou titres likés. À garder secrète, elle ouvre votre compte. |
| `SUBSONIC_URL`, `SUBSONIC_USER`, `SUBSONIC_PASSWORD` | **les deux** | vide | Serveur Subsonic, Navidrome ou gonic. `mopidy.env` pour la musique, `pauliste.env` pour les pochettes, les liens de partage et les avertissements. |
| `NAVIDROME_URL`, `NAVIDROME_USER`, `NAVIDROME_PASSWORD` | **les deux** | vide | Serveur Navidrome utilisé en même temps que le précédent. Les invités cherchent dans les deux comme dans une seule bibliothèque ; un titre présent des deux côtés est joué depuis Navidrome. Seules les playlists visibles par ce compte sont proposées en secours. |
| `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` | `mopidy.env` | vide | Identifiants Mopidy-Spotify ([à obtenir ici](https://mopidy.com/ext/spotify/#authentication)). |
| `YOUTUBE_CACHE_MB` | `mopidy.env` | 250 | Cache YouTube par lecteur, en Mo (0 = sans limite). Les plus anciens téléchargements partent en premier ; ceux des 7 dernières heures restent. |
| `CLIPS_MB` | `mopidy.env` | 3000 | Clips (1080p, 10 à 150 Mo chacun) gardés pour le visualizer, en Mo (0 = pochettes seulement). Téléchargés seulement quand il est allumé. |
| `SCENES_DIR` | `compose.yml` | vide | Un dossier de films à toi pour le visualizer, voir [Scènes](#scènes). |
| `IOS_SHORTCUT_URL` | `pauliste.env` | vide | Raccourci iPhone pour partager depuis Spotify ou Deezer, voir [docs/ios-shortcut.md](docs/ios-shortcut.md). |

### Scènes

Les titres sans clip peuvent montrer des scènes à toi, coupées sur le rythme : trois films par titre, au repos pendant les
dix suivants. Rien n'est fourni : mets tes films dans un dossier, avec leur liste, et monte-le en lecture seule.

```
scenes/plans.json        [{"id": "mon-film", "shots": [[0.1, 4.5, 0.8, 1, 0.5]], "vif": [12.5]}]
scenes/films/mon-film.mp4
```

Un plan, c'est son début et sa fin (s), son mouvement (0 à 1), un gain pour les images sombres, et l'endroit de l'action
(0 à gauche, 1 à droite). `vif` dit à quel point chaque plan bouge, par rapport aux autres. Deux films de même `"family"`
ne passent jamais sur le même titre. Dans `compose.yml`, mets `SCENES_DIR: /scenes` et ajoute le volume
`./scenes:/scenes:ro`. Les films ne sont envoyés qu'à un écran qui a donné le PIN, jamais à un invité. Chaque écran garde
les suivants d'avance (1,5 Go au plus, ou tous dans « Options »).

### Compte YouTube (facultatif)

Sans compte, YouTube peut finir par bloquer une adresse IP qui télécharge beaucoup (« Sign in to confirm you're not
a bot » dans les journaux de Mopidy). Pour l'éviter, donnez à Mopidy les cookies d'un compte YouTube :

1. Prenez un **compte secondaire**, car YouTube peut suspendre un compte utilisé par un programme. Ouvrez une fenêtre
   de navigation privée, connectez-vous à YouTube, puis allez sur `https://www.youtube.com/robots.txt` dans le même
   onglet. Exportez les cookies de youtube.com au format `cookies.txt` avec une extension comme « Get cookies.txt
   LOCALLY », et fermez aussitôt la fenêtre, sans vous déconnecter. Sinon, YouTube renouvelle les cookies et ceux du
   fichier ne marchent plus.
2. Enregistrez le fichier sous `youtube/cookies.txt`, à côté de `compose.yml`, lisible par l'utilisateur 1000 du
   conteneur, puis lancez `docker compose restart mopidy mopidy-b`.

Ce fichier donne accès au compte : ne le mettez jamais dans git. Les cookies finissent par expirer, et `/host` vous
prévient quand il faut refaire l'export.

### Radio

Allumez-la en bas de `/host` pour écouter la soirée sur plusieurs postes à la fois, jusqu'à 20 auditeurs :
- sur la page radio : l'écran TV avec un bouton « Écouter », pensée aussi pour les téléphones, où le son continue en
  arrière-plan. Envoyez son lien d'invitation depuis `/host` : vos amis l'ouvrent une fois et écoutent ; ajouter un
  titre demande le code de la soirée ;
- sur `/screen`, avec « Écouter la radio » (sans PIN) ;
- dans VLC, un lecteur réseau ou une appli de radio, avec le lien `.m3u` affiché sur `/host` et `/screen`.

C'est un flux MP3 à 160 kbit/s, quelques secondes derrière le laptop. Le lien contient une clé qui permet seulement
d'écouter ; changer `PARTY_CODE` l'annule. Radio allumée, la musique joue tant que quelqu'un écoute, même sans le
laptop ; elle est éteinte par défaut. À garder entre amis : une radio publique demande des droits de diffusion.

La page radio a des boutons Pause et Stop et un réglage du volume. Après une pause, l'écoute reprend au même endroit (le serveur
garde les 30 dernières minutes, environ 40 Mo de mémoire) et un bouton ramène au direct. Stop ne garde rien : on repart en direct.

### Exporter les playlists

Tout ce qui est joué est gardé dans `history.db`, dans le volume de données de l'app. Les titres passés avec « Passer »
n'y sont pas, et une nouvelle soirée commence après six heures sans musique. Le bouton YouTube ouvre des liens qui
marchent sans compte (50 titres par lien) ; les titres de votre bibliothèque sont d'abord cherchés sur YouTube.

Pour que l'hôte puisse enregistrer une soirée dans une vraie playlist, non répertoriée, décommentez la ligne `youtube`
du service `pauliste` dans `compose.yml`. L'app se sert alors du `cookies.txt` ci-dessus pour **écrire** sur ce compte,
par la même requête non officielle que la page de YouTube Music : là encore, prenez un compte secondaire.

Avec `GERBEUR_MCP_URL`, `/host` publie aussi une soirée fermée sur un site Gerbeur, au nom de l'hôte. Trois choix, chacun
avec sa collection : les titres des invités, toute la soirée ou les titres likés. Un titre absent du site y est d'abord
posté, publiquement : il apparaît dans le fil de tout le monde. Il est rangé dans une catégorie du site : celle que les
membres ont choisie pour le même artiste, sinon d'après MusicBrainz ou iTunes, qui reçoivent alors l'artiste et le titre.
Dans le doute, il reste sans catégorie. Relancer complète la même collection, sans doublon.

### Variantes

- **Un seul lecteur**, si la machine est modeste : retirez le service `mopidy-b` et les variables `MOPIDY_URL_B` et
  `AUDIO_SOURCE_B` de `compose.yml`. Les titres s'enchaînent alors sans fondu.
- **Le son par la carte son de la machine** plutôt que par le navigateur, par exemple un Raspberry Pi avec un DAC
  USB : `AUDIO_OUTPUT=alsa` et `ALSA_DEVICE` pour Mopidy, avec `devices: ["/dev/snd:/dev/snd"]`, un seul lecteur, et
  sans `AUDIO_SOURCE` pour l'app.

## Comment ça marche

```
téléphones ──HTTPS──► reverse proxy ──► pauliste ◄── son ── mopidy, mopidy-b
                                           │
laptop + ampli + télé ◄──── son + écran ───┘
```

| Conteneur | Rôle |
|---|---|
| `pauliste` | L'app web (Python, FastAPI) : invités, jetons, file et pages. Mélange le son des deux lecteurs et l'envoie au laptop. |
| `mopidy`, `mopidy-b` | Deux lecteurs [Mopidy](https://mopidy.com) (YouTube, Spotify, Subsonic) qui se relaient : l'un joue pendant que l'autre charge le titre suivant. Jamais exposés. |

## Développement

```bash
uv sync
uv run pytest                                   # tests de l'app
node --test "tests/js/*.test.mjs"               # tests du lecteur dans le navigateur
uv run python scripts/dev_server.py --browser   # démo sans Mopidy : http://localhost:8000/?code=demo, PIN 1234
uv run python scripts/dev_server.py --browser --decks   # idem, avec deux lecteurs et les fondus
```

Sans fichiers audio dans `data/demo-audio` (`.m4a`, `.mp3`, `.opus`), la démo est muette et accélérée.
Avec `--browser`, seule la page `/screen` produit du son.

## Licence et crédits

Code sous licence [MIT](LICENSE). Les pochettes visibles sur les captures appartiennent à leurs ayants droit et ne
servent qu'à montrer l'app.

- Police [Figtree](https://github.com/erikdkennedy/figtree), licence SIL Open Font License ([texte](pauliste/static/fonts/OFL.txt)).
- Icônes [Lucide](https://lucide.dev), licence ISC.
- Lecture par [Mopidy](https://mopidy.com) avec Mopidy-YouTube, Mopidy-Spotify et Mopidy-Subidy.
- Mise en forme des pages guidée par [unslop](https://github.com/heydamir/unslop) de Damir Sokolovsky, CC BY 4.0.
