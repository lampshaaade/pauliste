# Pauliste

**English** · [Français](README.fr.md)

**Your guests are the DJ, one token at a time.**

Pauliste is a self-hosted jukebox for house parties. Guests scan a code on the TV, pick a song on their phone and
spend a token. The queue takes turns between guests, tracks crossfade into each other, and the laptop plugged into
your amp plays it all while the TV shows what's on. Afterwards, everyone can go through what was played, like their
favourites and take the playlist home.

<img src="docs/images/ecran.gif" alt="TV screen in action: live spectrum, then a crossfade to the next track" width="800">

<p>
  <img src="docs/images/invite.png" alt="Guest page: current track and tokens" width="200">
  <img src="docs/images/recherche.png" alt="Guest page: search results and queue" width="200">
  <img src="docs/images/hote.png" alt="Host page: playback controls and queue" width="200">
  <img src="docs/images/historique.png" alt="History page: past tracks, likes and exports" width="200">
</p>

The app speaks English and French: set `UI_LANG: en` in `compose.yml` (French is the default).

## What it does

**For guests**

- No account, no app store: scan the QR code, choose a nickname, search or paste a link.
- Once added to the home screen, Pauliste shows up in the phone's share menu, to add a track straight from
  Spotify, Deezer or YouTube (on iPhone, through a [shortcut](docs/ios-shortcut.en.md)).
- Tokens keep one person from taking over: 3 to start, one more every 20 minutes, 5 at most. A track costs one.
- See where your tracks are in the queue, and take one back: the token is returned.
- Like the current track or any past one, browse everything played during the party, and take the list home, even
  after the party is closed: YouTube playlist, prefilled mail, share menu, CSV or text file.
- The queue is fair: guests take turns, no matter who added the most tracks.

**For the host**, on `/host` with a PIN

- Pause, seek, skip, volume and crossfade length. A light tells when the next track is loaded, so a skip fades
  instead of cutting.
- Remove a track (the token is refunded), give or take tokens, block or delete a guest, clear the guest list, close the party.
- Restart the players or Pauliste itself when something is stuck: the queue, guests and tokens are kept.
- Put Pauliste in standby between parties: the players, the downloads and the app stop, and `/host` only keeps a button to
  turn everything back on.
- Tracks over 10 minutes (mixes, whole albums in one video) wait for the host's approval. The limit can be changed.
- Same volume from one track to the next (needs the two players). Each one is measured as a whole
  before it plays, so a soft intro stays soft.
- Skip silence between tracks, on or off at any time: an empty start is skipped (10 s at most), and the crossfade comes
  before the end dies away (15 s at most).
