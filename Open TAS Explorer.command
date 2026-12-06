#!/bin/zsh
# Finder can start this from any working directory, including paths with spaces.
SCRIPT_DIR=${0:A:h}
PYTHON=$(command -v python3)
if [[ -z "$PYTHON" && -x /opt/homebrew/bin/python3 ]]; then
  PYTHON=/opt/homebrew/bin/python3
fi
if [[ -z "$PYTHON" && -x /usr/local/bin/python3 ]]; then
  PYTHON=/usr/local/bin/python3
fi
if [[ -z "$PYTHON" ]]; then
  print 'TAS Explorer needs Python 3.11 or newer.'
  print 'Install Python from https://www.python.org/downloads/, then open this file again.'
  read '?Press Return to close this window…'
  exit 1
fi
exec "$PYTHON" "$SCRIPT_DIR/scripts/launch_explorer.py" --pause-on-error "$@"
