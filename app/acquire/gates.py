"""Clicking through 'free download' gates (Hypeddit and similar) in a real, visible browser.

The browser uses its own saved profile, so after you log in to SoundCloud / Spotify
once (Settings > Connect accounts) every gate reuses those logins.

Playwright's sync API must stay on one thread, so all browser work runs on a single worker thread.
"""
from __future__ import annotations

import logging
import os
import sys
import queue
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

import requests

from .. import config

log = logging.getLogger(__name__)

AUDIO_EXT = {".wav", ".aiff", ".aif", ".flac", ".mp3", ".m4a", ".aac", ".alac", ".zip"}
PAID_STORES = ("beatport.com", "traxsource.com", "junodownload.com", "itunes.apple.com", "music.apple.com",
               "amazon.", "7digital", "bandcamp.com", "spotify.com", "deezer.com", "tidal.com",
               "youtube.com", "youtu.be", "fanlink.tv", "fanlink.to", "lnk.to", "ffm.to", "linktr.ee",
               "song.link", "odesli.co", "orcd.co", "distrokid.com", "smarturl.it", "found.ee", "push.fm",
               "instagram.com", "tiktok.com", "twitter.com", "x.com", "facebook.com")
# Gate sites seen on real SoundCloud free downloads (survey of 361 tracks, Dec 2026):
# hypeddit 45%, droploud 11%, pumpyoursound 8%, gaterush, downloadgater, premierely, fangate, ...
GATE_HOSTS = ("hypeddit.com", "droploud.com", "pumpyoursound.com", "gaterush.me", "downloadgater.com",
              "premierely.io", "fangate.eu", "theartistunion.com", "pl8list.com", "linksr.io", "supportify",
              "valorizd", "gate.poolmedia", "dnbspread", "hive.co", "gate.fm", "unlockthis.net", "edmdl.com",
              "freedl", "download-gate", "dlgate", "smartgate", "payhip.com")
DEAD_HOSTS = ("toneden.io",)                       # shut down
PAID_ONLY = ("hitsdistrict.com/access",)           # membership pools
DIRECT_HOSTS = ("dropbox.com", "dropboxusercontent.com", "drive.google.com", "wetransfer.com", "we.tl",
                "mediafire.com", "mega.nz", "box.com", "onedrive.live.com", "1drv.ms")

# Instagram is never logged into: its steps are just opened and closed.
LOGIN_PAGES = [
    "https://soundcloud.com/signin",
    "https://accounts.spotify.com/login",
]


