#!/bin/bash
# Opens TrackGrabber in your browser (http://localhost:8484). Close this window to stop it.
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  ./setup.command
fi
exec .venv/bin/python -m app.main
