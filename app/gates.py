"""Clicking through 'free download' gates (Hypeddit and similar) in a real, visible browser.

The browser uses its own saved profile, so after you log in to SoundCloud / Spotify / Instagram
once (Settings > Connect accounts) every gate reuses those logins.

Playwright's sync API must stay on one thread, so all browser work runs on a single worker thread.
"""
from __future__ import annotations

import logging
import os
import queue
import re
import shutil
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

import requests

from . import config

log = logging.getLogger(__name__)

AUDIO_EXT = {".wav", ".aiff", ".aif", ".flac", ".mp3", ".m4a", ".aac", ".alac", ".zip"}
PAID_STORES = ("beatport.com", "traxsource.com", "junodownload.com", "itunes.apple.com", "music.apple.com",
               "amazon.", "7digital", "bandcamp.com", "spotify.com", "deezer.com", "tidal.com",
               "youtube.com", "youtu.be", "fanlink.tv", "fanlink.to", "lnk.to", "ffm.to", "linktr.ee",
               "song.link", "odesli.co", "orcd.co", "distrokid.com", "smarturl.it", "found.ee", "push.fm",
               "instagram.com", "tiktok.com", "twitter.com", "x.com", "facebook.com")
GATE_HOSTS = ("hypeddit.com", "toneden.io", "hive.co", "gate.fm", "unlockthis.net", "edmdl.com",
              "fanlink.to/free", "hitsdistrict.com", "theartistunion.com", "artistunion", "musicdl",
              "freedl", "download-gate", "dlgate", "pushpin", "smartgate")
DIRECT_HOSTS = ("dropbox.com", "dropboxusercontent.com", "drive.google.com", "wetransfer.com", "we.tl",
                "mediafire.com", "mega.nz", "box.com", "onedrive.live.com", "1drv.ms")

LOGIN_PAGES = [
    "https://soundcloud.com/signin",
    "https://accounts.spotify.com/login",
    "https://www.instagram.com/accounts/login/",
]


def classify(url: str) -> str:
    """'gate', 'direct', 'store' (paid / streaming link, not a free file), or 'unknown'."""
    if not url:
        return "none"
    host = urlparse(url).netloc.lower()
    if any(h in url.lower() for h in GATE_HOSTS):
        return "gate"
    if any(h in host for h in DIRECT_HOSTS):
        return "direct"
    if Path(urlparse(url).path).suffix.lower() in AUDIO_EXT:
        return "direct"
    if any(h in host for h in PAID_STORES):
        return "store"
    return "unknown"


# ------------------------------------------------------------------ direct links

def direct_download(url: str, dest_dir: Path, basename: str) -> Path | None:
    """Dropbox / Google Drive / plain file links that don't need clicking."""
    u = urlparse(url)
    if "dropbox.com" in u.netloc:
        url = re.sub(r"([?&])dl=0", r"\1dl=1", url)
        if "dl=1" not in url and "raw=1" not in url:
            url += ("&" if "?" in url else "?") + "dl=1"
    elif "drive.google.com" in u.netloc:
        m = re.search(r"/d/([A-Za-z0-9_-]+)", u.path) or re.search(r"id=([A-Za-z0-9_-]+)", u.query)
        if m:
            url = f"https://drive.google.com/uc?export=download&id={m.group(1)}"
    try:
        with requests.get(url, stream=True, timeout=60, allow_redirects=True,
                          headers={"User-Agent": "Mozilla/5.0"}) as r:
            r.raise_for_status()
            ctype = r.headers.get("content-type", "")
            if "text/html" in ctype:
                return None  # a web page, needs the browser
            name = _filename_from_headers(r.headers) or Path(urlparse(r.url).path).name
            ext = Path(name).suffix.lower() or ".mp3"
            dest_dir.mkdir(parents=True, exist_ok=True)
            out = _unique(dest_dir / f"{basename}{ext}")
            with open(out, "wb") as f:
                for chunk in r.iter_content(1 << 16):
                    f.write(chunk)
            return out
    except requests.RequestException as ex:
        log.info("direct download failed %s: %s", url, ex)
        return None


