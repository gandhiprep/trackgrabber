"""Runs against a copy of pyrekordbox's sample library (set RB_TESTDATA to its .testdata/rekordbox 6 dir)."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

TESTDATA = os.environ.get("RB_TESTDATA")
pytestmark = pytest.mark.skipif(not TESTDATA, reason="RB_TESTDATA not set")


@pytest.fixture()
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACKGRABBER_DATA", str(tmp_path / "data"))
    src = Path(TESTDATA)
    shutil.copy(src / "master_locked.db", tmp_path / "master.db")
    shutil.copy(src / "masterPlaylists6_template.xml", tmp_path / "masterPlaylists6.xml")
    import importlib, app.config as cfg, app.libraries.rekordbox as rb
    importlib.reload(cfg); importlib.reload(rb)
    s = cfg.load()
    s["rekordbox_db_path"] = str(tmp_path / "master.db")
    return s


def _wav(path: Path):
    import imageio_ffmpeg
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-loglevel", "error", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=2", str(path)], check=True)


def test_index_and_playlist(settings, tmp_path):
    import app.libraries.rekordbox as rb
    from app import textmatch
    rb.LIBRARY.load(settings, max_age=0)
    assert rb.LIBRARY.tracks, rb.LIBRARY.error
    first = rb.LIBRARY.tracks[0]
    m = rb.LIBRARY.matches(textmatch.parse(first.artist, first.title))
    assert m and m[0][1].id == first.id and m[0][0] >= 92

    f1, f2 = tmp_path / "Artist A - Song One.wav", tmp_path / "Artist B - Song Two.wav"
    _wav(f1); _wav(f2)
    n, msg = rb.add_to_playlist(settings, "TG Test", [rb.NewTrack(f1, "Artist A", "Song One", 2)])
    assert n == 1, msg
    # same name again: adds into the existing playlist, no duplicates
    n, msg = rb.add_to_playlist(settings, "TG Test", [rb.NewTrack(f1, "Artist A", "Song One", 2),
                                                      rb.NewTrack(f2, "Artist B", "Song Two", 2)])
    assert n == 1, msg
    db = rb.open_db(settings)
    pls = [p for p in db.get_playlist(Name="TG Test")]
    assert len(pls) == 1
    songs = list(db.get_playlist_contents(pls[0]))
    assert sorted(s.Title for s in songs) == ["Song One", "Song Two"]
    assert songs[0].ArtistName in ("Artist A", "Artist B")
    db.close()
    rb.LIBRARY.load(settings, max_age=0)
    assert rb.LIBRARY.matches(textmatch.parse("Artist B", "Song Two (Extended Mix)"))[0][0] >= 92
    # backup was made
    assert any((Path(settings and __import__("app.config").config.DATA_DIR) / "rekordbox-backups").iterdir())
    out = rb.write_xml("TG Test", [rb.NewTrack(f1, "Artist A", "Song One", 2)], tmp_path / "pl.xml")
    assert "Song One" in out.read_text()
