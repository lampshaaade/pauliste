# Pauliste

Un juke-box à jetons pour les soirées. Les invités ajoutent des titres depuis leur téléphone, chacun son tour,
et la musique sort du laptop branché à l'ampli, qui sert aussi d'écran « en ce moment » sur la télé.

<p>
  <img src="docs/images/invite.png" alt="Page invité : solde de jetons et recherche" width="260">
  <img src="docs/images/hote.png" alt="Page hôte : titre en cours, file d'attente, invités" width="260">
</p>
<img src="docs/images/ecran.png" alt="Écran TV : pochette, titre, spectre et titres suivants" width="800">

## Comment ça marche

- **Les invités** scannent le QR code affiché sur la télé, choisissent un pseudo et ajoutent des titres : en cherchant
  dans la page, en collant un lien, ou en partageant directement depuis Spotify, Deezer ou YouTube une fois
  Pauliste installée sur l'écran d'accueil.
- **Les jetons** évitent qu'une seule personne monopolise la musique : 3 au départ, +1 toutes les 20 minutes,
  5 au maximum (réglable). Un titre coûte un jeton.
- **La file est équitable** : les titres passent chacun son tour entre les invités, pas dans l'ordre d'arrivée.
- **Une playlist de secours** prend le relais quand la file est vide, pour qu'il n'y ait jamais de silence.
- **Fondu enchaîné** entre les titres, de 0 à 12 secondes (6 par défaut), grâce à deux lecteurs qui jouent à tour
  de rôle. La fin d'un morceau qui s'éteint doucement lance le fondu plus tôt.
- **L'hôte** pilote tout depuis son téléphone sur `/host` (code PIN) : passer un titre, volume, fondu, retirer un
  titre (le jeton est rendu), donner ou retirer des jetons, bloquer un invité, playlists de secours, fermer la soirée.
- **L'écran** `/screen`, ouvert sur le laptop branché à l'ampli et à la télé, joue la musique et affiche le titre en
  cours, la suite, le QR code et un spectre. Six thèmes au choix. Si le laptop se déconnecte, la musique se met en
  pause et reprend à son retour.

### Sources musicales

| Source | Recherche | Liens partagés | Playlists de secours | Son |
|---|---|---|---|---|
| YouTube / YouTube Music | oui | oui | oui | YouTube |
| Spotify | oui | oui | oui | joué depuis YouTube |
| Deezer | non | oui | non | joué depuis YouTube |
| Subsonic, Navidrome, gonic | oui | liens de partage | oui | votre serveur |

Spotify ne fournit plus le son aux lecteurs tiers : Pauliste retrouve le même titre sur YouTube. Spotify et Subsonic
sont facultatifs, YouTube marche sans compte.

## Architecture

```
téléphones ──HTTPS──► reverse proxy ──► pauliste ◄── son ── mopidy, mopidy-b
                                           │
laptop + ampli + télé ◄──── son + écran ───┘
```

| Conteneur | Rôle |
|---|---|
| `pauliste` | L'app web (Python, FastAPI) : invités, jetons, file, pages invité, hôte et écran. Mélange le son des deux lecteurs et l'envoie au laptop. |
| `mopidy`, `mopidy-b` | Deux lecteurs [Mopidy](https://mopidy.com) (YouTube, Spotify, Subsonic), qui jouent à tour de rôle pour les fondus. Jamais exposés. |

## Installation

Il faut une machine avec Docker (un petit serveur, un NAS, un Raspberry Pi 4 ou le laptop lui-même) et, pour que les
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
docker compose up -d --build
```

L'app écoute sur `http://127.0.0.1:8000`. Faites pointer votre reverse proxy dessus, par exemple avec Caddy, qui
obtient le certificat tout seul :

```
pauliste.example.org {
    reverse_proxy 127.0.0.1:8000
}
```

Avec Traefik, ajoutez au service `pauliste` le réseau de Traefik et les étiquettes habituelles
(`traefik.http.routers.pauliste.rule=Host(...)`, port `8000`), et retirez la ligne `ports`.

Pour un simple essai sur la machine, sans HTTPS : `PUBLIC_URL=http://localhost:8000` et `SECURE_COOKIES=0`
dans `pauliste.env`.

### Réglages facultatifs

| Variable | Fichier | Par défaut | Rôle |
|---|---|---|---|
| `TOKENS_INITIAL`, `TOKENS_REFILL_MINUTES`, `TOKENS_CAP` | `pauliste.env` | 3, 20, 5 | Jetons de départ, minutes par jeton, maximum. Modifiables aussi sur `/host`. |
| `AUDIO_BUFFER_S` | `pauliste.env` | 1.5 | Réserve de son sur le laptop, en secondes. Plus = moins de coupures, plus de retard. |
| `FALLBACK_URIS` | `pauliste.env` | vide | Playlists de secours au démarrage. Plus simple : les choisir sur `/host`. |
| `SUBSONIC_URL`, `SUBSONIC_USER`, `SUBSONIC_PASSWORD` | les deux | vide | Serveur Subsonic, Navidrome ou gonic. |
| `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` | `mopidy.env` | vide | Identifiants Mopidy-Spotify ([à obtenir ici](https://mopidy.com/ext/spotify/#authentication)). |
| `IOS_SHORTCUT_URL` | `pauliste.env` | vide | Raccourci iPhone pour partager depuis Spotify ou Deezer, voir [docs/ios-shortcut.md](docs/ios-shortcut.md). |

Un seul lecteur suffit si la machine est modeste : retirez le service `mopidy-b` et les variables `MOPIDY_URL_B`
et `AUDIO_SOURCE_B` de `compose.yml`. Les titres s'enchaînent alors sans fondu.

Pour faire sortir le son de la carte son de la machine plutôt que du navigateur (Raspberry Pi avec un DAC USB, par
exemple) : `AUDIO_OUTPUT=alsa` et `ALSA_DEVICE` pour Mopidy, avec `devices: ["/dev/snd:/dev/snd"]`, un seul
lecteur, et sans `AUDIO_SOURCE` pour l'app.

## Le jour de la soirée

1. Sur le laptop branché à l'ampli et à la télé, ouvrir l'adresse donnée sur `/host` (section « Écran TV »),
   entrer le PIN et choisir « Lancer le son ». Mettre le navigateur en plein écran.
2. Sur `/host`, choisir une playlist de secours et le thème de l'écran.
3. Les invités scannent le QR code affiché sur la télé.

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

Code sous licence [MIT](LICENSE).

- Police [Figtree](https://github.com/erikdkennedy/figtree), licence SIL Open Font License ([texte](pauliste/static/fonts/OFL.txt)).
- Icônes [Lucide](https://lucide.dev), licence ISC.
- Lecture par [Mopidy](https://mopidy.com) avec Mopidy-YouTube, Mopidy-Spotify et Mopidy-Subidy.
- Mise en forme des pages guidée par [unslop](https://github.com/heydamir/unslop) de Damir Sokolovsky, CC BY 4.0.