def classify(url: str) -> str:
    """'gate', 'direct', 'store' (paid / streaming link, not a free file), or 'unknown'."""
    if not url:
        return "none"
    host = urlparse(url).netloc.lower()
    if any(h in host for h in DEAD_HOSTS):
        return "dead"
    if any(h in url.lower() for h in PAID_ONLY):
        return "store"
    if any(h in url.lower() for h in GATE_HOSTS):
        return "gate"
    if host.endswith("bandcamp.com") and "/track/" in url:
        return "bandcamp"    # often "name your price": free with 0 entered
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

    def run(self, fn: Callable, *args, timeout: float = 900, queue_timeout: float = 3600):
        """Run fn on the browser thread. Pages go one at a time, so a task may wait its turn:
        `timeout` counts from when it starts, not from when it joined the queue. A task that
        never got its turn is taken out of the queue, so the browser doesn't run it later for nobody."""
        self._ensure_thread()
        fut: Future = Future()
        started = threading.Event()
        self._q.put((fn, args, fut, started))
        if not started.wait(queue_timeout) and fut.cancel():
            raise TimeoutError("the browser was busy with other download pages for too long")
        return fut.result(timeout=timeout)

    def _loop(self) -> None:
        while True:
            fn, args, fut, started = self._q.get()
            if not fut.set_running_or_notify_cancel():
                continue  # the caller gave up waiting
            started.set()
            for attempt in (1, 2):
                try:
                    fut.set_result(fn(self._context(), *args))
                    break
                except Exception as ex:
                    # The browser was closed or crashed: start a fresh one and try once more
                    if attempt == 1 and "closed" in str(ex).lower():
                        log.warning("browser connection lost (%s): restarting it", ex)
                        self._reset()
                        continue
                    log.exception("browser task failed")
                    fut.set_exception(ex)
                    break

    def _reset(self) -> None:
        for obj in (self._ctx, self._pw):
            try:
                if obj is self._pw and obj is not None:
                    obj.stop()
                elif obj is not None:
                    obj.close()
            except Exception:
                pass
        self._ctx = None
        self._pw = None

    def close(self) -> None:
        """Close the app-controlled window so a plain Chrome can use the same profile."""
        def _close(ctx):
            ctx.close()
            return True
        if self._ctx is not None:
            try:
                self.run(_close, timeout=600)  # waits for a running gate to finish first
            except Exception:
                log.exception("could not close browser window")

    def _context(self):
        if self._ctx is not None:
            return self._ctx  # the 'close' handler below resets it if you close the window
        # The Connect-accounts window uses the same profile: wait for it to be closed.
        # On a Mac, closing the last window doesn't quit Chrome, so after 3 minutes quit it ourselves
        # (Chrome saves its logins when asked to quit).
        waited = 0
        while login_window_open() and waited < 180:
            if waited == 0:
                log.info("Waiting for the Connect accounts window to be closed")
            time.sleep(3)
            waited += 3
        if login_window_open():
            _login_proc.terminate()
            try:
                _login_proc.wait(15)
            except Exception:
                _login_proc.kill()
        from playwright.sync_api import sync_playwright
        if self._pw is None:
            self._pw = sync_playwright().start()
        kwargs = dict(user_data_dir=str(config.BROWSER_PROFILE), headless=os.environ.get("TRACKGRABBER_HEADLESS") == "1", accept_downloads=True,
                      viewport={"width": 1200, "height": 820},
                      # Playwright adds --no-sandbox unless told otherwise; Chrome then shows a warning bar
                      chromium_sandbox=sys.platform == "darwin")
        try:
            self._ctx = self._pw.chromium.launch_persistent_context(channel="chrome", **kwargs)
        except Exception:
            # Google Chrome not installed: use the bundled Chromium
            self._ctx = self._pw.chromium.launch_persistent_context(**kwargs)
        self._ctx.on("close", lambda *_: setattr(self, "_ctx", None))
        return self._ctx


BROWSER = BrowserWorker()


# ------------------------------------------------------------------ account logins

CHROME_APP = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
_login_proc: subprocess.Popen | None = None


def login_window_open() -> bool:
    return _login_proc is not None and _login_proc.poll() is None


def open_login_pages() -> None:
    """Open a normal (not app-controlled) Chrome on the app's profile so you can log in by hand.

    Sites like SoundCloud block logins in a browser that is being remote-controlled, so the login
    happens in plain Chrome; the downloader reuses the saved cookies afterwards.
    """
    global _login_proc
    if login_window_open():
        return
    if Path(CHROME_APP).exists():
        BROWSER.close()
        config.BROWSER_PROFILE.mkdir(parents=True, exist_ok=True)
        _login_proc = subprocess.Popen(
            [CHROME_APP, f"--user-data-dir={config.BROWSER_PROFILE}", "--no-first-run",
             "--no-default-browser-check", "--new-window",
             # same cookie encryption the downloader's window uses, so it can read these logins
             "--use-mock-keychain", *LOGIN_PAGES],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return

    # Google Chrome isn't installed: fall back to the app's own browser window.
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
        resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2500)
        host = urlparse(page.url).netloc
        gone = _gone_reason(page, resp)
        if gone:
            return GateResult(None, f"Download page is gone ({gone}): moving on")
        if "hypeddit.com" in host:
            _hypeddit(ctx, page, settings, say, got, deadline)
        elif host.endswith("bandcamp.com"):
            if not _bandcamp(ctx, page, settings, say, got, deadline):
                return GateResult(None, "Bandcamp: not a free download")
        else:
            _generic(ctx, page, settings, say, got, deadline)
        if settings.get("_said_email") and "dl" not in got and "bytes" not in got:
            return GateResult(None, "Gate needs a working email address (Settings > Email for gates)")

        if "stop" in got:  # the handler gave up: one last look for a file a slow window may still hand over
            deadline = min(deadline, time.time() + 5)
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
            rep = save_gate_report(page, urlparse(url).netloc)
            why = got.get("stop") or "gate did not give a file in time"
            return GateResult(None, why + (f" (report: {rep})" if rep else ""))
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


