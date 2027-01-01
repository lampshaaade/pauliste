# Mopidy 4 (Debian 13) for Pauliste: YouTube, Subsonic (gonic), Spotify search.
# Sound: raw PCM on TCP 5556 for the laptop (AUDIO_OUTPUT=browser), or a sound card (alsa).
FROM denoland/deno:bin AS deno

FROM debian:trixie-slim
ENV DEBIAN_FRONTEND=noninteractive
# yt-dlp needs a JavaScript runtime for YouTube
COPY --from=deno /deno /usr/local/bin/deno
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl gettext-base \
    && mkdir -p /etc/apt/keyrings \
    && curl -fsSL https://apt.mopidy.com/mopidy.gpg -o /etc/apt/keyrings/mopidy-archive-keyring.gpg \
    && curl -fsSL https://apt.mopidy.com/trixie.sources -o /etc/apt/sources.list.d/mopidy.sources
# python3-pkg-resources: Subidy still imports it (dropped by recent setuptools)
RUN apt-get update && apt-get install -y --no-install-recommends \
        "mopidy=4.*" mopidy-spotify gst-plugin-spotify gstreamer1.0-tools \
        gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly gstreamer1.0-libav \
        gstreamer1.0-alsa alsa-utils ffmpeg \
        python3-pip python3-setuptools python3-pkg-resources \
    && rm -rf /var/lib/apt/lists/*
# Subidy 1.2.0 only exists as an old .egg that pip cannot install; ytmusicapi: YouTube search
# yt-dlp needs a newer certifi than Debian's: installed beside it (/usr/local wins)
RUN pip3 install --no-cache-dir --break-system-packages --ignore-installed --no-deps "certifi>=2026.10.19" \
    && pip3 install --no-cache-dir --break-system-packages \
        "Mopidy-YouTube==4.0.4" "Mopidy-Subidy==1.1.0" "yt-dlp[default]==2026.12.12" ytmusicapi
COPY bandcamp /tmp/bandcamp
RUN pip3 install --no-cache-dir --break-system-packages --no-deps --no-build-isolation /tmp/bandcamp && rm -r /tmp/bandcamp
COPY patch_mopidy.py /tmp/patch_mopidy.py
RUN python3 /tmp/patch_mopidy.py "$(python3 -c 'import mopidy.core._playback as m; print(m.__file__)')" \
    && python3 -c "import mopidy.core._playback" && rm /tmp/patch_mopidy.py
COPY patch_subidy.py /tmp/patch_subidy.py
RUN python3 /tmp/patch_subidy.py "$(python3 -c 'import mopidy_subidy.subsonic_api as m; print(m.__file__)')" \
    && rm /tmp/patch_subidy.py
# A second library beside Subsonic: the patched Subidy again, under the name "navidrome"
COPY navidrome /tmp/navidrome
RUN python3 /tmp/navidrome/fork_subidy.py "$(python3 -c 'import mopidy_subidy as m; print(m.__path__[0])')" /tmp/navidrome/mopidy_navidrome \
    && pip3 install --no-cache-dir --break-system-packages --no-deps --no-build-isolation /tmp/navidrome && rm -r /tmp/navidrome
COPY patch_spotify.py /tmp/patch_spotify.py
RUN python3 /tmp/patch_spotify.py "$(python3 -c 'import mopidy_spotify.web as m; print(m.__file__)')" \
    && rm /tmp/patch_spotify.py
RUN python3 -c "import mopidy_spotify.backend, mopidy_youtube.backend, mopidy_youtube.apis.youtube_music, mopidy_subidy.backend, mopidy_navidrome.backend, pauliste_bandcamp.backend" \
    && python3 -c "from importlib.metadata import entry_points as e; assert {'bandcamp', 'navidrome'} <= e(group='mopidy.ext').names" \
    && python3 -c "from mopidy_subidy.subsonic_api import SubsonicApi as S; S.raw_song_to_track(None, {'id': '1', 'title': 't'})" \
    && python3 -c "from mopidy_navidrome import SubidyExtension as E, uri; assert E().get_default_config().startswith('[navidrome]') and uri.get_song_uri(1) == 'navidrome:song:1'" \
    && gst-inspect-1.0 spotifyaudiosrc > /dev/null && gst-inspect-1.0 tcpserversink > /dev/null
COPY mopidy.conf.template /etc/mopidy/mopidy.conf.template
COPY entrypoint.sh /entrypoint.sh
COPY asleep.py cache_trim.py clips.py logwatch.py loudness.py /usr/local/bin/
RUN chmod +x /entrypoint.sh && useradd -m -G audio player \
    && mkdir -p /var/lib/mopidy/data /var/lib/mopidy/cache /var/lib/pauliste-status \
    && chown -R player /var/lib/mopidy /var/lib/pauliste-status
USER player
EXPOSE 6680 5555 5556
ENTRYPOINT ["/entrypoint.sh"]
