/*
 * ModCluster shared core implementation (C99, no dependencies beyond libc).
 * Copyright 2026 David Oluyale / ModCluster. Licensed under the Apache License 2.0.
 */
#include "modcluster_core.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MC_VERSION_STR "0.1.0"

typedef struct mc_entry {
  char id[MC_MAX_ID_LEN];
  uint64_t bytes;
  mc_backend backend;
  struct mc_entry *prev; /* towards least recently used */
  struct mc_entry *next; /* towards most recently used */
} mc_entry;

struct mc_ctx {
  uint64_t budget;
  uint64_t used;
  uint64_t evictions;
  int count;
  mc_entry *lru_head; /* least recently used */
  mc_entry *lru_tail; /* most recently used */
  mc_evict_fn evict_fn;
  void *evict_user;
};

static mc_cr4_generate_fn g_cr4_fn = NULL;
static void *g_cr4_user = NULL;

const char *mc_version(void) { return MC_VERSION_STR; }
int mc_abi_version(void) { return MC_ABI_VERSION; }

const char *mc_status_str(int status) {
  switch (status) {
    case MC_OK: return "ok";
    case MC_ERR_INVALID: return "invalid argument";
    case MC_ERR_NOMEM: return "out of memory";
    case MC_ERR_TOO_LARGE: return "model exceeds memory budget";
    case MC_ERR_NOT_FOUND: return "model not loaded";
    case MC_ERR_IO: return "i/o error";
    case MC_ERR_FORMAT: return "invalid cr4 file";
    case MC_ERR_NO_RUNTIME: return "no native cr4 runtime registered";
    default: return "unknown status";
  }
}

static const char *k_backend_names[] = {"unknown", "onnx", "cr4", "numpy", "lightgbm", "custom"};

const char *mc_backend_name(mc_backend backend) {
  if ((int)backend < 0 || (int)backend > (int)MC_BACKEND_CUSTOM) return "unknown";
  return k_backend_names[backend];
}

mc_backend mc_backend_from_name(const char *name) {
  int i;
  if (!name) return MC_BACKEND_UNKNOWN;
  for (i = 1; i <= (int)MC_BACKEND_CUSTOM; i++) {
    if (strcmp(name, k_backend_names[i]) == 0) return (mc_backend)i;
  }
  return MC_BACKEND_UNKNOWN;
}

mc_ctx *mc_ctx_create(uint64_t max_memory_bytes) {
  mc_ctx *ctx = (mc_ctx *)calloc(1, sizeof(mc_ctx));
  if (!ctx) return NULL;
  ctx->budget = max_memory_bytes;
  return ctx;
}

void mc_ctx_destroy(mc_ctx *ctx) {
  mc_entry *e, *n;
  if (!ctx) return;
  for (e = ctx->lru_head; e; e = n) {
    n = e->next;
    free(e);
  }
  free(ctx);
}

void mc_ctx_set_evict_callback(mc_ctx *ctx, mc_evict_fn fn, void *user) {
  if (!ctx) return;
  ctx->evict_fn = fn;
  ctx->evict_user = user;
}

uint64_t mc_ctx_budget(const mc_ctx *ctx) { return ctx ? ctx->budget : 0; }
uint64_t mc_ctx_used_bytes(const mc_ctx *ctx) { return ctx ? ctx->used : 0; }
int mc_ctx_loaded_count(const mc_ctx *ctx) { return ctx ? ctx->count : 0; }
uint64_t mc_ctx_eviction_count(const mc_ctx *ctx) { return ctx ? ctx->evictions : 0; }

static mc_entry *find_entry(const mc_ctx *ctx, const char *id) {
  mc_entry *e;
  for (e = ctx->lru_head; e; e = e->next) {
    if (strcmp(e->id, id) == 0) return e;
  }
  return NULL;
}

static void unlink_entry(mc_ctx *ctx, mc_entry *e) {
  if (e->prev) e->prev->next = e->next; else ctx->lru_head = e->next;
  if (e->next) e->next->prev = e->prev; else ctx->lru_tail = e->prev;
  e->prev = e->next = NULL;
}

static void append_mru(mc_ctx *ctx, mc_entry *e) {
  e->prev = ctx->lru_tail;
  e->next = NULL;
  if (ctx->lru_tail) ctx->lru_tail->next = e; else ctx->lru_head = e;
  ctx->lru_tail = e;
}

static void evict_one(mc_ctx *ctx, mc_entry *e) {
  unlink_entry(ctx, e);
  ctx->used -= e->bytes;
  ctx->count--;
  ctx->evictions++;
  if (ctx->evict_fn) ctx->evict_fn(ctx->evict_user, e->id, e->bytes);
  free(e);
}

/* Evict least recently used entries (never 'keep') until used + incoming fits. */
static void make_room(mc_ctx *ctx, uint64_t incoming, const mc_entry *keep) {
  mc_entry *e;
  if (ctx->budget == 0) return;
  e = ctx->lru_head;
  while (e && ctx->used + incoming > ctx->budget) {
    mc_entry *next = e->next;
    if (e != keep) evict_one(ctx, e);
    e = next;
  }
}