def _needs_human(page, settings: dict, say) -> bool:
    """Things only Jai can do. Returns True when the gate should give up now."""
    if not settings.get("gate_email") and not settings.get("_said_email"):
        try:
            if _visible(page.locator("input[type=email], input[name*=email i]:not([name$=name i])")):
                settings["_said_email"] = True
                say("This gate asks for an email address: add one in Settings > Email for gates")
                return True
        except Exception:
            pass
    if settings.get("gate_email"):
        try:
            errs = [e for e in _visible(page.locator(".name_error_email, .hype-invalid-feedback, .error, .invalid-feedback"))
                    if re.search(r"valid email", e.inner_text() or "", re.I)]
            if errs:
                settings["_said_email"] = True
                say("The gate rejected the email address in Settings > Email for gates: check it's a real one")
                return True
        except Exception:
            pass
    if not settings.get("_said_captcha"):
        try:
            boxes = [f for f in page.frames if "recaptcha" in f.url and "anchor" in f.url and "invisible" not in f.url]
            if any(f.frame_element().is_visible() for f in boxes):
                settings["_said_captcha"] = True
                say("This gate has an 'I'm not a robot' check: tick it in the TrackGrabber browser window "
                    "(otherwise it moves on to Soulseek)")
        except Exception:
            pass
    return False


def _fill_forms(scope, settings: dict, say) -> bool:
    """Email, name, comment and consent boxes. Returns True if anything was filled."""
    email = settings.get("gate_email") or ""
    name = settings.get("gate_name") or (email.split("@")[0] if email else "DJ")
    did = False

    def fill(sel: str, value: str, what: str) -> None:
        nonlocal did
        for el in _visible(scope.locator(sel)):
            try:
                in_login_form = el.evaluate(
                    "e => { const box = e.closest('form, [role=dialog], .modal'); "
                    "return !!(box && box.querySelector('input[type=password]')); }")
                if in_login_form:
                    continue
                if value and not el.input_value() and el.is_editable():
                    el.fill(value)
                    say(f"Filled {what}")
                    did = True
            except Exception:
                pass

    # (not 'email_name' style fields: those want a name)
    fill("input[type=email], input[name*=email i]:not([name$=name i]), input[id*=email i]:not([id$=name i]), "
         "input[placeholder*=email i]", email, "email")
    fill("input[name*=name i]:not([type=email]):not([type=hidden]):not([name*=user i]), "
         "input[placeholder='Name' i], input[placeholder*='your name' i], input[id*=name i][type=text]", name, "name")
    fill("textarea, input[name*=comment i], input[id*=comment i], input[class*=comment i], input[placeholder*=comment i]",
         settings.get("gate_comment") or "🔥🔥🔥", "comment")
    for el in _visible(scope.locator("input[type=checkbox]")):
        try:
            if not el.is_checked():
                el.check(timeout=1500)
                did = True
        except Exception:
            try:
                el.click(timeout=1500, force=True)
            except Exception:
                pass
    return did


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
                say("Spotify isn't logged in here: opened and closed it instead")
            _click_first(popup, r"^(agree|accept|allow|continue)", say, "Approved Spotify")
            popup.wait_for_timeout(2500)
        else:
            # Instagram / YouTube / TikTok / Spotify artist pages etc: just open, then close (no login)
            popup.wait_for_timeout(2500)
            say(f"Opened and closed {host or kind}")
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
        say("SoundCloud isn't logged in here: opened and closed it instead")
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


# Careful: live gates sometimes say "not available on SoundCloud anymore" and still work
GONE_RX = re.compile(r"can.t find the (track|page|file)|has been (removed|deleted|taken down)|no longer exists"
                     r"|page (was )?not found|this (link|gate|download) (has )?expired|404 not found", re.I)