def _filename_from_headers(h) -> str | None:
    cd = h.get("content-disposition", "")
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd) or re.search(r'filename="?([^";]+)"?', cd)
    return requests.utils.unquote(m.group(1)) if m else None


def _unique(p: Path) -> Path:
    if not p.exists():
        return p
    for i in range(2, 100):
        q = p.with_name(f"{p.stem} ({i}){p.suffix}")
        if not q.exists():
            return q
    return p


# ------------------------------------------------------------------ browser worker

class BrowserWorker:
    """Owns one visible Chrome window (persistent profile) on its own thread."""

    def __init__(self) -> None:
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._pw = None
        self._ctx = None

    def _ensure_thread(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="browser", daemon=True)
        self._thread.start()

    def run(self, fn: Callable, *args, timeout: float = 900):
        self._ensure_thread()
        fut: Future = Future()
        self._q.put((fn, args, fut))
        return fut.result(timeout=timeout)

    def _loop(self) -> None:
        while True:
            fn, args, fut = self._q.get()
            try:
                fut.set_result(fn(self._context(), *args))
            except Exception as ex:  # report to caller
                log.exception("browser task failed")
                fut.set_exception(ex)

    def _context(self):
        if self._ctx is not None:
            return self._ctx  # the 'close' handler below resets it if you close the window
        from playwright.sync_api import sync_playwright
        if self._pw is None:
            self._pw = sync_playwright().start()
        kwargs = dict(user_data_dir=str(config.BROWSER_PROFILE), headless=os.environ.get("TRACKGRABBER_HEADLESS") == "1", accept_downloads=True,
                      viewport={"width": 1200, "height": 820})
        try:
            self._ctx = self._pw.chromium.launch_persistent_context(channel="chrome", **kwargs)
        except Exception:
            # Google Chrome not installed: use the bundled Chromium
            self._ctx = self._pw.chromium.launch_persistent_context(**kwargs)
        self._ctx.on("close", lambda *_: setattr(self, "_ctx", None))
        return self._ctx


BROWSER = BrowserWorker()


# ------------------------------------------------------------------ account logins

def open_login_pages() -> None:
    def _open(ctx):
        for url in LOGIN_PAGES:
            p = ctx.new_page()
            try:
                p.goto(url, timeout=30000)
            except Exception:
                pass
        return True
    BROWSER.run(_open)


# ------------------------------------------------------------------ gate runner

class GateResult:
    def __init__(self, path: Path | None, note: str):
        self.path, self.note = path, note


def run_gate(url: str, dest_dir: Path, basename: str, settings: dict, say: Callable[[str], None]) -> GateResult:
    return BROWSER.run(_run_gate, url, dest_dir, basename, settings, say,
                       timeout=settings.get("gate_timeout_seconds", 150) + 120)


