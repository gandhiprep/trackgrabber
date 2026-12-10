"""Reading audio info and filling in missing artist/title tags."""
from __future__ import annotations

import logging
from pathlib import Path

import mutagen
from mutagen.easyid3 import EasyID3
from mutagen.id3 import COMM, ID3, TIT2, TPE1

log = logging.getLogger(__name__)


# MP3s: let the simple tag interface read and write the comment field too
def _comm_get(id3, key):
    return [str(t) for frame in id3.getall("COMM") for t in frame.text]


def _comm_set(id3, key, value):
    id3.delall("COMM")
    id3.add(COMM(encoding=3, lang="eng", desc="", text=list(value)))


def _comm_del(id3, key):
    id3.delall("COMM")


EasyID3.RegisterKey("comment", _comm_get, _comm_set, _comm_del)


def _ensure_id3_chunk(path: Path, artist: str, title: str, comment: str) -> None:
    """WAV/AIFF keep their tags in an ID3 chunk, which the simple interface can't write."""
    try:
        f = mutagen.File(str(path))
        if f is None:
            return
        if f.tags is None:
            f.add_tags()
        tags: ID3 = f.tags
        changed = False
        if artist and not tags.getall("TPE1"):
            tags.add(TPE1(encoding=3, text=[artist]))
            changed = True
        if title and not tags.getall("TIT2"):
            tags.add(TIT2(encoding=3, text=[title]))
            changed = True
        if comment and not tags.getall("COMM"):
            tags.add(COMM(encoding=3, lang="eng", desc="", text=[comment]))
            changed = True
        if changed:
            f.save()
    except Exception as ex:  # tagging is nice-to-have
        log.info("tagging skipped for %s: %s", path, ex)


def is_rip(path: Path) -> bool:
    """True for files this app ripped from the SoundCloud stream (marked in the comment tag)."""
    try:
        f = mutagen.File(str(path))
        return bool(f and f.tags and any("stream rip" in str(v) for v in f.tags.values()))
    except Exception:
        return False


def info(path: Path) -> dict:
    try:
        f = mutagen.File(str(path))
        if f is None or f.info is None:
            return {}
        i = f.info
        return {
            "length": int(round(getattr(i, "length", 0) or 0)) or None,
            "bitrate": int((getattr(i, "bitrate", 0) or 0) / 1000) or None,
            "sample_rate": getattr(i, "sample_rate", None),
            "bits": getattr(i, "bits_per_sample", None),
        }
    except Exception:
        return {}


def ensure_tags(path: Path, artist: str, title: str, comment: str = "") -> None:
    """Only fills tags that are empty; never overwrites what the file already says."""
    if path.suffix.lower() in (".wav", ".aiff", ".aif"):
        return _ensure_id3_chunk(path, artist, title, comment)
    try:
        f = mutagen.File(str(path), easy=True)
        if f is None:
            return
        if f.tags is None:
            try:
                f.add_tags()
            except Exception:
                return
        changed = False
        if artist and not f.tags.get("artist"):
            f.tags["artist"] = artist
            changed = True
        if title and not f.tags.get("title"):
            f.tags["title"] = title
            changed = True
        if comment:
            try:
                if not f.tags.get("comment"):
                    f.tags["comment"] = comment
                    changed = True
            except Exception:
                pass
        if changed:
            f.save()
    except Exception as ex:  # tagging is nice-to-have
        log.info("tagging skipped for %s: %s", path, ex)


def quality_label(path: Path) -> str:
    ext = path.suffix.lower().lstrip(".")
    i = info(path)
    if ext in ("wav", "aiff", "aif", "flac"):
        return ext.upper()
    br = i.get("bitrate")
    return f"{ext.upper()} {br} kbps" if br else ext.upper()