def _gone_reason(page, resp) -> str:
    """The gate page says the track was removed, or the link is dead."""
    try:
        if resp is not None and resp.status in (404, 410):
            return f"HTTP {resp.status}"
        text = page.locator("body").inner_text(timeout=3000)[:4000]
        m = GONE_RX.search(text)
        return m.group(0) if m else ""
    except Exception:
        return ""


BANDCAMP_FORMATS = ("WAV", "AIFF", "FLAC", "ALAC", "MP3 320")


def _bandcamp(ctx, page, settings, say, got, deadline) -> bool:
    """Bandcamp 'name your price' / 'Free Download': enter 0, then pick the best format.
    Returns False if the track isn't free (so the caller moves on to Soulseek)."""
    html = page.content()
    nyp = re.search(r"name your price", html, re.I) or re.search(r'"minimum_price"\s*:\s*0(\.0+)?[,}]', html)
    free_btn = re.search(r">\s*Free Download\s*<", html, re.I)
    if not (nyp or free_btn):
        say("Bandcamp: this track is paid, not name-your-price")
        return False
    if not _click_first(page, r"^(free download|buy digital track|buy now)", say, "Bandcamp: opened the download box"):
        for sel in ("button.download-link.buy-link", ".download-link.buy-link"):
            for el in _visible(page.locator(sel)):
                if _click(el):
                    say("Bandcamp: opened the download box")
                    break
    page.wait_for_timeout(1500)
    for el in _visible(page.locator("#userPrice, input[name=userPrice], input.display-price")):
        try:
            el.fill("0")
            say("Bandcamp: entered price 0")
        except Exception:
            pass
    page.wait_for_timeout(800)
    for sel in ("a.download-panel-free-download-link", "text=/download to your computer/i"):
        for el in _visible(page.locator(sel)):
            if _click(el):
                say("Bandcamp: chose 'download to your computer'")
                break
    page.wait_for_timeout(2500)
    # Some free downloads need an email (Bandcamp then emails the link, which we can't open)
    if _visible(page.locator("#fan_email_address, input[name=email-address], #fan_email")) and "/download" not in page.url:
        say("Bandcamp wants an email address and sends the link by email: skipping")
        return False
    # Download page: pick the best format, then click Download when it's ready
    while time.time() < deadline and "dl" not in got and "bytes" not in got:
        dl_page = next((p for p in reversed(ctx.pages) if "/download" in p.url), page)
        for el in _visible(dl_page.locator(".item-format, .format-type, button:has-text('MP3 320')")):
            _click(el)
            dl_page.wait_for_timeout(600)
            for fmt in BANDCAMP_FORMATS:
                opts = [o for o in _visible(dl_page.locator("li, .formats-container *"))
                        if (o.inner_text() or "").strip().upper().startswith(fmt)]
                if opts and _click(opts[0]):
                    say(f"Bandcamp: format {fmt}")
                    break
            break
        for el in _visible(dl_page.locator("a.item-button, a:has-text('Download')")):
            href = el.get_attribute("href") or ""
            if href.startswith("http") and _click(el):
                say("Bandcamp: downloading")
                dl_page.wait_for_timeout(5000)
                break
        dl_page.wait_for_timeout(2000)
    return True


