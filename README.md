# TrackGrabber

Paste a SoundCloud track or playlist link. TrackGrabber gets every song you don't already own and puts it in a Rekordbox playlist with the same name.

For each track it:

1. **Checks your Rekordbox library.** If you already have it, it skips it. A different remix counts as a new song; an extended or radio edit of the same version doesn't. If it isn't sure, it asks you.
2. **Tries SoundCloud's own free download** or the **Buy / Free Download link**. For download gates (Hypeddit, Pumpyoursound, Gaterush, Downloadgater and similar) it clicks through the steps: SoundCloud follow, like and repost are actually done, and Instagram, YouTube and Spotify-style steps are just opened and closed (no login).
3. **Searches Soulseek** several ways (artist + title + remixer, title + remixer, artist + title, title only). It prefers WAV/AIFF, then FLAC, then 320 MP3, and goes down to 128 kbps only if nothing better matches. When it isn't sure which file is right, it shows you a shortlist next to the SoundCloud version.
4. **Last resort:** saves the SoundCloud stream (marked "low quality" in the Rekordbox comment).
5. **Adds the new tracks to the Rekordbox playlist** (made if it doesn't exist, added to if it does). Rekordbox must be closed for this step; the app waits and tells you. Your library is backed up first.

Files go to `~/Downloads/<playlist name>/`.

## Install (once)

Works on any Mac, Apple silicon or Intel. Do this once on each Mac you use.

1. Download this repo: green **Code** button → **Download ZIP**. If your browser didn't unzip it, double-click the zip. You get a folder called `trackgrabber-main` in Downloads.
2. Move it somewhere permanent and run setup. macOS blocks double-clicking scripts downloaded from the internet ("Apple could not verify…"), so open **Terminal** (Applications → Utilities → Terminal) and paste this:

   ```bash
   mkdir -p ~/Applications && mv ~/Downloads/trackgrabber-main ~/Applications/TrackGrabber && bash ~/Applications/TrackGrabber/setup.command
   ```

   If you move the folder later, run `setup.command` again from its new place so the app can find it.

   It installs everything into the folder and into `~/Library/Application Support/TrackGrabber`. It takes a few minutes. Setup also creates a **TrackGrabber** app in the Applications folder inside your home folder. Open it from Spotlight (Cmd+Space, type TrackGrabber) or drag it to the Dock. If macOS ever blocks a file again, go to **System Settings → Privacy & Security**, scroll down, and click **Open Anyway**.

## Use

1. Open the **TrackGrabber** app (or, in Terminal: `bash ~/Applications/TrackGrabber/start.command`). Your browser opens at http://localhost:8484. Keep the Terminal window open while you use it.
2. First time only, open **Settings**:
   - Enter your **Soulseek username and password**. Quit Soulseek QT while TrackGrabber runs, because one account can only be online once.
   - Enter the **email for gates** (some download gates ask for one).
   - Click **Connect accounts** and log in to SoundCloud and Spotify in the Chrome window that opens, then quit that window with Cmd+Q. (Logging in from your usual browser doesn't count, because this window keeps its own logins. Instagram is never logged into: those steps are just opened and closed.) Download gates reuse those logins.
   - Optional but recommended: add a **GitHub token** (instructions are in Settings). Then the app sends a problem report to the trackgrabber repo after any run where something went wrong, and installs fixes from it each time it starts.
3. Paste a link, check the playlist name, and click **Grab**. Tracks marked **Needs you** have a question waiting.
4. Something looks wrong? Click **Report a problem** on the run and say what happened.

## Using more than one Mac

Code updates reach every Mac by themselves once each has a GitHub token in Settings. These stay separate on each Mac, on purpose:

- **Settings and logins.** Enter them once per Mac, and click **Connect accounts** on each. Don't copy the `TrackGrabber` data folder between Macs: it holds passwords, and macOS ties the browser logins to the Mac they were made on.
- **Rekordbox library.** The app reads and writes the library on the Mac it runs on. A song you only own on the other Mac counts as missing, so run it on the Mac that has your main library.
- **Soulseek.** One account can only be online once, so quit TrackGrabber on one Mac before opening it on the other.

## Good to know

- Everything personal (passwords, logins, settings) stays on your Mac in `~/Library/Application Support/TrackGrabber`, never in this repo.
- Rekordbox backups from before each write: `~/Library/Application Support/TrackGrabber/rekordbox-backups` (last 10 kept).
- If writing to Rekordbox ever fails, the app also saves the playlist as XML in `.../TrackGrabber/xml`. In Rekordbox, show the XML in the sidebar via Preferences → View → rekordbox xml, then drag the playlist in.
- New tracks show in Rekordbox un-analysed; let Rekordbox analyse them as usual.
- Logs: `~/Library/Application Support/TrackGrabber/logs`. Problem reports are also saved in `logs/reports`.
- Re-running a link is safe: songs already downloaded are reused, and earlier SoundCloud rips are replaced if a better copy turns up.
- Rips are a last resort and are marked "SoundCloud stream rip (low quality)" in the file's comment. Major-label tracks on SoundCloud are locked (DRM) and can't be ripped at all, so for those it's the free download or Soulseek.
- If Soulseek isn't connected, tracks wait (up to 10 minutes) instead of falling back to a rip. The usual cause is Soulseek QT being open with the same account.

## For developers

Python 3.12, FastAPI, Playwright, yt-dlp, pyrekordbox, slskd.

Code layout:

- `app/sources/`: where track lists come from (SoundCloud today).
- `app/acquire/`: ways to get a file (download gates, Soulseek).
- `app/libraries/`: DJ libraries the app reads and writes (Rekordbox today).
- `app/textmatch.py`, `app/tagging.py`, `app/models.py`: shared matching, tagging and data types.
- `app/pipeline.py`, `app/main.py`, `app/updater.py`, `app/report.py`: the app itself. `app.main` and `app.updater` must stay at these paths, because installed copies start and update through them.
 Run tests with `.venv/bin/python -m pytest tests`. The Rekordbox tests need `RB_TESTDATA` pointing at pyrekordbox's `.testdata/rekordbox 6` folder.