def _run_gate(ctx, url: str, dest_dir: Path, basename: str, settings: dict, say) -> GateResult:
    deadline = time.time() + int(settings.get("gate_timeout_seconds", 150))
    got: dict = {}
    pages_before = set(ctx.pages)

    def on_download(dl):
        got.setdefault("dl", dl)

    def hook(page):
        page.on("download", on_download)

    for p in ctx.pages:
        hook(p)
    ctx.on("page", hook)

    page = ctx.new_page()
    try:
        say(f"Opening gate: {urlparse(url).netloc}")
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2500)
        host = urlparse(page.url).netloc
        if "hypeddit.com" in host:
            _hypeddit(ctx, page, settings, say, got, deadline)
        else:
            _generic(ctx, page, settings, say, got, deadline)

        while "dl" not in got and "bytes" not in got and time.time() < deadline:
            for p in list(ctx.pages):
                if p not in pages_before:
                    _grab_media_page(p, got)
            page.wait_for_timeout(1000)
        dest_dir.mkdir(parents=True, exist_ok=True)
        if "dl" in got:
            dl = got["dl"]
            name = dl.suggested_filename or f"{basename}.mp3"
            out = _unique(dest_dir / f"{basename}{Path(name).suffix.lower() or '.mp3'}")
            dl.save_as(str(out))
        elif "bytes" in got:
            name, body = got["bytes"]
            out = _unique(dest_dir / f"{basename}{Path(name).suffix.lower() or '.mp3'}")
            out.write_bytes(body)
        else:
            return GateResult(None, "gate did not give a file in time")
        ext = out.suffix.lower()
        if ext == ".zip":
            out = _extract_audio_from_zip(out, dest_dir, basename) or out
        return GateResult(out, f"downloaded {name}")
    finally:
        try:
            ctx.remove_listener("page", hook)
        except Exception:
            pass
        for p in list(ctx.pages):
            if p not in pages_before:
                try:
                    p.close()
                except Exception:
                    pass


def _extract_audio_from_zip(zpath: Path, dest_dir: Path, basename: str) -> Path | None:
    import zipfile
    try:
        with zipfile.ZipFile(zpath) as z:
            audio = [n for n in z.namelist() if Path(n).suffix.lower() in AUDIO_EXT - {".zip"} and not n.startswith("__MACOSX")]
            if not audio:
                return None
            best = sorted(audio, key=lambda n: (_ext_rank(n), -z.getinfo(n).file_size))[0]
            out = _unique(dest_dir / f"{basename}{Path(best).suffix.lower()}")
            with z.open(best) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
        zpath.unlink(missing_ok=True)
        return out
    except zipfile.BadZipFile:
        return None


def _ext_rank(name: str) -> int:
    order = [".wav", ".aiff", ".aif", ".flac", ".mp3", ".m4a"]
    ext = Path(name).suffix.lower()
    return order.index(ext) if ext in order else 99


# ---- helpers used inside the browser thread

def _visible(loc) -> list:
    """Visible elements as stable handles (they keep pointing at the same element even when
    the page changes classes, unlike index-based locators)."""
    out = []
    try:
        for el in loc.element_handles():
            try:
                if el.is_visible():
                    out.append(el)
            except Exception:
                pass
    except Exception:
        pass
    return out


def _click(el) -> bool:
    try:
        el.scroll_into_view_if_needed(timeout=2000)
        el.click(timeout=4000)
        return True
    except Exception:
        try:
            el.click(timeout=2000, force=True)
            return True
        except Exception:
            return False


def _fill_forms(scope, settings: dict, say) -> None:
    email = settings.get("gate_email") or ""
    for el in _visible(scope.locator("input[type=email], input[name*=email i], input[placeholder*=email i]")):
        try:
            if email and not el.input_value():
                el.fill(email)
                say("Filled email")
        except Exception:
            pass
    for el in _visible(scope.locator("textarea, input[name*=comment i], input[placeholder*=comment i]")):
        try:
            if not el.input_value():
                el.fill(settings.get("gate_comment") or "🔥🔥🔥")
                say("Wrote comment")
        except Exception:
            pass
    for el in _visible(scope.locator("input[type=checkbox]")):
        try:
            if not el.is_checked():
                el.check(timeout=1500)
        except Exception:
            pass


