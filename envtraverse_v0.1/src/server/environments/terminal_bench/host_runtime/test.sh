#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
# Python's -m puts CWD before PYTHONPATH. Select this independent suite's
# tests package even when the caller's project also contains tests/__init__.py.
cd "$TB_HOST_DIR"
exec "$PYTHON" -m unittest discover -s "$TB_HOST_DIR/tests" -t "$TB_HOST_DIR" "$@"
