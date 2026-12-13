#!/usr/bin/env bash
# Build the ModCluster shared core to WebAssembly for the browser runtime (modcluster/web).
# Requires Emscripten (https://emscripten.org): source emsdk_env.sh first so that emcc is on PATH.
# Output: build/wasm/modcluster_core.js + build/wasm/modcluster_core.wasm (SIMD enabled).
set -euo pipefail
cd "$(dirname "$0")"
if ! command -v emcc >/dev/null 2>&1; then
  echo "emcc not found: install and activate Emscripten (emsdk) first" >&2
  exit 1
fi
mkdir -p build/wasm
EXPORTS='["_mc_version","_mc_abi_version","_mc_status_str","_mc_ctx_create","_mc_ctx_destroy","_mc_ctx_set_budget","_mc_ctx_used_bytes","_mc_ctx_loaded_count","_mc_model_acquire","_mc_model_touch","_mc_model_release","_mc_model_is_loaded","_mc_model_lru_at","_mc_cr4_parse_header","_mc_cr4_has_runtime","_malloc","_free"]'
emcc -std=c99 -O3 -msimd128 -Iinclude src/modcluster_core.c \
  -sMODULARIZE=1 -sEXPORT_ES6=1 -sEXPORT_NAME=createModClusterCore \
  -sALLOW_MEMORY_GROWTH=1 -sENVIRONMENT=web,worker,node \
  -sEXPORTED_FUNCTIONS="$EXPORTS" \
  -sEXPORTED_RUNTIME_METHODS='["cwrap","ccall","UTF8ToString","stringToUTF8","HEAPU8"]' \
  -o build/wasm/modcluster_core.js
echo "built build/wasm/modcluster_core.js and build/wasm/modcluster_core.wasm"
