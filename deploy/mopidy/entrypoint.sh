#!/bin/sh
# Render the config from environment variables, then start Mopidy.
set -e
umask 077
: "${MOPIDY_DIR:=/var/lib/mopidy}" "${MOPIDY_TEMPLATE:=/etc/mopidy/mopidy.conf.template}"
# Put to sleep from the host page: nothing starts until it wakes everything up, then this script runs again.
if [ -f "$MOPIDY_DIR/asleep" ]; then
  exec python3 "${ASLEEP:-/usr/local/bin/asleep.py}" "$MOPIDY_DIR/asleep" "$0" "$@"
fi
: "${AUDIO_OUTPUT:=browser}" "${ALSA_DEVICE:=default}"
# Each source is on only when it is configured: an empty Spotify, Subsonic or Navidrome section would stop Mopidy.
[ -n "${SPOTIFY_CLIENT_ID:-}" ] && : "${SPOTIFY_ENABLED:=true}" || : "${SPOTIFY_ENABLED:=false}"
[ -n "${SUBSONIC_URL:-}" ] && : "${SUBSONIC_ENABLED:=true}" || : "${SUBSONIC_ENABLED:=false}"
[ -n "${NAVIDROME_URL:-}" ] && : "${NAVIDROME_ENABLED:=true}" || : "${NAVIDROME_ENABLED:=false}"

# Second output: mono copy for the TV spectrum. It is leaky, so it can never slow down the music.
# async=false: without it, resuming after a pause never restarts the sound.
SPECTRUM="queue leaky=downstream max-size-buffers=50 ! audioconvert ! audioresample ! audio/x-raw,format=S16LE,channels=1,rate=22050 ! tcpserversink host=0.0.0.0 port=5555 sync=false async=false"
case "$AUDIO_OUTPUT" in
  browser) MAIN="audioconvert ! audioresample ! audio/x-raw,format=S16LE,channels=2,rate=48000,layout=interleaved ! tcpserversink host=0.0.0.0 port=5556 sync=true" ;;
  alsa) MAIN="alsasink device=$ALSA_DEVICE" ;;
  *) echo "AUDIO_OUTPUT doit valoir browser ou alsa, pas « $AUDIO_OUTPUT »" >&2; exit 1 ;;
esac
AUDIO_PIPELINE="tee name=t ! queue ! $MAIN t. ! $SPECTRUM"
# Optional YouTube account: cookies exported from a browser, against "confirm you're not a bot".
# Each deck takes its own copy, since yt-dlp rewrites the file while it works.
: "${YOUTUBE_COOKIES:=/etc/pauliste/youtube/cookies.txt}"
YOUTUBE_COOKIEFILE=
if [ -f "$YOUTUBE_COOKIES" ]; then
  if cp "$YOUTUBE_COOKIES" "$MOPIDY_DIR/youtube-cookies.txt" 2>/dev/null; then
    YOUTUBE_COOKIEFILE="$MOPIDY_DIR/youtube-cookies.txt"
    echo "YouTube : compte YouTube utilisé ($YOUTUBE_COOKIES)" >&2
  else
    echo "YouTube : $YOUTUBE_COOKIES illisible (droits du fichier ?), lecture sans compte" >&2
  fi
fi
export MOPIDY_DIR AUDIO_PIPELINE SPOTIFY_ENABLED SUBSONIC_ENABLED NAVIDROME_ENABLED YOUTUBE_COOKIEFILE

envsubst < "$MOPIDY_TEMPLATE" > "$MOPIDY_DIR/mopidy.conf"

# YouTube cache capped (MB per deck, 0 = no cap): the tracks downloaded longest ago go first.
: "${YOUTUBE_CACHE_MB:=250}"
if [ "$YOUTUBE_CACHE_MB" != 0 ]; then
  ( while :; do python3 /usr/local/bin/cache_trim.py "$MOPIDY_DIR/cache/youtube" "$YOUTUBE_CACHE_MB" || true; sleep 600; done ) >&2 &
fi
# Loudness of the downloaded tracks, for Pauliste's volume levelling (it mixes the sound in browser mode only).
if [ "$AUDIO_OUTPUT" = browser ]; then
  python3 /usr/local/bin/loudness.py "$MOPIDY_DIR/cache/youtube" "${STATUS_DIR:-/var/lib/pauliste-status}/loudness" >&2 &
fi
# Music videos for the visualizer, on the first deck only (CLIPS_MB: folder size, 0 = none).
: "${CLIPS_MB:=3000}"
if [ "$AUDIO_OUTPUT" = browser ] && [ "${PAULISTE_DECK:-a}" = a ] && [ "$CLIPS_MB" != 0 ]; then
  python3 /usr/local/bin/clips.py "${STATUS_DIR:-/var/lib/pauliste-status}/clips" "$CLIPS_MB" >&2 &
fi
# Mopidy runs under a watch that tells Pauliste about expired YouTube cookies.
exec python3 "${LOGWATCH:-/usr/local/bin/logwatch.py}" mopidy --config "$MOPIDY_DIR/mopidy.conf"
