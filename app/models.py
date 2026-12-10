"""Job and track state shared by the pipeline and the web page."""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

# Track statuses shown in the UI
QUEUED = "queued"
CHECKING = "checking"
IN_LIBRARY = "in_library"
NEEDS_REVIEW = "needs_review"
DOWNLOADING = "downloading"
DONE = "done"
FAILED = "failed"
SKIPPED = "skipped"


@dataclass
class SCTrack:
    url: str
    id: str = ""
    raw_title: str = ""
    uploader: str = ""
    artist: str = ""
    title: str = ""
    duration: float | None = None       # seconds (full track, not a preview)
    downloadable: bool = False
    purchase_url: str = ""
    purchase_title: str = ""
    publisher_artist: str = ""
    artwork_url: str = ""


@dataclass
class Review:
    """A question for Jai: either 'do you already own this?' or 'which Soulseek file is it?'."""
    kind: str                       # "library" or "soulseek"
    question: str
    options: list[dict] = field(default_factory=list)
    answer: Any = None              # set by the UI
    event: threading.Event = field(default_factory=threading.Event, repr=False)
    resume: Any = field(default=None, repr=False)  # what to run once answered

    def to_dict(self) -> dict:
        return {"kind": self.kind, "question": self.question, "options": self.options}


@dataclass
class TrackJob:
    sc: SCTrack
    index: int
    status: str = QUEUED
    step: str = ""                   # human readable current step
    source: str = ""                 # where the file came from
    file_path: str = ""
    quality: str = ""
    log: list[str] = field(default_factory=list)
    review: Review | None = None
    library_match: str = ""
    rekordbox_added: bool = False
    existing_id: str = ""            # Rekordbox ID when already owned
    meta: dict = field(default_factory=dict)
    comment: str = ""
    ranked: list = field(default_factory=list, repr=False)   # Soulseek candidates
    exclude: set = field(default_factory=set, repr=False)    # Soulseek files already tried

    def say(self, msg: str) -> None:
        self.step = msg
        self.log.append(time.strftime("%H:%M:%S ") + msg)

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "url": self.sc.url,
            "artist": self.sc.artist,
            "title": self.sc.title,
            "duration": self.sc.duration,
            "artwork": self.sc.artwork_url,
            "status": self.status,
            "step": self.step,
            "source": self.source,
            "file": self.file_path,
            "quality": self.quality,
            "log": self.log[-30:],
            "review": self.review.to_dict() if self.review and not self.review.event.is_set() else None,
            "library_match": self.library_match,
            "rekordbox_added": self.rekordbox_added,
        }


@dataclass
class Job:
    link: str
    playlist: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    created: float = field(default_factory=time.time)
    status: str = "resolving"        # resolving, running, waiting_rekordbox, done, failed
    message: str = ""
    tracks: list[TrackJob] = field(default_factory=list)
    folder: str = ""
    rekordbox_message: str = ""
    report: str = ""                 # problem report result (link or where it was saved)

    def to_dict(self) -> dict:
        counts: dict[str, int] = {}
        for t in self.tracks:
            counts[t.status] = counts.get(t.status, 0) + 1
        return {
            "id": self.id,
            "link": self.link,
            "playlist": self.playlist,
            "created": self.created,
            "status": self.status,
            "message": self.message,
            "folder": self.folder,
            "rekordbox_message": self.rekordbox_message,
            "report": self.report,
            "counts": counts,
            "tracks": [t.to_dict() for t in self.tracks],
        }


def sc_to_dict(t: SCTrack) -> dict:
    return asdict(t)
