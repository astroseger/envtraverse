#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/../../minecraft_realtime_v2/host_runtime/common.sh"
export PYTHONPATH="$MC_PACKAGE_DIR/../../../..:$PYTHONPATH"
if [[ "${1:-}" != --help && "${1:-}" != -h ]]; then
    require_host
fi
exec "$PYTHON" -u -m environments.minecraft_realtime_endless_hardcore_v2.runtime "$@"