def _active_slide(page):
    """The Hypeddit step actually on screen. Hypeddit leaves 'current-slide' on the email step after it
    slides away to the left, so go by position: the slide whose box sits inside the viewport."""
    try:
        width = (page.viewport_size or {}).get("width") or page.evaluate("innerWidth")
        best = None
        for el in page.locator(".fangate-slider-content").all():
            if not el.is_visible():
                continue
            cls = el.get_attribute("class") or ""
            box = el.bounding_box()
            if not box or box["x"] + box["width"] <= 5 or box["x"] >= width - 5 or "move-left" in cls:
                continue
            if best is None or "current-slide" in cls:
                best = el
        if best is not None:
            return best
        cur = page.locator(".fangate-slider-content.current-slide").first
        return cur if cur.count() else page
    except Exception:
        return page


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
    clicks: dict[str, int] = {}
    stuck_rounds = 0
    while "dl" not in got and "bytes" not in got and time.time() < deadline:
        scope = _active_slide(page)
        progressed = False
        if _needs_human(page, settings, say):
            return

        _fill_forms(scope, settings, say)

        # A step's own submit button ("Share email address", "Continue", ...), up to 3 tries each
        for btn in _visible(scope.locator("[id$=_next], .email_to_downloads, button[type=submit], "
                                          "button:has-text('Share email'), button:has-text('Continue'), "
                                          "button:has-text('Submit')")):
            try:
                key = "submit:" + (btn.get_attribute("id") or btn.inner_text() or "")
            except Exception:
                continue
            if clicks.get(key, 0) >= 3:
                continue
            clicks[key] = clicks.get(key, 0) + 1
            if _click(btn):
                say(f"Clicked '{(btn.inner_text() or 'Next').strip()[:40]}'")
                progressed = True
                page.wait_for_timeout(1500)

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

        # Spotify / SoundCloud "connect" style buttons (API gates). Hypeddit's just say "Connect",
        # with the sign-in address in their onclick.
        for btn in _visible(scope.locator("a, button")):
            try:
                label = (btn.inner_text() or "").strip().lower()
                onclick = btn.get_attribute("onclick") or ""
            except Exception:
                continue
            oauth = re.search(r"accounts\.spotify\.com/authorize|soundcloud\.com/connect|deezer\.com/oauth", onclick)
            named = re.match(r"^(connect|log ?in|sign ?in|continue with)\b.*(spotify|soundcloud|youtube|deezer|apple)", label)
            key = "connect:" + (label if named else onclick[:120])
            if (named or (oauth and re.match(r"^(connect|log ?in|sign ?in|continue)\b", label))) and key not in seen_buttons:
                seen_buttons.add(key)
                try:
                    with ctx.expect_page(timeout=8000) as pinfo:
                        _click(btn)
                    _handle_popup(pinfo.value, "connect", "", say)
                except Exception:
                    pass
                progressed = True
                page.wait_for_timeout(1500)

        final = _visible(scope.locator("#gateDownloadButton"))
        if final:
            finals = clicks["final"] = clicks.get("final", 0) + 1
            if finals > 5:
                got["stop"] = "the gate never released the file (often a 'not a robot' check or a login it wants)"
                return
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
        if stuck_rounds >= 10:
            got["stop"] = "gate is stuck"
            return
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


# Buttons that move a gate forward
GO_RX = re.compile(r"^\W*(free\s*)?(download|dl)\b|^\W*(get|grab|claim)\b.{0,20}(track|file|download|it)?|unlock|"
                   r"^\W*(continue|next|submit|confirm|proceed|save\s*&\s*continue|done|i.?ve done|verify)\b", re.I)
# Social steps (each opens a window or does an action)
SOCIAL_RX = re.compile(r"\b(follow|like|repost|subscribe|pre-?save|save on|add to library|send comment|post comment|"
                       r"connect|log ?in with|sign ?in with|continue with|support)\b|"
                       r"(soundcloud|spotify)\s*(log ?in|sign ?in)|^\W*open\b(?=\W*$|\s+(instagram|youtube|tiktok|spotify|soundcloud|twitter|facebook|x|link)\b)", re.I)
# Sign-ins for the gate site itself (not SoundCloud / Spotify): never click
SITE_LOGIN_RX = re.compile(r"^\W*(log ?in|sign ?in|login|sign ?up|register|my account|profile)\W*$|"
                           r"facebook|google|apple|subscribe this channel", re.I)
NAV_HREF_RX = re.compile(r"log-?in|sign-?in|sign-?up|register|auth|account|/u/|/user|profile|/creator/", re.I)
# Things that are never part of the gate
AVOID_RX = re.compile(r"\b(more|other|similar|charts?|top \d+|cart|wishlist|shop|pricing|sign up|join|register|"
                      r"create|log ?out|privacy|terms|dmca|cookie settings|preferences|decline|reject|share on)\b", re.I)
