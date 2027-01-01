#!/bin/bash
# 在Ubuntu 22.04的容器裡建Linux安裝檔：在越新的系統上建，要求的glibc越新，22.04與Debian 12就開不起來。
# Rust與Node沿用建置機上的那一份（掛進容器，唯讀），容器裡只裝系統套件。
# 跑法：desktop/scripts/build_linux.sh（要有docker；先跑過prepare_payload.py）
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
NODE=$(dirname "$(dirname "$(readlink -f "$(command -v node)")")")
RUST=$(dirname "$(dirname "$(rustup which cargo)")")
docker run --rm \
  -v "${ROOT}:/work" -v "${NODE}:/opt/node:ro" -v "${RUST}:/opt/rust:ro" \
  -e TAURI_CLI="${TAURI_CLI:?要指定tauri CLI的版本}" -e OWNER="$(id -u):$(id -g)" \
  -e APPIMAGE_EXTRACT_AND_RUN=1 -e CARGO_HOME=/tmp/cargo -e HOME=/tmp -e DEBIAN_FRONTEND=noninteractive \
  -w /work/desktop/src-tauri ubuntu:22.04 bash -euo pipefail -c '
    trap "chown -R \"$OWNER\" /work/desktop" EXIT
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends build-essential pkg-config curl wget file ca-certificates xdg-utils \
      libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev libxdo-dev libssl-dev patchelf >/dev/null
    export PATH=/opt/rust/bin:/opt/node/bin:$PATH
    npx --yes "$TAURI_CLI" build --bundles appimage,deb
  '
python3 "${ROOT}/desktop/scripts/check_glibc.py" 2.35 "${ROOT}/desktop/src-tauri/target/release/xConsole" "${ROOT}/desktop/build/payload"
