#!/usr/bin/env bash
# Builds a self-contained Ubuntu 22.04 (glibc 2.35) linux-x64 Native AOT
# `rubberplant` binary suitable for Google Colab (Ubuntu 22.04 / 24.04) and
# modern Linux distros, installing the exact .NET SDK pinned in global.json.
#
# Usage:
#   bash scripts/build-linux-aot.sh [output-dir]
# Default output-dir: out/aot-linux-x64
set -euo pipefail

repo_root="$(cd "$(dirname "$0")/.." && pwd)"
out_rel="${1:-out/aot-linux-x64}"
case "$out_rel" in
  /*|[A-Za-z]:/*|[A-Za-z]:\\*) out_abs="$out_rel" ;;
  *)                           out_abs="$repo_root/$out_rel" ;;
esac

if ! command -v docker >/dev/null 2>&1; then
  echo "error: docker is required to build the Ubuntu 22.04 linux-x64 Native AOT binary" >&2
  exit 1
fi

to_docker_path() {
  if command -v cygpath >/dev/null 2>&1; then
    cygpath -m "$1"
  else
    printf '%s' "$1"
  fi
}

mkdir -p "$out_abs"

image="${UBUNTU_AOT_IMAGE:-ubuntu:22.04}"
docker_src="$(to_docker_path "$repo_root")"
docker_out="$(to_docker_path "$out_abs")"

chown_env=()
if [ "$(uname -s)" = "Linux" ]; then
  chown_env=(-e "HOST_UID=$(id -u)" -e "HOST_GID=$(id -g)")
fi

MSYS_NO_PATHCONV=1 docker run --rm \
  --platform linux/amd64 \
  "${chown_env[@]}" \
  -v "$docker_src:/src:ro" \
  -v "$docker_out:/out" \
  "$image" \
  bash -euo pipefail -c '
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends \
      ca-certificates curl clang zlib1g-dev libicu70 >/dev/null

    curl -fsSL https://dot.net/v1/dotnet-install.sh -o /tmp/dotnet-install.sh
    bash /tmp/dotnet-install.sh --jsonfile /src/global.json --install-dir /root/.dotnet --no-path
    export DOTNET_ROOT=/root/.dotnet
    export PATH="$DOTNET_ROOT:$PATH"

    work=/tmp/rp-aot-work
    rm -rf "$work"
    mkdir -p "$work/src"
    cp /src/Directory.Build.props /src/Directory.Packages.props /src/global.json "$work/"
    for proj in RubberPlant.Core RubberPlant.Backends RubberPlant.Synth RubberPlant.Cli; do
      mkdir -p "$work/src/$proj"
      (cd "/src/src/$proj" && tar --exclude=bin --exclude=obj -cf - .) | tar -xf - -C "$work/src/$proj"
    done

    cd "$work"
    dotnet publish src/RubberPlant.Cli -c Release -r linux-x64 --nologo -o /out
    chmod +x /out/rubberplant
    /out/rubberplant --help >/dev/null
    if [ -n "${HOST_UID:-}" ] && [ -n "${HOST_GID:-}" ]; then
      chown -R "$HOST_UID:$HOST_GID" /out/rubberplant*
    fi
    echo "Built Ubuntu 22.04 linux-x64 Native AOT binary: /out/rubberplant"
    ldd /out/rubberplant || true
  '