# "I did it" confirmations that pop up after a social step
CONFIRM_RX = re.compile(r"\bi\s*('?ve|have)?\s*(already\s*)?(subscribed|followed|liked|reposted|commented|saved|done|did)\b|"
                        r"\b(subscribed|followed) (that|it|already)\b|^\W*(done|ok|okay|confirm|i confirm)\W*$", re.I)
COOKIE_RX = re.compile(r"^\W*(accept( all)?|agree|allow( all)?|got it|ok|i understand)\W*$", re.I)
OAUTH_HINTS = ("secure.soundcloud.com", "soundcloud.com/connect", "api.soundcloud.com/connect",
               "accounts.spotify.com/authorize", "accounts.spotify.com/en/authorize")


def _elements(page) -> list:
    """Clickable visible elements in the page and its iframes, skipping header/nav/footer."""
    out = []
    for frame in page.frames:
        try:
            loc = frame.locator("button, a, input[type=submit], input[type=button], [role=button], [onclick], "
                                "div[href], span[href], div[class*=btn i], div[class*=button i], span[class*=btn i], "
                                "[class*=cursor-pointer i]")
            for el in loc.element_handles():
                try:
                    if not el.is_visible():
                        continue
                    if el.evaluate("e => !!(e.closest('header, nav, footer, [class*=navbar]') || "
                                   "(e.closest('[class*=footer]') && !e.closest('.modal, [role=dialog], dialog')))"):
                        continue
                    label = (el.inner_text() or el.get_attribute("value") or el.get_attribute("aria-label") or "").strip()
                    href = el.get_attribute("href") or ""
                    label = " ".join(label.split())[:60]
                    if SITE_LOGIN_RX.search(label):
                        continue
                    if href and NAV_HREF_RX.search(href) and not (CONFIRM_RX.search(label) or SOCIAL_RX.search(label)):
                        continue
                    out.append((el, label, href))
                except Exception:
                    pass
        except Exception:
            pass
    return out


def _close_login_modal(page) -> None:
    """A gate site's own sign-in pop-up: use its SoundCloud / Spotify button if it has one, else close it."""
    try:
        pw = [el for el in _visible(page.locator("input[type=password]"))]
        if not pw:
            return
        box = page.locator(".modal:visible, [role=dialog]:visible").first
        if box.count() and _visible(box.locator("text=/soundcloud/i")):
            return  # leave it: the social pass will press 'SoundCloud Login'
        for sel in (".modal .close, [role=dialog] [aria-label*=close i], .modal [class*=close], button:has-text('×')"):
            for el in _visible(page.locator(sel)):
                _click(el)
                return
        page.keyboard.press("Escape")
    except Exception:
        pass


def _confirm(page, clicks: dict, say) -> bool:
    did = False
    for el, label, href in _elements(page):
        if label and CONFIRM_RX.search(label) and clicks.get("confirm:" + label, 0) < 3:
            clicks["confirm:" + label] = clicks.get("confirm:" + label, 0) + 1
            if _click(el):
                say(f"Confirmed '{label}'")
                did = True
                page.wait_for_timeout(800)
    return did


def _approve_oauth(page, say) -> bool:
    url = page.url
    if not any(h in url for h in OAUTH_HINTS):
        return False
    page.wait_for_timeout(1500)
    if "soundcloud" in url:
        return _click_first(page, r"^(connect|allow|approve|authorize|continue)", say, "Approved SoundCloud connect")
    if "login" in url:
        say("Spotify is not logged in: use Settings > Connect accounts once")
    return _click_first(page, r"^(agree|accept|allow|continue)", say, "Approved Spotify")


def _file_link(href: str) -> bool:
    u = urlparse(href)
    return Path(u.path).suffix.lower() in AUDIO_EXT or any(h in u.netloc for h in DIRECT_HOSTS)