def _handle_popup(popup, kind: str, step: str, say) -> None:
    """Deal with a window a gate opened: SoundCloud actions get clicked, others just opened and closed."""
    try:
        popup.wait_for_load_state("domcontentloaded", timeout=20000)
    except Exception:
        pass
    host = urlparse(popup.url).netloc
    try:
        if "soundcloud.com" in host and ("authorize" in popup.url or "connect" in popup.url or "secure." in host):
            _click_first(popup, r"^(connect|allow|approve|authorize|continue)", say, "Approved SoundCloud connect")
            popup.wait_for_timeout(2500)
        elif "soundcloud.com" in host:
            popup.wait_for_timeout(3500)
            _soundcloud_action(popup, step or _guess_sc_step(popup.url), say)
        elif "accounts.spotify.com" in host:
            popup.wait_for_timeout(2000)
            if "login" in popup.url:
                say("Spotify is not logged in: use Settings > Connect accounts once")
            _click_first(popup, r"^(agree|accept|allow|continue)", say, "Approved Spotify")
            popup.wait_for_timeout(2500)
        else:
            popup.wait_for_timeout(2500)  # Instagram / Spotify page / YouTube etc: open, then close
            say(f"Opened {host or kind}")
    finally:
        try:
            if not popup.is_closed():
                popup.close()
        except Exception:
            pass


def _guess_sc_step(url: str) -> str:
    path = [p for p in urlparse(url).path.split("/") if p]
    return "follow" if len(path) == 1 else "like"


def _soundcloud_action(page, step: str, say) -> None:
    if "signin" in page.url:
        say("SoundCloud is not logged in: use Settings > Connect accounts once")
    steps = [step] if step in ("follow", "like", "repost") else ["follow", "like", "repost"]
    for s in steps:
        if s == "follow":
            sel = ".userInfoBar__buttons .sc-button-follow, .soundTitle .sc-button-follow, .sc-button-follow"
        elif s == "like":
            sel = ".listenEngagement .sc-button-like, .soundActions .sc-button-like"
        else:
            sel = ".listenEngagement .sc-button-repost, .soundActions .sc-button-repost"
        btns = _visible(page.locator(sel))
        if not btns:
            continue
        b = btns[0]
        cls = (b.get_attribute("class") or "")
        text = (b.inner_text() or "").lower()
        if "sc-button-selected" in cls or "following" in text or "liked" in text or "reposted" in text:
            say(f"SoundCloud {s}: already done")
            continue
        if _click(b):
            say(f"SoundCloud {s}: done")
            page.wait_for_timeout(1200)


def _click_first(page, pattern: str, say, msg: str) -> bool:
    rx = re.compile(pattern, re.I)
    for el in _visible(page.locator("button, a, input[type=submit], [role=button]")):
        try:
            label = (el.inner_text() or el.get_attribute("value") or "").strip()
        except Exception:
            continue
        if rx.search(label) and _click(el):
            say(msg)
            return True
    return False


