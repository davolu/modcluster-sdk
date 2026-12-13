/*
 * ModCluster shared core: stable C ABI (C99, zero dependencies).
 *
 * Every language wrapper (Python, JS/TS via WASM, and the planned Go and Rust
 * bindings) talks to the same small set of functions declared here:
 *   - context lifecycle and a memory budget (max_memory_mb)
 *   - model handle lifecycle with least-recently-used (LRU) eviction metadata
 *   - native 4-bit .cr4 / .cr4g header parsing and a pluggable runtime hook
 *
 * Copyright 2026 David Oluyale / ModCluster. Licensed under the Apache License 2.0.
 */
#ifndef MODCLUSTER_CORE_H
#define MODCLUSTER_CORE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define MC_ABI_VERSION 1
#define MC_MAX_ID_LEN 128

/* Status codes (0 is success, negative is an error). */
#define MC_OK 0
#define MC_ERR_INVALID -1      /* bad argument */
#define MC_ERR_NOMEM -2        /* allocation failed */
#define MC_ERR_TOO_LARGE -3    /* model alone exceeds the memory budget */
#define MC_ERR_NOT_FOUND -4    /* unknown model id */
#define MC_ERR_IO -5           /* file could not be read */
#define MC_ERR_FORMAT -6       /* not a valid .cr4 / .cr4g file */
#define MC_ERR_NO_RUNTIME -7   /* no native cr4 runtime registered */

/* Runtime backends a model can use. */
typedef enum {
  MC_BACKEND_UNKNOWN = 0,
  MC_BACKEND_ONNX = 1,
  MC_BACKEND_CR4 = 2,
  MC_BACKEND_NUMPY = 3,
  MC_BACKEND_LIGHTGBM = 4,
  MC_BACKEND_CUSTOM = 5
} mc_backend;

typedef struct mc_ctx mc_ctx;

/* Called once for every model the core evicts to stay inside the budget. */
typedef void (*mc_evict_fn)(void *user, const char *model_id, uint64_t bytes);

const char *mc_version(void);
int mc_abi_version(void);
const char *mc_status_str(int status);
const char *mc_backend_name(mc_backend backend);
mc_backend mc_backend_from_name(const char *name);

/* Context lifecycle. max_memory_bytes == 0 means "no limit". */
mc_ctx *mc_ctx_create(uint64_t max_memory_bytes);
void mc_ctx_destroy(mc_ctx *ctx);
void mc_ctx_set_evict_callback(mc_ctx *ctx, mc_evict_fn fn, void *user);
int mc_ctx_set_budget(mc_ctx *ctx, uint64_t max_memory_bytes);
uint64_t mc_ctx_budget(const mc_ctx *ctx);
uint64_t mc_ctx_used_bytes(const mc_ctx *ctx);
int mc_ctx_loaded_count(const mc_ctx *ctx);
uint64_t mc_ctx_eviction_count(const mc_ctx *ctx);

/*
 * Model handles.
 * mc_model_acquire marks a model as loaded and most recently used. If it is new,
 * least-recently-used models are evicted (eviction callback fires) until it fits.
 * Returns MC_OK, or MC_ERR_TOO_LARGE when the model alone exceeds the budget.
 */
int mc_model_acquire(mc_ctx *ctx, const char *model_id, uint64_t bytes, mc_backend backend);
int mc_model_touch(mc_ctx *ctx, const char *model_id);
int mc_model_release(mc_ctx *ctx, const char *model_id);
int mc_model_is_loaded(const mc_ctx *ctx, const char *model_id);
/* i == 0 is the least recently used model. Returns NULL when out of range. */
const char *mc_model_lru_at(const mc_ctx *ctx, int i);

/* Native 4-bit .cr4 / .cr4g files (int4, group 64, fp16 scales). */
typedef struct {
  char magic[5];       /* "CR4" + version byte, or "CR4G"; NUL terminated for "CR4G" */
  int grouped;         /* 1 for .cr4g (CR4G), 0 for .cr4 (CR4\x01) */
  uint32_t vocab_size;
  uint32_t d_model;
  uint32_t n_layers;
  uint32_t d_inner;
  uint32_t d_state;
  uint32_t dt_rank;
} mc_cr4_header;

#define MC_CR4_HEADER_BYTES 28

int mc_cr4_parse_header(const uint8_t *buf, size_t len, mc_cr4_header *out);
int mc_cr4_read_header(const char *path, mc_cr4_header *out);

/*
 * Native runtime hook. A platform runtime (AVX-512 / OpenMP on servers, WASM
 * SIMD in browsers) registers one generate function; wrappers then call
 * mc_cr4_generate without knowing which runtime is behind it.
 * The function writes up to out_cap token ids into out and returns how many it wrote,
 * or a negative status.
 */
typedef int (*mc_cr4_generate_fn)(void *user, const char *model_path, const int32_t *ids,
                                  int n_ids, int max_new, int32_t *out, int out_cap);

void mc_cr4_register_runtime(mc_cr4_generate_fn fn, void *user);
int mc_cr4_has_runtime(void);
int mc_cr4_generate(const char *model_path, const int32_t *ids, int n_ids, int max_new,
                    int32_t *out, int out_cap);

#ifdef __cplusplus
}
#endif

#endif /* MODCLUSTER_CORE_H */