- History of past parties, with the same exports.
- A statistics page, `/stats`: one party per panel, swipe to change, and the figures of all parties.
- Publish a finished party as a playlist on a Gerbeur site (see [Exporting playlists](#exporting-playlists)).
- An unplayable track is skipped and refunded, and its guest is told. When YouTube refuses a video for good
  (age-restricted, private, blocked in the country), it is skipped at once and the reason is shown.
- Backup playlists take over when the queue is empty. Their next track is shown on every screen, marked "Auto".
- Warnings when the Subsonic server is unreachable, Spotify is offline at startup or the YouTube cookies have expired.

**On the TV**, on `/screen`

- Plays the sound and shows the cover, the title, who added it, what's next, the QR code and a live spectrum.
- Six themes.
- A visualizer, one click away (or the `V` key, or `/host`): the track's official clip cut on the beat and turned into
  moving pictures, in three styles (two take turns, the LED wall is picked in `/host`). Without a clip, the cover gets the same treatment.
- Under "Options", the visualizer opens in a window of its own, for a second screen. On a second computer, `/screen?copie`
  shows the same pictures at the same time, without the sound (it asks for the PIN). On each of them, `V` goes from the
  theme to the visualizer and back, for that screen alone. `S` shows a test card on every screen, with the same timecode,
  and the beep where the music plays: enough to set picture and sound together.
- Each screen has its own offset ("Options", or the arrows on the test card): films, clips and theme stay in time with the
  music there, even with a slow projector.
- If the laptop drops off, the music pauses and picks up when it comes back.
- "Listen to the radio" plays the sound on that page too, on as many devices as you like (see [Radio](#radio)).

### Music sources

| Source | Search | Shared links | Backup playlists | Sound |
|---|---|---|---|---|
| YouTube / YouTube Music | yes | yes | yes | YouTube |
| Spotify | yes | yes | yes | played from YouTube |
| Deezer | no | yes | no | played from YouTube |
| Subsonic, Navidrome, gonic | yes | share links | yes | your server |
| A Gerbeur site (`GERBEUR_URL`) | no | no | yes | YouTube and Bandcamp |

Spotify no longer provides sound to third-party players, so Pauliste finds the same track on YouTube. Spotify and
Subsonic are optional, and YouTube works without an account. Tracks without a cover get one from your Subsonic
server or from Deezer's public search.

## Installation

You need a machine with Docker (a small server, a NAS, or the laptop itself) and, for guests to
connect from their phones, an **HTTPS** address: adding to the home screen and sharing from other apps require it.

```bash
git clone https://github.com/lampshaaade/pauliste.git && cd pauliste
cp deploy/pauliste.env.example pauliste.env
cp deploy/mopidy.env.example mopidy.env    # optional: Spotify, Subsonic
```

Fill in at least these in `pauliste.env`:

| Variable | Purpose |
|---|---|
| `PARTY_CODE` | The party's code, part of the QR code. Changing it locks out earlier guests. |
| `HOST_PIN` | PIN of the `/host` page. |
| `COOKIE_SECRET` | A long random string: `python -c "import secrets;print(secrets.token_hex(32))"` |
| `PUBLIC_URL` | The public HTTPS address, such as `https://pauliste.example.org`. |

In `compose.yml`, set `UI_LANG: en` for the pages in English. Then:

```bash
docker compose pull && docker compose up -d
```

**To update**, run the same line again. When the release changes `compose.yml`, run `git pull` first.
The images are built for x86-64 (amd64). On ARM, or to run modified code, build them yourself:
`docker compose up -d --build`.

The app listens on `http://127.0.0.1:8000`. Point your reverse proxy at it. With Caddy, which gets the certificate
on its own:

```
pauliste.example.org {
    reverse_proxy 127.0.0.1:8000
}
```

With Traefik, add its network and the usual labels to the `pauliste` service
(`traefik.http.routers.pauliste.rule=Host(...)`, port `8000`) and remove the `ports` line.

To try it on one machine without HTTPS, set `PUBLIC_URL=http://localhost:8000` and `SECURE_COOKIES=0` in
`pauliste.env`.

## Party time

1. On the laptop plugged into the amp and the TV, open the address given on `/host` (under "TV screen"), enter the
   PIN and choose "Start the sound". Put the browser in full screen.
2. On `/host`, pick a backup playlist and a theme.
3. Guests scan the QR code on the TV.

## Settings

| Variable | File | Default | Purpose |
|---|---|---|---|
| `TOKENS_INITIAL`, `TOKENS_REFILL_MINUTES`, `TOKENS_CAP` | `pauliste.env` | 3, 20, 5 | Starting tokens, minutes per token, maximum. Also on `/host`. |
| `UI_LANG` | `compose.yml` | fr | Language of all the pages: `en` or `fr`. Run `docker compose up -d` after a change. |
| `TRACK_MAX_MINUTES` | `pauliste.env` | 10 | Longer tracks wait for the host's approval (0 = no limit). Used at first start, then set on `/host`. |
| `RADIO_URL` | `compose.yml` | empty | An address of its own for the radio page, such as `https://radio.example.org`, sent by the reverse proxy to the same app. Only the radio answers there. Without it: `PUBLIC_URL/radio`. |
| `RADIO_OPEN` | `compose.yml` | 0 | `1`: the radio's address is enough to listen, without the invitation link. Anyone who finds it can then keep the music playing. |
| `AUDIO_BUFFER_S` | `pauliste.env` | 1.5 | Sound kept ahead on the laptop, in seconds. More means fewer dropouts and more delay. |
| `FALLBACK_URIS` | `pauliste.env` | empty | Backup playlists at startup. Easier to choose on `/host`. |
| `GERBEUR_URL` | `pauliste.env` | empty | Address of a Gerbeur site, where people share links to music: its public playlists can be backup playlists. YouTube and Bandcamp tracks play directly, others are looked up on YouTube. |
| `GERBEUR_MCP_URL` | `pauliste.env` | empty | Your account's MCP address on a Gerbeur site, with write access. Once the party is closed, `/host` can publish it there as a public playlist: guests' tracks, the whole party or liked tracks. Keep it secret, it opens your account. |
| `SUBSONIC_URL`, `SUBSONIC_USER`, `SUBSONIC_PASSWORD` | **both** | empty | Subsonic, Navidrome or gonic server. `mopidy.env` for the music, `pauliste.env` for covers, share links and warnings. |
| `NAVIDROME_URL`, `NAVIDROME_USER`, `NAVIDROME_PASSWORD` | **both** | empty | A Navidrome server used together with the one above. Guests search both as one library; a track on both plays from Navidrome. Only the playlists this account can see are offered as backup. |
| `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` | `mopidy.env` | empty | Mopidy-Spotify credentials ([get them here](https://mopidy.com/ext/spotify/#authentication)). |
| `YOUTUBE_CACHE_MB` | `mopidy.env` | 250 | YouTube cache per player, in MB (0 = no limit). The oldest downloads go first; the last 7 hours are always kept. |
| `CLIPS_MB` | `mopidy.env` | 3000 | Clips (1080p, 10 to 150 MB each) kept for the visualizer, in MB (0 = covers only). Downloaded only while it is on. |
| `SCENES_DIR` | `compose.yml` | empty | A folder of your own films for the visualizer, see [Scenes](#scenes). |
| `IOS_SHORTCUT_URL` | `pauliste.env` | empty | iPhone shortcut for sharing from Spotify or Deezer, see [docs/ios-shortcut.en.md](docs/ios-shortcut.en.md). |

### Scenes

Tracks without a clip can show scenes of your own, cut on the beat: three films per track, resting for the next ten.
Nothing is supplied: put your films in a folder, with their list, and mount it read-only.

```
scenes/plans.json        [{"id": "my-film", "shots": [[0.1, 4.5, 0.8, 1, 0.5]], "vif": [12.5]}]
scenes/films/my-film.mp4
```

A shot is its start and end (s), its movement (0 to 1), a gain for dark pictures, and where the action is (0 left, 1 right).
`vif` is how lively each shot is, compared with the others. Two films with the same `"family"` never share a track.
In `compose.yml`, set `SCENES_DIR: /scenes` and add the volume `./scenes:/scenes:ro`. The films are only sent to a screen
that gave the PIN, never to a guest. Each screen keeps the next ones ahead (1.5 GB at most, or all of them under "Options").

### YouTube account (optional)

Without an account, YouTube may end up blocking an IP address that downloads a lot ("Sign in to confirm you're not
a bot" in Mopidy's logs). Giving Mopidy the cookies of a YouTube account avoids it:

1. Use a **secondary account**, as YouTube may suspend an account used by a program. Open a private browsing window,
   sign in to YouTube, then go to `https://www.youtube.com/robots.txt` in the same tab. Export the youtube.com
   cookies as `cookies.txt` with an extension such as "Get cookies.txt LOCALLY", and close the window right away
   without signing out. Otherwise YouTube renews the cookies and the exported ones stop working.
2. Save the file as `youtube/cookies.txt`, next to `compose.yml`, readable by user 1000 of the container, then run
   `docker compose restart mopidy mopidy-b`.

This file gives access to the account: never commit it. Cookies expire after a while, and `/host` tells you when it
is time to export them again.

### Radio

Turn it on at the bottom of `/host` to hear the party in several places at once, up to 20 listeners:
- on the radio page: the TV screen with a "Listen" button, made for phones too, where the sound goes on in the background.
  Send its invitation link from `/host`: friends open it once and listen; adding a track
  asks for the party code;
- on `/screen`, with "Listen to the radio" (no PIN needed);
- in VLC, a network player or a radio app, with the `.m3u` link shown on `/host` and `/screen`.

It is an MP3 stream at 160 kbit/s, a few seconds behind the laptop. The link holds a key that only allows listening;
changing `PARTY_CODE` cancels it. While the radio is on, the music plays as long as someone listens, even without the
laptop; it is off by default. Keep it among friends: a public radio needs broadcasting rights.

The radio page has Pause and Stop buttons and a volume slider. After a pause, it goes on where it was (the server keeps the last
30 minutes, about 40 MB of memory) and a button takes you back to the live. Stop keeps nothing: the next start is the live.

### Exporting playlists

Everything played is kept in `history.db`, in the app's data volume. Skipped tracks are left out, and a new party
starts after six hours without music. The YouTube button opens links that work without an account (50 tracks per link);
songs from your own library are looked up on YouTube first.

To let the host save a party as a real, unlisted playlist, uncomment the `youtube` line of the `pauliste` service in
`compose.yml`. The app then uses the `cookies.txt` above to **write** to that account, through the same unofficial
request as the YouTube Music page: once more, use a secondary account.

With `GERBEUR_MCP_URL`, `/host` also publishes a closed party on a Gerbeur site, in the host's name. Three choices, each
with its own playlist: guests' tracks, the whole party or liked tracks. A track the site does not have is posted there
first, publicly: it shows in everyone's feed. It is filed under one of the site's categories: the one members chose for
the same artist, or else from MusicBrainz or iTunes, which are then sent the artist and title. When in doubt, it gets no
category. Publishing again completes the same playlist, without duplicates.

### Variations

- **One player only**, on a modest machine: remove the `mopidy-b` service and the `MOPIDY_URL_B` and
  `AUDIO_SOURCE_B` variables from `compose.yml`. Tracks then follow each other without a crossfade.
- **Sound from the machine's sound card** instead of the browser, such as a Raspberry Pi with a USB DAC:
  `AUDIO_OUTPUT=alsa` and `ALSA_DEVICE` for Mopidy, with `devices: ["/dev/snd:/dev/snd"]`, one player only, and no
  `AUDIO_SOURCE` for the app.

## How it works

```
phones ──HTTPS──► reverse proxy ──► pauliste ◄── sound ── mopidy, mopidy-b
                                       │
laptop + amp + TV ◄── sound + screen ──┘
```

| Container | Role |
|---|---|
| `pauliste` | The web app (Python, FastAPI): guests, tokens, queue and pages. Mixes the two players and streams the result to the laptop. |
| `mopidy`, `mopidy-b` | Two [Mopidy](https://mopidy.com) players (YouTube, Spotify, Subsonic) that take turns: one plays while the other loads the next track. They also download the following YouTube tracks ahead and measure their loudness. Never exposed. |

## Development

```bash
uv sync
uv run pytest                                   # app tests
node --test "tests/js/*.test.mjs"               # browser player tests
uv run python scripts/dev_server.py --browser   # demo without Mopidy: http://localhost:8000/?code=demo, PIN 1234
uv run python scripts/dev_server.py --browser --decks   # same, with two players and crossfades
```

Without audio files in `data/demo-audio` (`.m4a`, `.mp3`, `.opus`), the demo is silent and sped up.
With `--browser`, only the `/screen` page makes sound.

To add a language, copy `pauliste/locales/en.json`, translate the values, and set `UI_LANG` to the file's name. The
tests list missing texts.

## Licence and credits

Code under the [MIT](LICENSE) licence. Album covers in the screenshots belong to their respective owners and are
only there to show the app.

- [Figtree](https://github.com/erikdkennedy/figtree) typeface, SIL Open Font License ([text](pauliste/static/fonts/OFL.txt)).
- [Lucide](https://lucide.dev) icons, ISC licence.
- Playback by [Mopidy](https://mopidy.com) with Mopidy-YouTube, Mopidy-Spotify and Mopidy-Subidy.
- Page design guided by [unslop](https://github.com/heydamir/unslop) by Damir Sokolovsky, CC BY 4.0.
