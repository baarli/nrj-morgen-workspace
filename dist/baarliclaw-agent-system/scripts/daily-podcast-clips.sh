#!/bin/bash
# Preserve the existing entry point and schedule. This job never sends media.
set -eu
umask 077
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 -B "$SCRIPT_DIR/podcast-clipper.py" daily "$@"
