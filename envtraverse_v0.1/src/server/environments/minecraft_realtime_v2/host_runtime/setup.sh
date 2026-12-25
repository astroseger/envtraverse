#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
if (($#)); then
    [[ "$#" == 1 && ( "$1" == --help || "$1" == -h ) ]] || { echo 'Usage: setup.sh' >&2; exit 2; }
    echo 'Build the default Minecraft images using the Docker layer cache. Custom images are left alone.'
    exit 0
fi
require_host
exec "$PYTHON" -m minecraft_realtime_v2.images
