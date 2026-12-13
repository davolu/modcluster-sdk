/* Self-test for the ModCluster shared core. Build and run with: make test */
#include "modcluster_core.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int g_failures = 0;
static int g_checks = 0;
#define CHECK(cond) do { g_checks++; if (!(cond)) { g_failures++; fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); } } while (0)

#define MB (1024ULL * 1024ULL)

static char g_evicted[16][MC_MAX_ID_LEN];
static int g_n_evicted = 0;
static void on_evict(void *user, const char *id, uint64_t bytes) {
  (void)user; (void)bytes;
  if (g_n_evicted < 16) strncpy(g_evicted[g_n_evicted++], id, MC_MAX_ID_LEN - 1);
}

static void test_names(void) {
  CHECK(strcmp(mc_version(), "0.1.0") == 0);
  CHECK(mc_abi_version() == MC_ABI_VERSION);
  CHECK(mc_backend_from_name("onnx") == MC_BACKEND_ONNX);
  CHECK(mc_backend_from_name("cr4") == MC_BACKEND_CR4);
  CHECK(mc_backend_from_name("lightgbm") == MC_BACKEND_LIGHTGBM);
  CHECK(mc_backend_from_name("nope") == MC_BACKEND_UNKNOWN);
  CHECK(strcmp(mc_backend_name(MC_BACKEND_NUMPY), "numpy") == 0);
  CHECK(strcmp(mc_status_str(MC_ERR_TOO_LARGE), "model exceeds memory budget") == 0);
}

static void test_lru_eviction(void) {
  mc_ctx *ctx = mc_ctx_create(100 * MB);
  CHECK(ctx != NULL);
  mc_ctx_set_evict_callback(ctx, on_evict, NULL);
  g_n_evicted = 0;
  CHECK(mc_model_acquire(ctx, "privacy/pii-detector", 40 * MB, MC_BACKEND_ONNX) == MC_OK);
  CHECK(mc_model_acquire(ctx, "legal/risk-flagger", 40 * MB, MC_BACKEND_ONNX) == MC_OK);
  CHECK(mc_ctx_used_bytes(ctx) == 80 * MB);
  CHECK(mc_model_touch(ctx, "privacy/pii-detector") == MC_OK); /* now risk-flagger is LRU */
  CHECK(strcmp(mc_model_lru_at(ctx, 0), "legal/risk-flagger") == 0);
  CHECK(mc_model_acquire(ctx, "code-review/js-injection-eval", 60 * MB, MC_BACKEND_CR4) == MC_OK);
  CHECK(g_n_evicted == 1 && strcmp(g_evicted[0], "legal/risk-flagger") == 0);
  CHECK(!mc_model_is_loaded(ctx, "legal/risk-flagger"));
  CHECK(mc_model_is_loaded(ctx, "privacy/pii-detector"));
  CHECK(mc_ctx_used_bytes(ctx) == 100 * MB);
  CHECK(mc_ctx_loaded_count(ctx) == 2);
  CHECK(mc_ctx_eviction_count(ctx) == 1);
  /* Re-acquiring a loaded model only refreshes recency. */
  CHECK(mc_model_acquire(ctx, "privacy/pii-detector", 40 * MB, MC_BACKEND_ONNX) == MC_OK);
  CHECK(strcmp(mc_model_lru_at(ctx, 1), "privacy/pii-detector") == 0);
  CHECK(mc_ctx_used_bytes(ctx) == 100 * MB);
  /* A model bigger than the whole budget is refused and nothing is evicted. */
  CHECK(mc_model_acquire(ctx, "huge/model", 101 * MB, MC_BACKEND_CR4) == MC_ERR_TOO_LARGE);
  CHECK(mc_ctx_loaded_count(ctx) == 2);
  /* Shrinking the budget evicts down to fit, keeping the most recent model. */
  CHECK(mc_ctx_set_budget(ctx, 50 * MB) == MC_OK);
  CHECK(mc_ctx_loaded_count(ctx) == 1);
  CHECK(mc_model_is_loaded(ctx, "privacy/pii-detector"));
  CHECK(mc_model_release(ctx, "privacy/pii-detector") == MC_OK);
  CHECK(mc_model_release(ctx, "privacy/pii-detector") == MC_ERR_NOT_FOUND);
  CHECK(mc_ctx_used_bytes(ctx) == 0 && mc_ctx_loaded_count(ctx) == 0);
  CHECK(mc_model_lru_at(ctx, 0) == NULL);
  mc_ctx_destroy(ctx);
}

