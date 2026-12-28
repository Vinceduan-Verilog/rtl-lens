#!/usr/bin/env bash
# Keep the opt-in port reader separate from the strict default.
set -euo pipefail
exec bash "$(dirname -- "$0")/build.sh" --bounded-ports "$@"