def _hypeddit(ctx, page, settings, say, got, deadline) -> None:
    for sel in (".js-cookie-consent-agree", "#onetrust-accept-btn-handler"):
        for el in _visible(page.locator(sel)):
            _click(el)
    start = _visible(page.locator("#downloadProcess"))
    if start:
        _click(start[0])
        say("Started Hypeddit download")
        page.wait_for_timeout(1800)

    seen_buttons: set[str] = set()
    stuck_rounds = 0
    while "dl" not in got and "bytes" not in got and time.time() < deadline:
        slide = page.locator(".fangate-slider-content.current-slide").first
        scope = slide if slide.count() else page
        progressed = False

        _fill_forms(scope, settings, say)

        # Every social action button not done yet (they carry class 'undone')
        for btn in _visible(scope.locator("a.undone, button.undone")):
            try:
                kind = btn.get_attribute("data-type") or ""
                step = btn.get_attribute("data-step") or ""
                key = (btn.get_attribute("data-url") or "") + step + (btn.inner_text() or "")
            except Exception:
                continue
            if key in seen_buttons:
                continue
            seen_buttons.add(key)
            try:
                with ctx.expect_page(timeout=8000) as pinfo:
                    _click(btn)
                _handle_popup(pinfo.value, kind, step, say)
            except Exception:
                _click(btn)  # some steps don't open a window
            progressed = True
            page.wait_for_timeout(800)

        # Spotify / SoundCloud "connect" style buttons (API gates)
        for btn in _visible(scope.locator("a, button")):
            try:
                label = (btn.inner_text() or "").strip().lower()
            except Exception:
                continue
            if re.match(r"^(connect|log ?in|sign ?in|continue with)\b.*(spotify|soundcloud|youtube|deezer|apple)", label) and label not in seen_buttons:
                seen_buttons.add(label)
                try:
                    with ctx.expect_page(timeout=8000) as pinfo:
                        _click(btn)
                    _handle_popup(pinfo.value, "connect", "", say)
                except Exception:
                    pass
                progressed = True
                page.wait_for_timeout(1500)

        final = _visible(page.locator("#gateDownloadButton"))
        if final:
            say("Clicking final Download")
            try:
                with ctx.expect_page(timeout=5000) as pinfo:
                    _click(final[0])
                newp = pinfo.value
                newp.on("download", lambda d: got.setdefault("dl", d))
                _maybe_direct_from_page(newp, got)
            except Exception:
                pass
            page.wait_for_timeout(3000)
            _grab_media_page(page, got)
            if "dl" in got or "bytes" in got:
                return

        nexts = [b for b in _visible(scope.locator(".button-next, #skipper_sc_next, button:has-text('Next'), a:has-text('Next')"))]
        if nexts and _click(nexts[-1]):
            progressed = True
            page.wait_for_timeout(1500)

        stuck_rounds = 0 if progressed else stuck_rounds + 1
        if stuck_rounds == 6:
            say("Gate looks stuck: you can finish it in the open browser window")
        page.wait_for_timeout(1000)


def _maybe_direct_from_page(newp, got) -> None:
    """Some gates open the file in a new tab (Chrome then plays it instead of saving it).
    If the tab is showing an audio file, fetch it with the browser's cookies."""
    try:
        newp.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:
        pass
    _grab_media_page(newp, got)


def _grab_media_page(page, got) -> None:
    if "dl" in got or "bytes" in got:
        return
    try:
        url = page.url
        is_media = Path(urlparse(url).path).suffix.lower() in AUDIO_EXT
        if not is_media:
            is_media = page.evaluate(
                "() => document.body && document.body.children.length === 1 && "
                "['VIDEO','AUDIO'].includes(document.body.children[0].tagName)")
        if not is_media:
            return
        resp = page.context.request.get(url, timeout=120000)
        if resp.ok:
            name = _filename_from_headers(resp.headers) or Path(urlparse(url).path).name or "track.mp3"
            got["bytes"] = (name, resp.body())
    except Exception:
        pass


def _generic(ctx, page, settings, say, got, deadline) -> None:
    """Best effort for other gate sites: fill forms, open social links, press download/unlock buttons."""
    clicked: set[str] = set()
    rx = re.compile(r"(free )?download|unlock|get (the )?(track|file|download)|continue|next|submit|claim", re.I)
    while "dl" not in got and "bytes" not in got and time.time() < deadline:
        _fill_forms(page, settings, say)
        progressed = False
        for el in _visible(page.locator("button, a, [role=button], input[type=submit]")):
            try:
                label = (el.inner_text() or el.get_attribute("value") or "").strip()
                href = el.get_attribute("href") or ""
            except Exception:
                continue
            key = label + href
            if not label or key in clicked or len(label) > 40:
                continue
            social = re.search(r"follow|like|repost|save|pre-?save|subscribe", label, re.I)
            if social or rx.search(label):
                clicked.add(key)
                try:
                    with ctx.expect_page(timeout=6000) as pinfo:
                        _click(el)
                    _handle_popup(pinfo.value, "", "", say)
                except Exception:
                    pass
                progressed = True
                page.wait_for_timeout(1200)
                if "dl" in got or "bytes" in got:
                    return
        if not progressed:
            page.wait_for_timeout(2000)
