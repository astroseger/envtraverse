#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
if [[ $# -gt 1 || ( $# -eq 1 && "${1-}" != --if-missing ) ]]; then
    printf 'Usage: %s [--if-missing]\n' "$0" >&2
    exit 2
fi

# Pin the tag to this Dockerfile and the host account.
digest=$(sha256sum "$script_dir/Dockerfile")
image="iter-chatgpt-accounts:${digest:0:12}-uid$(id -u)-gid$(id -g)"
exec 9>>"/tmp/${image//:/-}.build.lock"
flock 9
if [[ "${1-}" == --if-missing ]]; then
    existing=$(docker image ls --quiet --filter "reference=$image")
    if [[ -n "$existing" ]]; then
        printf '%s\n' "$image"
        exit 0
    fi
fi

# Never send the account directories to the Docker daemon as build context.
docker build --build-arg "USER_ID=$(id -u)" --build-arg "GROUP_ID=$(id -g)" \
    -t "$image" - < "$script_dir/Dockerfile" >&2
printf '%s\n' "$image"