static void test_unlimited(void) {
  int i;
  char id[32];
  mc_ctx *ctx = mc_ctx_create(0);
  for (i = 0; i < 50; i++) {
    snprintf(id, sizeof(id), "suite/m%d", i);
    CHECK(mc_model_acquire(ctx, id, 64 * MB, MC_BACKEND_CR4) == MC_OK);
  }
  CHECK(mc_ctx_loaded_count(ctx) == 50);
  CHECK(mc_ctx_eviction_count(ctx) == 0);
  CHECK(mc_model_acquire(ctx, "", 1, MC_BACKEND_ONNX) == MC_ERR_INVALID);
  mc_ctx_destroy(ctx);
}

static void put_u32(uint8_t *p, uint32_t v) { p[0] = v & 255; p[1] = (v >> 8) & 255; p[2] = (v >> 16) & 255; p[3] = (v >> 24) & 255; }

static void test_cr4_header(void) {
  uint8_t buf[MC_CR4_HEADER_BYTES];
  mc_cr4_header h;
  const char *real;
  memcpy(buf, "CR4G", 4);
  put_u32(buf + 4, 32768); put_u32(buf + 8, 768); put_u32(buf + 12, 24);
  put_u32(buf + 16, 1536); put_u32(buf + 20, 16); put_u32(buf + 24, 48);
  CHECK(mc_cr4_parse_header(buf, sizeof(buf), &h) == MC_OK);
  CHECK(h.grouped == 1 && h.vocab_size == 32768 && h.d_model == 768 && h.n_layers == 24);
  CHECK(h.d_inner == 1536 && h.d_state == 16 && h.dt_rank == 48);
  buf[3] = 1;
  CHECK(mc_cr4_parse_header(buf, sizeof(buf), &h) == MC_OK && h.grouped == 0);
  buf[3] = 'X';
  CHECK(mc_cr4_parse_header(buf, sizeof(buf), &h) == MC_ERR_FORMAT);
  CHECK(mc_cr4_parse_header(buf, 10, &h) == MC_ERR_FORMAT);
  CHECK(mc_cr4_read_header("/nonexistent/file.cr4g", &h) == MC_ERR_IO);
  real = getenv("MODCLUSTER_TEST_CR4");
  if (real && real[0]) {
    int st = mc_cr4_read_header(real, &h);
    CHECK(st == MC_OK);
    if (st == MC_OK) printf("real cr4 header: %s vocab=%u d_model=%u layers=%u\n", real, h.vocab_size, h.d_model, h.n_layers);
  }
}

static int fake_runtime(void *user, const char *path, const int32_t *ids, int n, int max_new, int32_t *out, int cap) {
  int i, k = max_new < cap ? max_new : cap;
  (void)path;
  *(int *)user += 1;
  for (i = 0; i < k; i++) out[i] = (n > 0 ? ids[n - 1] : 0) + i + 1;
  return k;
}

static void test_runtime_hook(void) {
  int32_t ids[3] = {5, 6, 7}, out[8];
  int calls = 0;
  mc_cr4_register_runtime(NULL, NULL);
  CHECK(!mc_cr4_has_runtime());
  CHECK(mc_cr4_generate("m.cr4g", ids, 3, 4, out, 8) == MC_ERR_NO_RUNTIME);
  mc_cr4_register_runtime(fake_runtime, &calls);
  CHECK(mc_cr4_has_runtime());
  CHECK(mc_cr4_generate("m.cr4g", ids, 3, 4, out, 8) == 4);
  CHECK(out[0] == 8 && out[3] == 11 && calls == 1);
  CHECK(mc_cr4_generate("m.cr4g", ids, -1, 4, out, 8) == MC_ERR_INVALID);
  mc_cr4_register_runtime(NULL, NULL);
}

int main(void) {
  test_names();
  test_lru_eviction();
  test_unlimited();
  test_cr4_header();
  test_runtime_hook();
  printf("modcluster core: %d checks, %d failures\n", g_checks, g_failures);
  return g_failures ? 1 : 0;
}
