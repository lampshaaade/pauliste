"""The Mopidy container's entrypoint, run with a stub mopidy."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

MOPIDY = Path(__file__).resolve().parent.parent / "deploy" / "mopidy"
SH = shutil.which("sh")
pytestmark = pytest.mark.skipif(not SH, reason="sh introuvable")


def run(tmp_path, **env):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stubs = {
        "mopidy": '#!/bin/sh\necho "started $*"\n',
        "envsubst": '#!/bin/sh\neval "cat <<END_OF_TEMPLATE\n$(cat)\nEND_OF_TEMPLATE"\n',
    }
    for name, text in stubs.items():
        (bin_dir / name).write_text(text, encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)
    r = subprocess.run(
        [SH, (MOPIDY / "entrypoint.sh").as_posix()],
        env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "MOPIDY_DIR": tmp_path.as_posix(),
             "MOPIDY_TEMPLATE": (MOPIDY / "mopidy.conf.template").as_posix(), **env},
        capture_output=True, text=True, timeout=30,
    )
    conf = tmp_path / "mopidy.conf"
    text = conf.read_text(encoding="utf-8") if conf.exists() else ""
    output = next((line for line in text.splitlines() if line.startswith("output = ")), "")
    return r, text, output


def test_default_output_is_the_browser(tmp_path):
    r, text, output = run(tmp_path)
    assert r.returncode == 0 and "started --config" in r.stdout, r.stderr
    assert "port=5556 sync=true" in output and "alsasink" not in output
    assert "port=5555 sync=false async=false" in output
    assert "${" not in text


def test_alsa_output_uses_the_sound_card(tmp_path):
    r, _, output = run(tmp_path, AUDIO_OUTPUT="alsa", ALSA_DEVICE="plughw:CARD=X,DEV=0")
    assert r.returncode == 0, r.stderr
    assert "alsasink device=plughw:CARD=X,DEV=0 " in output and "5556" not in output
    assert "port=5555 sync=false async=false" in output


def test_unknown_output_is_refused(tmp_path):
    r, _, _ = run(tmp_path, AUDIO_OUTPUT="x")
    assert r.returncode != 0 and "AUDIO_OUTPUT" in r.stderr and "started" not in r.stdout
