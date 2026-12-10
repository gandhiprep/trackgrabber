#!/bin/bash
# Opens TrackGrabber in your browser (http://localhost:8484). Close this window to stop it.
# (Everything is inside main so an update that replaces this file can't confuse the running script.)
main() {
  cd "$(dirname "$0")"
  if [ ! -x .venv/bin/python ]; then
    ./setup.command
  fi
  .venv/bin/python -m app.updater || true
  exec .venv/bin/python -m app.main
}
main "$@"