int mc_ctx_set_budget(mc_ctx *ctx, uint64_t max_memory_bytes) {
  if (!ctx) return MC_ERR_INVALID;
  ctx->budget = max_memory_bytes;
  make_room(ctx, 0, ctx->lru_tail);
  return MC_OK;
}

int mc_model_acquire(mc_ctx *ctx, const char *model_id, uint64_t bytes, mc_backend backend) {
  mc_entry *e;
  if (!ctx || !model_id || !model_id[0] || strlen(model_id) >= MC_MAX_ID_LEN) return MC_ERR_INVALID;
  e = find_entry(ctx, model_id);
  if (e) {
    unlink_entry(ctx, e);
    append_mru(ctx, e);
    return MC_OK;
  }
  if (ctx->budget && bytes > ctx->budget) return MC_ERR_TOO_LARGE;
  make_room(ctx, bytes, NULL);
  e = (mc_entry *)calloc(1, sizeof(mc_entry));
  if (!e) return MC_ERR_NOMEM;
  strncpy(e->id, model_id, MC_MAX_ID_LEN - 1);
  e->bytes = bytes;
  e->backend = backend;
  append_mru(ctx, e);
  ctx->used += bytes;
  ctx->count++;
  return MC_OK;
}

int mc_model_touch(mc_ctx *ctx, const char *model_id) {
  mc_entry *e;
  if (!ctx || !model_id) return MC_ERR_INVALID;
  e = find_entry(ctx, model_id);
  if (!e) return MC_ERR_NOT_FOUND;
  unlink_entry(ctx, e);
  append_mru(ctx, e);
  return MC_OK;
}

int mc_model_release(mc_ctx *ctx, const char *model_id) {
  mc_entry *e;
  if (!ctx || !model_id) return MC_ERR_INVALID;
  e = find_entry(ctx, model_id);
  if (!e) return MC_ERR_NOT_FOUND;
  unlink_entry(ctx, e);
  ctx->used -= e->bytes;
  ctx->count--;
  free(e);
  return MC_OK;
}

int mc_model_is_loaded(const mc_ctx *ctx, const char *model_id) {
  if (!ctx || !model_id) return 0;
  return find_entry(ctx, model_id) != NULL;
}

const char *mc_model_lru_at(const mc_ctx *ctx, int i) {
  mc_entry *e;
  if (!ctx || i < 0) return NULL;
  for (e = ctx->lru_head; e && i > 0; e = e->next) i--;
  return e ? e->id : NULL;
}

static uint32_t rd_u32le(const uint8_t *p) {
  return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

int mc_cr4_parse_header(const uint8_t *buf, size_t len, mc_cr4_header *out) {
  if (!buf || !out) return MC_ERR_INVALID;
  if (len < MC_CR4_HEADER_BYTES) return MC_ERR_FORMAT;
  if (buf[0] != 'C' || buf[1] != 'R' || buf[2] != '4') return MC_ERR_FORMAT;
  memset(out, 0, sizeof(*out));
  out->magic[0] = 'C'; out->magic[1] = 'R'; out->magic[2] = '4';
  if (buf[3] == 'G') {
    out->grouped = 1;
    out->magic[3] = 'G';
  } else if (buf[3] == 1) {
    out->grouped = 0;
    out->magic[3] = '1';
  } else {
    return MC_ERR_FORMAT;
  }
  out->vocab_size = rd_u32le(buf + 4);
  out->d_model = rd_u32le(buf + 8);
  out->n_layers = rd_u32le(buf + 12);
  out->d_inner = rd_u32le(buf + 16);
  out->d_state = rd_u32le(buf + 20);
  out->dt_rank = rd_u32le(buf + 24);
  if (!out->vocab_size || !out->d_model || !out->n_layers) return MC_ERR_FORMAT;
  return MC_OK;
}

int mc_cr4_read_header(const char *path, mc_cr4_header *out) {
  uint8_t buf[MC_CR4_HEADER_BYTES];
  size_t got;
  FILE *f;
  if (!path || !out) return MC_ERR_INVALID;
  f = fopen(path, "rb");
  if (!f) return MC_ERR_IO;
  got = fread(buf, 1, sizeof(buf), f);
  fclose(f);
  return mc_cr4_parse_header(buf, got, out);
}

void mc_cr4_register_runtime(mc_cr4_generate_fn fn, void *user) {
  g_cr4_fn = fn;
  g_cr4_user = user;
}

int mc_cr4_has_runtime(void) { return g_cr4_fn != NULL; }

int mc_cr4_generate(const char *model_path, const int32_t *ids, int n_ids, int max_new,
                    int32_t *out, int out_cap) {
  if (!g_cr4_fn) return MC_ERR_NO_RUNTIME;
  if (!model_path || (n_ids > 0 && !ids) || n_ids < 0 || max_new < 0 || (out_cap > 0 && !out)) return MC_ERR_INVALID;
  return g_cr4_fn(g_cr4_user, model_path, ids, n_ids, max_new, out, out_cap);
}
