"""Reading audio info and filling in missing artist/title tags."""
from __future__ import annotations

import logging
from pathlib import Path

import mutagen

log = logging.getLogger(__name__)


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
