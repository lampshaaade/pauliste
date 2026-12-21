#!/bin/sh
# Render the config from environment variables, then start Mopidy.
set -e
umask 077
: "${MOPIDY_DIR:=/var/lib/mopidy}" "${MOPIDY_TEMPLATE:=/etc/mopidy/mopidy.conf.template}"
: "${AUDIO_OUTPUT:=browser}" "${ALSA_DEVICE:=default}"
# Each source is on only when it is configured: an empty Spotify or Subsonic section would stop Mopidy.
[ -n "${SPOTIFY_CLIENT_ID:-}" ] && : "${SPOTIFY_ENABLED:=true}" || : "${SPOTIFY_ENABLED:=false}"
[ -n "${SUBSONIC_URL:-}" ] && : "${SUBSONIC_ENABLED:=true}" || : "${SUBSONIC_ENABLED:=false}"

# Second output: mono copy for the TV spectrum. It is leaky, so it can never slow down the music.
# async=false: without it, resuming after a pause never restarts the sound.
SPECTRUM="queue leaky=downstream max-size-buffers=50 ! audioconvert ! audioresample ! audio/x-raw,format=S16LE,channels=1,rate=22050 ! tcpserversink host=0.0.0.0 port=5555 sync=false async=false"
case "$AUDIO_OUTPUT" in
  browser) MAIN="audioconvert ! audioresample ! audio/x-raw,format=S16LE,channels=2,rate=48000,layout=interleaved ! tcpserversink host=0.0.0.0 port=5556 sync=true" ;;
  alsa) MAIN="alsasink device=$ALSA_DEVICE" ;;
  *) echo "AUDIO_OUTPUT doit valoir browser ou alsa, pas « $AUDIO_OUTPUT »" >&2; exit 1 ;;
esac
AUDIO_PIPELINE="tee name=t ! queue ! $MAIN t. ! $SPECTRUM"
export MOPIDY_DIR AUDIO_PIPELINE SPOTIFY_ENABLED SUBSONIC_ENABLED

envsubst < "$MOPIDY_TEMPLATE" > "$MOPIDY_DIR/mopidy.conf"
exec mopidy --config "$MOPIDY_DIR/mopidy.conf"
