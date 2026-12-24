#!/bin/bash
# fetch-ehyp.sh <outdir> — obtain an ehyp binary.
#   EHYP_BIN=/existing/ehyp  -> copied as-is
#   EHYP_RELEASE=v1.2.3      -> gh release download from easydev-org/easy-hypervisor
#   else                     -> clone easy-hypervisor at EHYP_REF (default main) and build static
set -euo pipefail
OUT="${1:?usage: fetch-ehyp.sh <outdir>}"
mkdir -p "$OUT"
if [ -n "${EHYP_BIN:-}" ] && [ -x "$EHYP_BIN" ]; then
  cp "$EHYP_BIN" "$OUT/ehyp"; chmod +x "$OUT/ehyp"; echo "$OUT/ehyp"; exit 0
fi
if [ -n "${EHYP_RELEASE:-}" ]; then
  gh release download "$EHYP_RELEASE" -R easydev-org/easy-hypervisor -p 'ehyp' -O "$OUT/ehyp" --clobber
  chmod +x "$OUT/ehyp"; echo "$OUT/ehyp"; exit 0
fi
REF="${EHYP_REF:-main}"
rm -rf "$OUT/src"
git clone --depth 1 --branch "$REF" https://github.com/easydev-org/easy-hypervisor "$OUT/src"
if ! command -v cargo >/dev/null 2>&1; then
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal >/dev/null
  export PATH="$HOME/.cargo/bin:$PATH"
fi
# build-static.sh compiles OpenH264/Opus for x86_64-unknown-linux-musl with musl-gcc/musl-cxx.sh,
# which needs musl-tools (x86_64-linux-musl-gcc) and nasm, plus protoc for the protobuf crates.
need=""
for t in protoc x86_64-linux-musl-gcc nasm gcc g++; do
  command -v "$t" >/dev/null 2>&1 || need="$need $t"
done
if [ -n "$need" ]; then
  sudo apt-get update -qq && sudo apt-get install -y --no-install-recommends \
      protobuf-compiler build-essential pkg-config musl-tools nasm >/dev/null
fi
( cd "$OUT/src" && sh scripts/build-static.sh )
cp "$OUT/src/dist/ehyp" "$OUT/ehyp"; chmod +x "$OUT/ehyp"; echo "$OUT/ehyp"
