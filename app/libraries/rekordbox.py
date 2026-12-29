"""Reading your Rekordbox 7 library (to skip songs you own) and adding new tracks to a playlist.

Writing needs Rekordbox to be closed. A backup of master.db is made before every write.
An XML copy of each playlist is also written, so you can import it by hand if a write ever fails.
"""
from __future__ import annotations

import logging
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .. import config, textmatch

log = logging.getLogger(__name__)
_lock = threading.Lock()


def _db_path(settings: dict) -> str | None:
    return settings.get("rekordbox_db_path") or None


def rekordbox_running() -> bool:
    try:
        from pyrekordbox.utils import get_rekordbox_pid
        return bool(get_rekordbox_pid())
    except Exception:
        return False


def open_db(settings: dict):
    from pyrekordbox import MasterDatabase
    path = _db_path(settings)
    return MasterDatabase(path=path) if path else MasterDatabase()


@dataclass
class LibTrack:
    id: str
    artist: str
    title: str
    path: str
    length: int | None
    name: textmatch.TrackName

    def label(self) -> str:
        mins = f" ({self.length // 60}:{self.length % 60:02d})" if self.length else ""
        return f"{self.artist} - {self.title}{mins}"


class LibraryIndex:
    def __init__(self) -> None:
        self.tracks: list[LibTrack] = []
        self.loaded_at = 0.0
        self.error = ""

    def load(self, settings: dict, max_age: float = 60) -> None:
        with _lock:
            if self.tracks and time.time() - self.loaded_at < max_age:
                return
            try:
                db = open_db(settings)
            except Exception as ex:
                self.error = f"Could not open Rekordbox library: {ex}"
                log.warning(self.error)
                return
            try:
                out = []
                for c in db.get_content():
                    try:
                        artist = c.ArtistName or ""
                        remixer = c.RemixerName or ""
                    except Exception:
                        artist, remixer = "", ""
                    title = c.Title or Path(c.FolderPath or "").stem
                    full_title = title
                    if remixer and textmatch.norm(remixer) not in textmatch.norm(title):
                        full_title = f"{title} ({remixer} Remix)"
                    out.append(LibTrack(str(c.ID), artist, title, c.FolderPath or "", c.Length,
                                        textmatch.parse(artist, full_title)))
                self.tracks = out
                self.loaded_at = time.time()
                self.error = ""
            finally:
                db.close()

    def add_local(self, path: Path, artist: str, title: str, length: int | None) -> None:
        """Remember tracks downloaded this session so a playlist with duplicates doesn't fetch twice."""
        self.tracks.append(LibTrack("", artist, title, str(path), length, textmatch.parse(artist, title)))

    def matches(self, name: textmatch.TrackName, n: int = 5) -> list[tuple[float, LibTrack]]:
        scored = [(textmatch.library_score(name, t.name), t) for t in self.tracks]
        scored = [x for x in scored if x[0] >= 50]
        scored.sort(key=lambda x: -x[0])
        return scored[:n]


LIBRARY = LibraryIndex()


# ------------------------------------------------------------------ writing

@dataclass
class NewTrack:
    path: Path
    artist: str
    title: str
    length: int | None = None
    bitrate: int | None = None
    sample_rate: int | None = None
    comment: str = ""
    existing_id: str = ""   # set for tracks already in the library (only added to the playlist)


def backup(settings: dict) -> Path | None:
    try:
        db = open_db(settings)
        src_dir = Path(db.db_directory)
        db.close()
    except Exception:
        return None
    dest = config.DATA_DIR / "rekordbox-backups" / time.strftime("%Y-%m-%d_%H%M%S")
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("master.db", "masterPlaylists6.xml"):
        if (src_dir / name).exists():
            shutil.copy2(src_dir / name, dest / name)
    # keep the last 10 backups
    backups = sorted((config.DATA_DIR / "rekordbox-backups").iterdir())
    for old in backups[:-10]:
        shutil.rmtree(old, ignore_errors=True)
    return dest


def add_to_playlist(settings: dict, playlist_name: str, items: list[NewTrack]) -> tuple[int, str]:
    """Adds files to the collection (if new) and to the named playlist. Returns (count, message)."""
    if rekordbox_running():
        return 0, "Rekordbox is open"
    from pyrekordbox.masterdb.models import FileType
    with _lock:
        backup(settings)
        db = open_db(settings)
        try:
            pl = _find_or_create_playlist(db, playlist_name)
            in_playlist = {str(s.ContentID) for s in db.get_playlist_songs(PlaylistID=pl.ID)}
            added = 0
            for it in items:
                content = None
                if it.existing_id:
                    content = db.get_content(ID=it.existing_id).first()
                if content is None:
                    content = db.get_content(FolderPath=str(it.path)).first()
                if content is None:
                    if it.path.suffix.lstrip(".").upper() not in FileType.__members__:
                        log.warning("Rekordbox can't import %s", it.path)
                        continue
                    artist = db.get_artist(Name=it.artist).first() if it.artist else None
                    if artist is None and it.artist:
                        artist = db.add_artist(it.artist)
                    content = db.add_content(
                        str(it.path), Title=it.title, ArtistID=artist.ID if artist else None,
                        Length=int(it.length) if it.length else None, BitRate=it.bitrate,
                        SampleRate=it.sample_rate, Commnt=it.comment or None,
                    )
                if str(content.ID) not in in_playlist:
                    db.add_to_playlist(pl, content)
                    in_playlist.add(str(content.ID))
                    added += 1
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    LIBRARY.loaded_at = 0  # re-read next time
    return added, f"Added {added} track(s) to '{playlist_name}'"


def _find_or_create_playlist(db, name: str):
    for pl in db.get_playlist(Name=name):
        if pl.is_playlist:
            return pl
    return db.create_playlist(name)


def write_xml(playlist_name: str, items: list[NewTrack], out_path: Path) -> Path:
    """A rekordbox.xml with just this playlist: File > Import > rekordbox xml, as a manual fallback."""
    from pyrekordbox import RekordboxXml
    xml = RekordboxXml(name="rekordbox", version="7.0.0", company="AlphaTheta")
    pl = xml.add_playlist(playlist_name, keytype="TrackID")
    for i, it in enumerate(items, start=1):
        t = xml.add_track(str(it.path), TrackID=i, Name=it.title, Artist=it.artist,
                          TotalTime=int(it.length or 0), Comments=it.comment or "")
        pl.add_track(t.TrackID)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    xml.save(str(out_path))
    return out_path
