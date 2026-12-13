"""Reading SoundCloud links: which tracks, their buy / free-download links, and pulling audio.

Uses yt-dlp (handles SoundCloud's API) plus the public track page, which carries the
'Buy' / 'Free Download' link exactly as the website shows it.
"""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
import re
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse, urlunparse

import requests
import yt_dlp

from ..models import SCTrack
from .. import textmatch

log = logging.getLogger(__name__)
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
HTTP = requests.Session()
HTTP.headers["User-Agent"] = UA


def ffmpeg_path() -> str | None:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # pragma: no cover
        return None


def clean_link(link: str) -> str:
    link = link.strip()
    if "on.soundcloud.com" in link or "soundcloud.app.goo.gl" in link:
        try:
            link = HTTP.get(link, allow_redirects=True, timeout=20).url
        except requests.RequestException:
            pass
    u = urlparse(link)
    host = u.netloc.replace("m.soundcloud.com", "soundcloud.com").replace("www.soundcloud.com", "soundcloud.com")
    return urlunparse((u.scheme or "https", host, u.path.rstrip("/"), "", "", ""))


def _ydl(extra: dict | None = None) -> yt_dlp.YoutubeDL:
    # ignore_no_formats_error: DRM (major label) tracks still give us their details instead of an error
    opts = {"quiet": True, "no_warnings": True, "noprogress": True, "skip_download": True,
            "ignore_no_formats_error": True}
    if extra:
        opts.update(extra)
    return yt_dlp.YoutubeDL(opts)


def resolve(link: str) -> tuple[str | None, list[SCTrack]]:
    """Returns (playlist title or None for a single track, tracks)."""
    link = clean_link(link)
    # process=False: read the track details without picking an audio format. Major-label tracks are
    # DRM protected and have no usable format, but we still want them (for gates and Soulseek).
    with _ydl({"extract_flat": "in_playlist"}) as ydl:
        info = ydl.extract_info(link, download=False, process=False)
    if info.get("_type") in ("playlist", "multi_video") or info.get("entries"):
        urls = [e.get("url") or e.get("webpage_url") for e in list(info.get("entries") or []) if e]

        def one(u):
            try:
                return track_from_url(u)
            except Exception as ex:  # keep going on one bad track
                log.warning("could not read playlist entry %s: %s", u, ex)
                return None
        # read several tracks at once (order is kept)
        with ThreadPoolExecutor(max_workers=8) as pool:
            tracks = [t for t in pool.map(one, [u for u in urls if u]) if t]
        return info.get("title"), tracks
    return None, [track_from_info(info)]


def track_from_url(url: str) -> SCTrack:
    with _ydl() as ydl:
        info = ydl.extract_info(url, download=False, process=False)
    info.setdefault("webpage_url", url)
    return track_from_info(info)


def track_from_info(info: dict) -> SCTrack:
    url = info.get("webpage_url") or info.get("original_url") or ""
    t = SCTrack(
        url=url,
        id=str(info.get("id") or ""),
        raw_title=info.get("title") or "",
        uploader=info.get("uploader") or "",
        duration=info.get("duration"),
        downloadable=any(f.get("format_id") == "download" for f in info.get("formats") or []),
        artwork_url=info.get("thumbnail") or next((th.get("url") for th in reversed(info.get("thumbnails") or [])
                                                   if th.get("url")), ""),
    )
    page = page_details(url)
    if page:
        t.purchase_url = unwrap(page.get("purchase_url") or "")
        t.purchase_title = page.get("purchase_title") or ""
        t.downloadable = t.downloadable or bool(page.get("downloadable") and page.get("has_downloads_left"))
        t.publisher_artist = (page.get("publisher_metadata") or {}).get("artist") or ""
        if page.get("full_duration"):
            t.duration = page["full_duration"] / 1000.0
        t.artwork_url = page.get("artwork_url") or t.artwork_url
    name = textmatch.parse_soundcloud(t.raw_title, t.uploader, t.publisher_artist)
    t.artist, t.title = name.artist, name.title
    return t


def page_details(url: str) -> dict | None:
    """The 'sound' object from the public track page (same data the website renders)."""
    if not url:
        return None
    try:
        html = HTTP.get(url, timeout=25).text
    except requests.RequestException as ex:
        log.warning("page fetch failed %s: %s", url, ex)
        return None
    m = re.search(r"window\.__sc_hydration\s*=\s*(\[.*?\]);\s*</script>", html, re.S)
    if not m:
        return None
    try:
        for item in json.loads(m.group(1)):
            if item.get("hydratable") == "sound":
                return item.get("data") or {}
    except json.JSONDecodeError:
        return None
    return None


def unwrap(url: str) -> str:
    """SoundCloud sometimes wraps buy links (gate.sc / exit.sc ?url=...)."""
    if not url:
        return ""
    u = urlparse(url)
    if u.netloc.endswith(("gate.sc", "exit.sc")) or "soundcloud.com/exit" in url:
        q = parse_qs(u.query)
        if q.get("url"):
            return unquote(q["url"][0])
    return url


def safe_name(s: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", s)
    return re.sub(r"\s+", " ", s).strip()[:150] or "track"


def _download(url: str, dest_dir: Path, basename: str, fmt: str, postprocessors: list | None = None) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    opts = {
        "format": fmt,
        "outtmpl": str(dest_dir / f"{safe_name(basename)}.%(ext)s"),
        "skip_download": False,
        "overwrites": False,
        "ffmpeg_location": ffmpeg_path(),
        "retries": 3,
    }
    if postprocessors:
        opts["postprocessors"] = postprocessors
    with _ydl(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        files = [Path(r["filepath"]) for r in info.get("requested_downloads") or [] if r.get("filepath")]
    if not files or not files[0].exists():
        raise RuntimeError("download produced no file")
    return files[0]


def download_free(track: SCTrack, dest_dir: Path) -> Path:
    """The uploader's own file behind SoundCloud's 'Download file' button."""
    return _download(track.url, dest_dir, f"{track.artist} - {track.title}", "download")


def rip(track: SCTrack, dest_dir: Path) -> Path:
    """Last resort: save the streamed audio (the stream is about 128-160 kbps) as an MP3."""
    return _download(
        track.url, dest_dir, f"{track.artist} - {track.title}",
        "bestaudio[acodec^=mp4a]/bestaudio[ext=mp3]/bestaudio/best",
        postprocessors=[{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "320"}],
    )