def _generic(ctx, page, settings, say, got, deadline) -> None:
    """Works on most gates: cookie banner, then fill email/name/comment/consent, do every social
    step (SoundCloud actions for real, everything else opened and closed), press the download /
    continue button, and catch the file however it arrives."""
    clicks: dict[str, int] = {}
    idle = 0
    while "dl" not in got and "bytes" not in got and time.time() < deadline:
        progressed = False
        if _needs_human(page, settings, say):
            return
        if _approve_oauth(page, say):  # gate redirected this tab to SoundCloud / Spotify approval
            page.wait_for_timeout(3000)
            continue
        if _fill_forms(page, settings, say):
            progressed = True
        for frame in page.frames[1:]:
            try:
                _fill_forms(frame, settings, say)
            except Exception:
                pass

        _close_login_modal(page)
        if _confirm(page, clicks, say):
            progressed = True
        els = _elements(page)
        # 1. cookie banners
        for el, label, href in els:
            if COOKIE_RX.search(label) and clicks.get("cookie:" + label, 0) < 1:
                clicks["cookie:" + label] = 1
                _click(el)
                progressed = True
        # 2. a link straight to the file
        for el, label, href in els:
            if href and _file_link(href) and clicks.get(href, 0) < 1:
                clicks[href] = 1
                say("Found a direct file link")
                try:
                    resp = page.context.request.get(href, timeout=120000)
                    if resp.ok and "text/html" not in resp.headers.get("content-type", ""):
                        name = _filename_from_headers(resp.headers) or Path(urlparse(href).path).name
                        got["bytes"] = (name, resp.body())
                        return
                except Exception:
                    pass
        # 3. social steps, each once
        social_done = False
        for el, label, href in els:
            if not label or len(label) > 45 or AVOID_RX.search(label) or not SOCIAL_RX.search(label):
                continue
            key = "social:" + label + href
            if clicks.get(key):
                continue
            clicks[key] = 1
            step = "follow" if re.search(r"follow", label, re.I) else "like" if re.search(r"like", label, re.I) \
                else "repost" if re.search(r"repost", label, re.I) else ""
            try:
                with ctx.expect_page(timeout=6000) as pinfo:
                    _click(el)
                _handle_popup(pinfo.value, "", step, say)
            except Exception:
                _approve_oauth(page, say)  # same-tab redirect
            progressed = True
            social_done = True
            page.wait_for_timeout(1000)
            _confirm(page, clicks, say)
            if "dl" in got or "bytes" in got:
                return
            break  # the page may have changed (pop-up, new step): look again before the next one
        if social_done:
            page.wait_for_timeout(800)
            continue
        # 4. the button that moves forward (download / continue), retried a few times as it may unlock later
        for el, label, href in els:
            if not label or len(label) > 40 or AVOID_RX.search(label) or not GO_RX.search(label):
                continue
            if href and not href.startswith(("javascript", "#")) and not _file_link(href) \
                    and "download" not in href.lower():
                continue  # a link to another page (e.g. some other track), not this gate's button
            key = "go:" + label + href
            if clicks.get(key, 0) >= 3:
                continue
            clicks[key] = clicks.get(key, 0) + 1
            say(f"Clicking '{label}'")
            try:
                with ctx.expect_page(timeout=4000) as pinfo:
                    _click(el)
                newp = pinfo.value
                _maybe_direct_from_page(newp, got)
                if "dl" not in got and "bytes" not in got:
                    _approve_oauth(newp, say)
            except Exception:
                pass
            progressed = True
            page.wait_for_timeout(2500)
            _grab_media_page(page, got)
            if "dl" in got or "bytes" in got:
                return
            break  # page probably changed: look again
        idle = 0 if progressed else idle + 1
        if idle >= 8:
            got["stop"] = "gate is stuck"
            return
        page.wait_for_timeout(1500)


def save_gate_report(page, name: str) -> Path | None:
    """Screenshot + HTML of a gate that beat us, so a handler for it can be added later."""
    try:
        d = config.LOG_DIR / "gates"
        d.mkdir(parents=True, exist_ok=True)
        stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^a-z0-9]+', '-', name.lower())[:40]}"
        page.screenshot(path=str(d / f"{stem}.png"), full_page=True)
        (d / f"{stem}.html").write_text(page.content())
        return d / f"{stem}.png"
    except Exception:
        return None
