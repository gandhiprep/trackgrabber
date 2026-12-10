"""The download process for each link:

  1. Already in Rekordbox?          -> skip (or ask if unsure)
  2. SoundCloud free download / Buy link (Hypeddit etc. gates clicked through)
  3. Soulseek (several search styles, best quality first, down to 128 kbps only if needed)
  4. SoundCloud stream rip (last resort, marked as low quality)
  5. Add everything new to the Rekordbox playlist named after the link (created if missing)
"""
from __future__ import annotations

import logging
import shutil
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from . import config, gates, rekordbox, soulseek, soundcloud, tagging, textmatch
from .models import (CHECKING, DONE, DOWNLOADING, FAILED, IN_LIBRARY, NEEDS_REVIEW, QUEUED, SKIPPED,
                     Job, Review, TrackJob)

log = logging.getLogger(__name__)
TERMINAL = {DONE, FAILED, IN_LIBRARY, SKIPPED}
RIP_COMMENT = "TrackGrabber: SoundCloud stream rip (low quality)"


class Manager:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="track")
        self._finalizing: set[str] = set()
        self._lock = threading.Lock()
        self._skip_rb: set[str] = set()

    # ---------------------------------------------------------------- jobs

    def start(self, link: str, playlist: str = "") -> Job:
        job = Job(link=link.strip(), playlist=playlist.strip())
        self.jobs[job.id] = job
        threading.Thread(target=self._run, args=(job,), daemon=True, name=f"job-{job.id}").start()
        return job

    def _run(self, job: Job) -> None:
        settings = config.load()
        try:
            job.message = "Reading SoundCloud link..."
            title, tracks = soundcloud.resolve(job.link)
            if not tracks:
                job.status, job.message = "failed", "No tracks found at that link"
                return
            job.playlist = job.playlist or title or "SoundCloud Downloads"
            job.folder = str(Path(settings["downloads_root"]).expanduser() / soundcloud.safe_name(job.playlist))
            job.tracks = [TrackJob(sc=t, index=i) for i, t in enumerate(tracks)]
            job.status, job.message = "running", f"{len(tracks)} track(s)"
            rekordbox.LIBRARY.load(settings, max_age=0)
            if rekordbox.LIBRARY.error:
                job.message += " | " + rekordbox.LIBRARY.error
            threading.Thread(target=soulseek.SLSKD.start, daemon=True).start()
            for tj in job.tracks:
                self.pool.submit(self._guard, job, tj, self._check_library)
        except Exception as ex:
            log.exception("job failed")
            job.status, job.message = "failed", f"Could not read link: {ex}"

    def _guard(self, job: Job, tj: TrackJob, fn: Callable, *args) -> None:
        try:
            fn(job, tj, *args)
        except Exception as ex:
            log.error("track %s failed: %s\n%s", tj.sc.url, ex, traceback.format_exc())
            tj.status = FAILED
            tj.say(f"Error: {ex}")
        finally:
            self._maybe_finish(job)

    # ---------------------------------------------------------------- step 1: library

    def _check_library(self, job: Job, tj: TrackJob) -> None:
        settings = config.load()
        tj.status = CHECKING
        tj.say("Checking your Rekordbox library")
        name = textmatch.parse(tj.sc.artist, tj.sc.title)
        matches = rekordbox.LIBRARY.matches(name)
        if matches and matches[0][0] >= settings["library_match_auto"]:
            lib = matches[0][1]
            tj.status = IN_LIBRARY
            tj.library_match = lib.label()
            tj.existing_id = lib.id
            tj.say(f"Already in library: {lib.label()}")
            return
        if matches and matches[0][0] >= settings["library_match_review"]:
            opts = [{"id": t.id or t.path, "label": t.label(), "score": round(s), "path": t.path}
                    for s, t in matches[:5] if s >= settings["library_match_review"] - 10]
            self._ask(job, tj, Review(
                kind="library",
                question="Is this already in your library? Pick the matching track, or download it.",
                options=opts,
            ), self._after_library_review)
            return
        self._find_sources(job, tj)

    def _after_library_review(self, job: Job, tj: TrackJob, answer) -> None:
        if answer and answer != "download":
            tj.status = IN_LIBRARY
            tj.existing_id = answer
            opt = next((o for o in tj.review.options if o["id"] == answer), None) if tj.review else None
            tj.library_match = opt["label"] if opt else ""
            tj.say("You confirmed it's already in your library")
            return
        self._find_sources(job, tj)

    # ---------------------------------------------------------------- step 2-4: sources

    def _find_sources(self, job: Job, tj: TrackJob) -> None:
        settings = config.load()
        folder = Path(job.folder)
        tmp = config.DATA_DIR / "tmp" / job.id / str(tj.index)
        base = soundcloud.safe_name(f"{tj.sc.artist} - {tj.sc.title}")
        tj.status = DOWNLOADING

        # 2a. SoundCloud's own download button
        if tj.sc.downloadable:
            tj.say("SoundCloud free download available")
            try:
                p = soundcloud.download_free(tj.sc, tmp)
                return self._finish(job, tj, p, "SoundCloud free download")
            except Exception as ex:
                tj.say(f"SoundCloud download failed: {ex}")

        # 2b. Buy / Free Download link
        if tj.sc.purchase_url:
            kind = gates.classify(tj.sc.purchase_url)
            label = tj.sc.purchase_title or "Buy"
            tj.say(f"'{label}' link -> {tj.sc.purchase_url}")
            p = None
            if kind == "direct":
                p = gates.direct_download(tj.sc.purchase_url, tmp, base)
                if p is None:
                    kind = "gate"
            if kind in ("gate", "unknown") and p is None:
                res = gates.run_gate(tj.sc.purchase_url, tmp, base, settings, tj.say)
                tj.say(res.note)
                p = res.path
            if kind == "store":
                tj.say("Link goes to a store / streaming page, not a free file")
            if kind == "dead":
                tj.say("That download site has shut down")
            if p:
                return self._finish(job, tj, p, f"Free download ({label})")

        # 3. Soulseek
        self._soulseek(job, tj)

    def _soulseek(self, job: Job, tj: TrackJob) -> None:
        settings = config.load()
        sl = soulseek.SLSKD
        if not settings.get("soulseek_username"):
            tj.say("Soulseek skipped: add your Soulseek login in Settings")
            return self._rip(job, tj)
        if not sl.status().get("logged_in"):
            tj.say("Connecting to Soulseek...")
            sl.start()
            if not sl.wait_logged_in(45):
                tj.say("Soulseek not connected (is Soulseek QT using the same account?)")
                return self._rip(job, tj)

        name = textmatch.parse(tj.sc.artist, tj.sc.title)
        exclude = tj.exclude
        ranked: list[soulseek.Ranked] = tj.ranked
        if not ranked:
            files: list[dict] = []
            for q in soulseek.queries_for(name):
                tj.say(f"Soulseek search: \"{q}\"")
                try:
                    files += sl.search(q, settings["soulseek_search_timeout"])
                except Exception as ex:
                    tj.say(f"search failed: {ex}")
                    continue
                ranked = soulseek.rank(name, files, tj.sc.duration, settings["min_bitrate"])
                if soulseek.auto_pick(ranked, tj.sc.duration, settings["soulseek_auto_accept"]):
                    break
            tj.ranked = ranked
            tj.say(f"Soulseek: {len(files)} files found, {len(ranked)} plausible")

        autos = [r for r in soulseek.auto_pick(ranked, tj.sc.duration, settings["soulseek_auto_accept"])
                 if r.to_option()["id"] not in exclude]
        for r in autos[:4]:
            p = self._sl_download(tj, r, exclude)
            if p:
                return self._finish(job, tj, p, f"Soulseek ({r.cand['username']})")

        options = [r.to_option() for r in ranked if r.to_option()["id"] not in exclude][:8]
        if options:
            self._ask(job, tj, Review(
                kind="soulseek",
                question="Not sure which Soulseek file is right. Pick one, or skip to the SoundCloud rip.",
                options=options,
            ), self._after_soulseek_review)
            return
        tj.say("Nothing usable on Soulseek")
        self._rip(job, tj)

    def _sl_download(self, tj: TrackJob, r: soulseek.Ranked, exclude: set[str]) -> Path | None:
        opt = r.to_option()
        exclude.add(opt["id"])
        tj.say(f"Downloading {opt['file']} ({opt['quality']}) from {opt['user']}")
        settings = config.load()
        return soulseek.SLSKD.download(r.cand, settings["soulseek_download_timeout"], tj.say)

    def _after_soulseek_review(self, job: Job, tj: TrackJob, answer) -> None:
        ranked: list[soulseek.Ranked] = tj.ranked
        exclude = tj.exclude
        if not answer or answer == "none":
            return self._rip(job, tj)
        pick = next((r for r in ranked if r.to_option()["id"] == answer), None)
        if pick is None:
            return self._rip(job, tj)
        tj.status = DOWNLOADING
        p = self._sl_download(tj, pick, exclude)
        if p:
            return self._finish(job, tj, p, f"Soulseek ({pick.cand['username']}, picked by you)")
        tj.say("That download failed")
        self._soulseek(job, tj)

    def _rip(self, job: Job, tj: TrackJob) -> None:
        tj.status = DOWNLOADING
        tj.say("Last resort: saving the SoundCloud stream")
        tmp = config.DATA_DIR / "tmp" / job.id / str(tj.index)
        try:
            p = soundcloud.rip(tj.sc, tmp)
        except Exception as ex:
            tj.status = FAILED
            tj.say(f"Could not get this track anywhere ({ex})")
            return
        self._finish(job, tj, p, "SoundCloud rip (low quality)", comment=RIP_COMMENT)

    # ---------------------------------------------------------------- finishing

    def _finish(self, job: Job, tj: TrackJob, src: Path, source: str, comment: str = "") -> None:
        folder = Path(job.folder)
        folder.mkdir(parents=True, exist_ok=True)
        dest = gates._unique(folder / f"{soundcloud.safe_name(f'{tj.sc.artist} - {tj.sc.title}')}{src.suffix.lower()}")
        shutil.move(str(src), dest)
        tagging.ensure_tags(dest, tj.sc.artist, tj.sc.title, comment)
        meta = tagging.info(dest)
        tj.file_path = str(dest)
        tj.quality = tagging.quality_label(dest)
        tj.source = source
        tj.meta = meta
        tj.comment = comment
        rekordbox.LIBRARY.add_local(dest, tj.sc.artist, tj.sc.title, meta.get("length"))
        tj.status = DONE
        tj.say(f"Saved: {dest.name} [{tj.quality}] via {source}")

    # ---------------------------------------------------------------- reviews

    def _ask(self, job: Job, tj: TrackJob, review: Review, then: Callable) -> None:
        review.resume = then
        tj.review = review
        tj.status = NEEDS_REVIEW
        tj.say("Waiting for you: " + review.question)

    def answer(self, job_id: str, index: int, answer) -> bool:
        job = self.jobs.get(job_id)
        if not job or index >= len(job.tracks):
            return False
        tj = job.tracks[index]
        rv = tj.review
        if not rv or rv.event.is_set():
            return False
        rv.answer = answer
        rv.event.set()
        tj.status = QUEUED
        tj.say("Got your answer")
        self.pool.submit(self._guard, job, tj, rv.resume, answer)
        return True

    def skip_track(self, job_id: str, index: int) -> None:
        job = self.jobs.get(job_id)
        if job and index < len(job.tracks):
            tj = job.tracks[index]
            if tj.review:
                tj.review.event.set()
            tj.status = SKIPPED
            tj.say("Skipped by you")
            self._maybe_finish(job)

    # ---------------------------------------------------------------- step 5: Rekordbox

    def _maybe_finish(self, job: Job) -> None:
        if not job.tracks or any(t.status not in TERMINAL for t in job.tracks):
            return
        with self._lock:
            if job.id in self._finalizing:
                return
            self._finalizing.add(job.id)
        threading.Thread(target=self._finalize, args=(job,), daemon=True).start()

    def _finalize(self, job: Job) -> None:
        settings = config.load()
        items = []
        for t in job.tracks:
            if t.status == DONE and t.file_path:
                m = t.meta
                items.append(rekordbox.NewTrack(Path(t.file_path), t.sc.artist, t.sc.title, m.get("length"),
                                                m.get("bitrate"), m.get("sample_rate"), t.comment))
            elif t.status == IN_LIBRARY and settings["add_owned_tracks_to_playlist"] and t.existing_id:
                items.append(rekordbox.NewTrack(Path(""), t.sc.artist, t.sc.title, existing_id=t.existing_id))
        if not items:
            job.status, job.rekordbox_message = "done", "Nothing new to add to Rekordbox"
            return
        try:
            xml = rekordbox.write_xml(job.playlist, [i for i in items if not i.existing_id],
                                      config.DATA_DIR / "xml" / f"{soundcloud.safe_name(job.playlist)}.xml") \
                if any(not i.existing_id for i in items) else None
        except Exception as ex:
            xml = None
            log.warning("xml export failed: %s", ex)
        while rekordbox.rekordbox_running() and job.id not in self._skip_rb:
            job.status = "waiting_rekordbox"
            job.rekordbox_message = f"Close Rekordbox to add {len(items)} track(s) to playlist '{job.playlist}'"
            time.sleep(4)
        if job.id in self._skip_rb:
            job.status = "done"
            job.rekordbox_message = "Rekordbox step skipped" + (f" (XML for manual import: {xml})" if xml else "")
            return
        job.status = "running"
        job.rekordbox_message = "Adding to Rekordbox..."
        try:
            n, msg = rekordbox.add_to_playlist(settings, job.playlist, items)
            for t in job.tracks:
                if t.status == DONE:
                    t.rekordbox_added = True
            job.rekordbox_message = msg + ". Open Rekordbox and let it analyze the new tracks."
            job.status = "done"
        except Exception as ex:
            log.exception("rekordbox write failed")
            job.status = "done"
            job.rekordbox_message = (f"Could not write to Rekordbox ({ex}). "
                                     + (f"Import this XML instead: {xml}" if xml else ""))

    def skip_rekordbox(self, job_id: str) -> None:
        self._skip_rb.add(job_id)

    def retry_rekordbox(self, job_id: str) -> None:
        job = self.jobs.get(job_id)
        if job:
            self._skip_rb.discard(job_id)
            threading.Thread(target=self._finalize, args=(job,), daemon=True).start()


MANAGER = Manager()
