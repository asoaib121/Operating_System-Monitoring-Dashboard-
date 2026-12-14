#!/usr/bin/env bash
#
# Small helper to start the dashboard.
#
#   ./run.sh          -> LOCAL mode (binds 127.0.0.1:5000)
#   ./run.sh --vm     -> VM mode    (binds 0.0.0.0:5000)
#
# Any extra arguments are passed straight to app.py
# (e.g. ./run.sh --port 8080).

set -e

# Always run from the folder that contains this script.
cd "$(dirname "$0")"

# Use the virtual environment if one exists, otherwise system python3.
if [ -d "venv" ]; then
    # shellcheck disable=SC1091
    source venv/bin/activate
fi

exec python3 app.py "$@"
