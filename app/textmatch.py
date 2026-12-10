"""Turning messy SoundCloud / library / Soulseek names into comparable pieces, and scoring matches.

Rules agreed with Jai:
- A different remix is a different song (download it).
- A different edit of the same version (extended vs radio, original mix, club mix) is the same song (skip it).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from rapidfuzz import fuzz

# Words that mark a bracket group as a version of the track.
VERSION_WORDS = r"remix|re-?mix|edit|re-?edit|bootleg|flip|rework|vip|refix|mashup|dub|mix|version|cover|remake|blend"
# Versions that are the SAME song for our purposes (ignored when comparing).
SAME_SONG_VERSIONS = {
    "original", "original mix", "extended", "extended mix", "extended version", "extended edit",
    "radio", "radio edit", "radio mix", "radio version", "club", "club mix", "club edit",
    "main mix", "album version", "single version", "clean", "dirty", "explicit", "mixed", "intro",
    "intro edit", "dj edit", "short edit", "short mix", "instrumental mix",
}
GENRE_WORDS = {
    "tech", "house", "techno", "deep", "afro", "melodic", "minimal", "progressive", "garage", "uk", "ukg",
    "dnb", "drum", "bass", "hard", "trance", "disco", "nu", "edm", "dance", "club", "latin", "amapiano",
    "jersey", "baile", "funk", "breaks", "dubstep", "trap", "hip", "hop", "rnb", "r&b", "pop", "afrobeats",
    "electro", "jackin", "speed", "hardstyle", "moombahton", "reggaeton", "groove", "organic", "indie",
    "bassline", "footwork", "jungle", "acid", "italo", "electronica", "downtempo", "big", "room", "future",
}
JUNK_WORDS = {
    "free", "download", "dl", "freedownload", "out", "now", "premiere", "exclusive", "supported", "support",
    "buy", "click", "filtered", "preview", "copyright", "bonus", "clip", "snippet", "unreleased", "id",
    "full", "hq", "hd", "official", "audio", "video", "lyric", "lyrics", "link", "in", "bio", "description",
    "available", "on", "beatport", "spotify", "itunes", "bandcamp", "soundcloud", "stream", "pre-save",
    "presave", "save", "music", "records", "release", "new", "single", "ep", "lp", "track", "&", "x", "the",
    "w/", "out!", "tba", "for", "a", "of",
}
FEAT_RE = re.compile(r"\s*[\(\[]?\b(?:feat\.?|ft\.?|featuring)\s+([^\)\]\-]+)[\)\]]?", re.I)
ARTIST_SPLIT_RE = re.compile(r"\s*(?:,|&|\+|\bx\b|\bvs\.?\b|\band\b|\bfeat\.?\b|\bft\.?\b|\bfeaturing\b|/)\s*", re.I)
BRACKET_RE = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]")
DASH_RE = re.compile(r"\s+[-–—~]\s+")
LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "$": "s", "@": "a"})


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def deleet_word(w: str) -> str:
    """KAR0L -> KAROL, W0W -> WOW (bootleg uploads often swap letters for digits)."""
    if re.search(r"[a-z]", w, re.I) and re.search(r"[0-9$@]", w):
        return w.translate(LEET)
    return w


def norm(s: str) -> str:
    """Lowercase, no accents/punctuation, de-leet. Used on both sides of every comparison."""
    s = strip_accents(s or "").lower().replace("&", " and ")
    s = " ".join(deleet_word(w) for w in s.split())
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _is_junk_group(content: str) -> bool:
    words = [w for w in re.split(r"[\s/|:,!*.+-]+", content.lower()) if w]
    if not words:
        return True
    version = [w for w in words if re.fullmatch(VERSION_WORDS, w)]
    rest = [w for w in words if w not in version]
    if all(w in JUNK_WORDS or w in GENRE_WORDS for w in rest):
        # e.g. [FREE DOWNLOAD], [TECH HOUSE REMIX], (Out Now) -- no artist name inside
        return True
    return False


@dataclass
class TrackName:
    artist: str = ""                 # display artist (may hold several)
    title: str = ""                  # display title incl. version, e.g. "Hotel Room Service (ILYAA Remix)"
    core_title: str = ""             # normalized title without versions / feat
    artists: list[str] = field(default_factory=list)   # normalized individual artists
    remixers: list[str] = field(default_factory=list)  # normalized remixers ([] = original)
    version_label: str = ""          # e.g. "ILYAA Remix"

    @property
    def is_remix(self) -> bool:
        return bool(self.remixers)

    def search_name(self) -> str:
        return f"{self.artist} - {self.title}".strip(" -")


def clean_display(raw: str) -> str:
    """Remove junk like [FREE DOWNLOAD], *FREE DL*, 'Premiere:' from a SoundCloud title."""
    s = raw or ""
    s = re.sub(r"\*+[^*]*\*+", " ", s)  # *FREE DOWNLOAD*
    s = re.sub(r"^\s*(premiere|exclusive|free download|free dl|out now)\s*[:|\-–]\s*", "", s, flags=re.I)
    # remove junk bracket groups, keep real version groups
    def repl(m: re.Match) -> str:
        return " " if _is_junk_group(m.group(1)) else m.group(0)
    s = BRACKET_RE.sub(repl, s)
    # loose junk phrases outside brackets
    s = re.sub(r"\b(free\s*download|free\s*dl|freedownload|buy\s*=\s*free|out now)\b[!.]*", " ", s, flags=re.I)
    s = re.sub(r"\b(free\s+)?(dl|download)\b[!.]*", " ", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" -|~")
    return s


def _split_versions(title: str) -> tuple[str, list[str]]:
    """Returns (title without version groups, list of version group texts)."""
    versions = []
    def grab(m: re.Match) -> str:
        inner = m.group(1).strip()
        if re.search(rf"\b({VERSION_WORDS})\b", inner, re.I):
            versions.append(inner)
        return " "
    base = BRACKET_RE.sub(grab, title)
    # Beatport style "Title - Extended Mix" / "Title - X Remix"
    parts = DASH_RE.split(base)
    if len(parts) > 1 and re.search(rf"\b({VERSION_WORDS})\b\s*$", parts[-1], re.I):
        versions.append(parts[-1].strip())
        base = " - ".join(parts[:-1])
    return re.sub(r"\s+", " ", base).strip(), versions


def _remixer_from_version(v: str) -> str | None:
    """'ILYAA Remix' -> 'ilyaa'; 'Extended Mix' -> None (same song)."""
    nv = norm(v)
    if nv in SAME_SONG_VERSIONS or not nv:
        return None
    words = nv.split()
    kept = [w for w in words if not re.fullmatch(VERSION_WORDS, w) and w not in GENRE_WORDS and w not in JUNK_WORDS
            and w not in ("original", "extended", "radio", "club", "main", "short", "long", "dj", "instrumental")]
    if not kept:
        return None
    return " ".join(kept)


def split_artists(s: str) -> list[str]:
    return [norm(a) for a in ARTIST_SPLIT_RE.split(s or "") if norm(a)]


BARE_VERSION_RX = re.compile(r"^(edit|remix|bootleg|flip|rework|refix|vip|mashup|re-?edit|extended|extended mix)$", re.I)


def _dash_versions(title: str) -> str:
    """'Take - Care- Moojo - Edit' -> 'Take Care (Moojo Edit)'; 'Song - Edit' -> 'Song (Edit)'."""
    segs = [s.strip() for s in re.split(r"\s+-\s*|\s*-\s+", title) if s.strip()]
    if len(segs) >= 2 and BARE_VERSION_RX.match(segs[-1]):
        if len(segs) >= 3:
            return f"{' '.join(segs[:-2])} ({segs[-2]} {segs[-1]})"
        return f"{segs[0]} ({segs[1]})"
    return title


def parse(artist: str, title: str) -> TrackName:
    """Build a TrackName from a known artist field and a title field (library / tags)."""
    title = title or ""
    feats = [f.strip() for f in FEAT_RE.findall(title)]
    title_nofeat = _dash_versions(FEAT_RE.sub(" ", title))
    base, versions = _split_versions(title_nofeat)
    remixers, labels = [], []
    for v in versions:
        r = _remixer_from_version(v)
        if r:
            remixers.extend(split_artists(r))
            labels.append(v)
    artists = split_artists(artist) + [a for f in feats for a in split_artists(f)]
    return TrackName(
        artist=(artist or "").strip(),
        title=title.strip(),
        core_title=norm(base),
        artists=list(dict.fromkeys(artists)),
        remixers=list(dict.fromkeys(remixers)),
        version_label=", ".join(labels),
    )


def parse_soundcloud(raw_title: str, uploader: str, publisher_artist: str | None = None) -> TrackName:
    """SoundCloud titles are usually 'Artist - Title (Remix) [FREE DOWNLOAD]' uploaded by anyone."""
    t = clean_display(raw_title)
    # "House | Artist - Title" or "Artist - Title | Label"
    if "|" in t:
        segs = [x.strip() for x in t.split("|") if x.strip()]
        with_dash = [x for x in segs if DASH_RE.search(f" {x} ")]
        t = with_dash[0] if with_dash else max(segs, key=len)
    parts = DASH_RE.split(t, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        artist, title = parts[0].strip(), parts[1].strip()
    else:
        artist, title = (publisher_artist or uploader or "").strip(), t.strip()
    return parse(artist, title)


# ---------------------------------------------------------------- scoring

def _artist_score(a: TrackName, b: TrackName, b_text_fallback: str = "") -> float:
    if a.artists and b.artists:
        s1 = fuzz.token_set_ratio(" ".join(a.artists), " ".join(b.artists))
        s2 = fuzz.token_set_ratio(" ".join(a.artists + a.remixers), " ".join(b.artists + b.remixers))
        return max(s1, s2)
    if a.artists and b_text_fallback:
        return max(fuzz.partial_ratio(x, b_text_fallback) for x in a.artists)
    return 50.0  # unknown


def _remix_compatible(a: TrackName, b: TrackName) -> bool:
    if not a.remixers and not b.remixers:
        return True
    if bool(a.remixers) != bool(b.remixers):
        return False
    return fuzz.token_set_ratio(" ".join(a.remixers), " ".join(b.remixers)) >= 80


def library_score(sc: TrackName, lib: TrackName) -> float:
    """0-100: how sure we are that a library track is the same song as the SoundCloud one."""
    if not sc.core_title or not lib.core_title:
        return 0.0
    title = max(fuzz.ratio(sc.core_title, lib.core_title), fuzz.token_sort_ratio(sc.core_title, lib.core_title))
    if not sc.artists and not lib.artists:
        score = title
    else:
        artist = _artist_score(sc, lib, norm(lib.title))
        score = 0.62 * title + 0.38 * artist
    if not _remix_compatible(sc, lib):
        score -= 35
    return max(0.0, min(100.0, score))


def candidate_score(sc: TrackName, path: str, length: int | None, sc_seconds: float | None) -> tuple[float, str]:
    """0-100 score for a Soulseek file path; also returns a short reason string."""
    parts = re.split(r"[\\/]", path)
    stem = re.sub(r"\.[a-z0-9]{2,5}$", "", parts[-1], flags=re.I)
    parent = parts[-2] if len(parts) > 1 else ""
    stem_n = norm(re.sub(r"^\s*\d{1,3}\s*[.\-_ ]\s*", "", stem))  # drop leading track numbers
    hay = norm(parent) + " " + stem_n
    reasons = []

    title = fuzz.partial_ratio(sc.core_title, stem_n) if sc.core_title else 0
    if len(sc.core_title) <= 4:  # very short titles: demand a whole-word hit
        title = 100 if re.search(rf"\b{re.escape(sc.core_title)}\b", stem_n) else title * 0.6
    artist = max((fuzz.partial_ratio(a, hay) for a in sc.artists), default=60)
    score = 0.6 * title + 0.4 * artist
    if title >= 90:
        reasons.append("title matches")

    # remix check
    cand_has_version_word = re.search(r"\b(remix|bootleg|flip|rework|vip|refix|mashup|edit)\b", stem_n)
    if sc.remixers:
        rm = max(fuzz.partial_ratio(r, hay) for r in sc.remixers)
        if rm < 85:
            score -= 45
            reasons.append("remixer missing")
    elif cand_has_version_word:
        cand = parse("", stem)
        if cand.remixers:
            score -= 50
            reasons.append("looks like a remix")

    # Length is the strongest sign it's the same version (file names on Soulseek are messy)
    if length and sc_seconds:
        diff = abs(length - sc_seconds)
        if diff <= 3:
            score += 15
            reasons.append("length matches")
        elif diff <= 6:
            score += 10
            reasons.append("length close")
        elif diff <= 15:
            pass
        elif diff <= 45:
            score -= 15
            reasons.append(f"length off by {int(diff)}s")
        else:
            score -= 30
            reasons.append(f"length off by {int(diff)}s")
    if title < 70:  # a different song, whatever else matches
        score = min(score, 50)
        reasons.append("title doesn't match")
    return max(0.0, min(100.0, score)), ", ".join(reasons)


# ---------------------------------------------------------------- quality

LOSSLESS_UNCOMPRESSED = {"wav", "aiff", "aif"}
LOSSLESS = {"flac", "alac"}
LOSSY = {"mp3", "m4a", "aac"}


def quality_tier(ext: str, bitrate: int | None, bit_depth: int | None, min_bitrate: int) -> int | None:
    """Lower is better. None = not acceptable.
    0 WAV/AIFF, 1 FLAC/ALAC, 2 MP3 320, 3 256+, 4 192+, 5 min_bitrate+."""
    ext = (ext or "").lower().lstrip(".")
    if ext in LOSSLESS_UNCOMPRESSED:
        return 0
    if ext in LOSSLESS or (ext == "m4a" and bit_depth):
        return 1
    if ext in LOSSY:
        br = bitrate or 0
        if br >= 315:
            return 2
        if br >= 250:
            return 3
        if br >= 190:
            return 4
        if br >= min_bitrate:
            return 5
        return None
    return None


TIER_LABEL = {0: "WAV/AIFF", 1: "FLAC", 2: "MP3 320", 3: "256 kbps", 4: "192 kbps", 5: "low bitrate"}
