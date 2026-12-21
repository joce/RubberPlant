#!/usr/bin/env bash
# Builds a self-contained Ubuntu 22.04 (glibc 2.35) linux-x64 Native AOT
# `rubberplant` binary suitable for Google Colab (Ubuntu 22.04 / 24.04) and
# modern Linux distros, using mcr.microsoft.com/dotnet/sdk:10.0-jammy.
#
# Usage:
#   bash scripts/build-linux-aot.sh [output-dir]
# Default output-dir: out/aot-linux-x64
set -euo pipefail

repo_root="$(cd "$(dirname "$0")/.." && pwd)"
out_rel="${1:-out/aot-linux-x64}"
case "$out_rel" in
  /*) out_abs="$out_rel" ;;
  *)  out_abs="$repo_root/$out_rel" ;;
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

image="${DOTNET_AOT_IMAGE:-mcr.microsoft.com/dotnet/sdk:10.0-jammy}"
docker_src="$(to_docker_path "$repo_root")"
docker_out="$(to_docker_path "$out_abs")"

MSYS_NO_PATHCONV=1 docker run --rm \
  -v "$docker_src:/src:ro" \
  -v "$docker_out:/out" \
  "$image" \
  bash -euo pipefail -c '
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends clang zlib1g-dev >/dev/null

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
    echo "Built Ubuntu 22.04 linux-x64 Native AOT binary: /out/rubberplant"
    ldd /out/rubberplant || true
  '
