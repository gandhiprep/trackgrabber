# TrackGrabber: instructions for coding agents

A local Mac web app (FastAPI backend in `app/`, single page in `static/index.html`, served at http://localhost:8484). Personal use only: the SoundCloud ripping and Soulseek features are not part of any paid product.

Engineering process: [gandhiprep/engineering-harness](https://github.com/gandhiprep/engineering-harness) `WORKFLOW.md`. That repo may not be checked out next to this one, so the rules that matter are repeated here.

## Tests (verified 2026-12-31: 16 passed, 1 skipped)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q tests
```

Run them before every push. A behavior change gets a focused test in `tests/` first (watch it fail, then make it pass). A bug fix gets a regression test.

## Simulated user testing

Every user-visible change also gets a simulated user test before it is called done, following [skills/simulated-user-testing](https://github.com/gandhiprep/engineering-harness/blob/main/skills/simulated-user-testing/SKILL.md). First list the blast radius, which is everything the change can touch:

- the pipeline steps: library check, SoundCloud download, gates, Soulseek search, stream fallback
- the Rekordbox playlist write and its backup
- Settings and stored logins
- the problem report and the self-updater

Then walk the UI as a DJ who pastes a playlist link and expects new tracks in Rekordbox. Rekordbox, Soulseek and real logins exist only on Jai's Mac. Where you can't run them, mark those steps as unverified. Never fake a pass.

## Design review: updates stop without it

Any change to `static/` needs a design review by someone who didn't build it, at phone and desktop size, saved in `design-review/`. CI fails without one, and the app won't install the update. Steps and the reviewer's prompt are in `design-review/README.md`. Start with `python3 scripts/design_review.py status`. Don't edit the baseline, the config or the check to get past it. Text the page gets from `app/` isn't covered, so have the reviewer look at that too when you change it.

## Before you ask Jai or merge

- Finish every check before you merge, on the route people really take to it. If you can't check a part people depend on, hold it back. Jai should never be the one who finds the problem.
- Do setup, settings and checks yourself wherever you have access. Look up the current state before asking Jai for anything, and ask only for what Jai alone can do.
- Pick the browser yourself, a cloud one where the app can run there, so Jai's own isn't disturbed.

Never commit anything from `~/Library/Application Support/TrackGrabber` (passwords, logins, settings).
