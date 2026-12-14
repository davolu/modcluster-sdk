// cr4gen: native CPU generation runtime (C, optional OpenMP and AVX-512) for 116M Mamba + identifier Copy-Head micro-specialists.
// Weights stay packed int4 (group 64, fp16 scales) in RAM; the tied LM head reads the same packed embedding.
// Recurrent state per layer (3-tap conv history + 1536 x 16 SSM state) makes every decode step O(1) in sequence length.
// Portable build: AVX-512 + F16C fast paths when the compiler targets them, plain C otherwise (any 64-bit CPU,
// including ARM). OpenMP is optional.
// Copy head: pointer attention over the last K=256 identifier-token positions (keys and hiddens cached), mixed with the LM
// distribution by a learned gate. Greedy decoding.
// Protocol (stdin, one request per line):
//   G <max_new> <n> <id_1> ... <id_n>        -> "O <k> <ids...> <prefill_s> <decode_s>"   (stops at EOT=0)
//   S <plen> <n> <id_1> ... <id_n>            -> "A <m> <argmax at positions plen-1 .. n-2>"  (teacher-forced parity)
//   Q                                          -> exit; stderr gets a JSON line with peak RSS
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <math.h>
#include <time.h>
#if defined(__AVX512F__) && defined(__F16C__)
#define MC_AVX512 1
#include <immintrin.h>
#endif
#ifdef _OPENMP
#include <omp.h>
#else
static inline int omp_get_thread_num(void) { return 0; }
static inline void omp_set_num_threads(int n) { (void)n; }
#endif
#include <sys/resource.h>

#define V 32768
#define DM 768
#define NL 24
#define DI 1536
#define NS 16
#define R 48
#define NXP (R + 2 * NS)
#define G 64
#define CH 128          // prefill chunk (tokens)
#define KC 256          // copy window (identifier positions)
#define DP 128          // copy head projection dim
#define MAXSEQ 8192

#ifdef MC_AVX512
static inline float h2f(uint16_t h) { return _cvtsh_ss(h); }
static inline __m512 vexp(__m512 x) {
    x = _mm512_min_ps(_mm512_max_ps(x, _mm512_set1_ps(-87.0f)), _mm512_set1_ps(88.0f));
    __m512 n = _mm512_roundscale_ps(_mm512_mul_ps(x, _mm512_set1_ps(1.44269504089f)), _MM_FROUND_TO_NEAREST_INT | _MM_FROUND_NO_EXC);
    __m512 r = _mm512_fnmadd_ps(n, _mm512_set1_ps(0.693145751953125f), x);
    r = _mm512_fnmadd_ps(n, _mm512_set1_ps(1.428606765330187e-06f), r);
    __m512 p = _mm512_set1_ps(1.0f / 720);
    p = _mm512_fmadd_ps(p, r, _mm512_set1_ps(1.0f / 120)); p = _mm512_fmadd_ps(p, r, _mm512_set1_ps(1.0f / 24));
    p = _mm512_fmadd_ps(p, r, _mm512_set1_ps(1.0f / 6)); p = _mm512_fmadd_ps(p, r, _mm512_set1_ps(0.5f));
    p = _mm512_fmadd_ps(p, r, _mm512_set1_ps(1.0f)); p = _mm512_fmadd_ps(p, r, _mm512_set1_ps(1.0f));
    return _mm512_scalef_ps(p, n);
}
static inline __m512 vlog(__m512 x) {
    __m512 k = _mm512_getexp_ps(x); __m512 m = _mm512_getmant_ps(x, _MM_MANT_NORM_1_2, _MM_MANT_SIGN_src);
    __mmask16 big = _mm512_cmp_ps_mask(m, _mm512_set1_ps(1.41421356f), _CMP_GT_OQ);
    m = _mm512_mask_mul_ps(m, big, m, _mm512_set1_ps(0.5f)); k = _mm512_mask_add_ps(k, big, k, _mm512_set1_ps(1.0f));
    __m512 s = _mm512_div_ps(_mm512_sub_ps(m, _mm512_set1_ps(1.0f)), _mm512_add_ps(m, _mm512_set1_ps(1.0f))); __m512 s2 = _mm512_mul_ps(s, s);
    __m512 p = _mm512_set1_ps(1.0f / 11);
    p = _mm512_fmadd_ps(p, s2, _mm512_set1_ps(1.0f / 9)); p = _mm512_fmadd_ps(p, s2, _mm512_set1_ps(1.0f / 7));
    p = _mm512_fmadd_ps(p, s2, _mm512_set1_ps(1.0f / 5)); p = _mm512_fmadd_ps(p, s2, _mm512_set1_ps(1.0f / 3));
    p = _mm512_fmadd_ps(p, s2, _mm512_set1_ps(1.0f));
    return _mm512_fmadd_ps(k, _mm512_set1_ps(0.69314718056f), _mm512_mul_ps(_mm512_mul_ps(_mm512_set1_ps(2.0f), s), p));
}
static inline __m512 vsilu(__m512 v) { return _mm512_div_ps(v, _mm512_add_ps(_mm512_set1_ps(1.0f), vexp(_mm512_sub_ps(_mm512_setzero_ps(), v)))); }
static inline __m512 vsoftplus(__m512 v) {
    __m512 a = _mm512_abs_ps(v);
    __m512 r = _mm512_add_ps(_mm512_max_ps(v, _mm512_setzero_ps()), vlog(_mm512_add_ps(_mm512_set1_ps(1.0f), vexp(_mm512_sub_ps(_mm512_setzero_ps(), a)))));
    return _mm512_mask_blend_ps(_mm512_cmp_ps_mask(v, _mm512_set1_ps(20.0f), _CMP_GT_OQ), r, v);
}
#else
static inline float h2f(uint16_t h) {
    uint32_t sgn = (uint32_t)(h & 0x8000) << 16, e = (h >> 10) & 0x1f, m = h & 0x3ff, bits;
    if (e == 0) {
        if (m == 0) bits = sgn;
        else { e = 127 - 15 + 1; while (!(m & 0x400)) { m <<= 1; e--; } m &= 0x3ff; bits = sgn | (e << 23) | (m << 13); }
    } else if (e == 31) bits = sgn | 0x7f800000u | (m << 13);
    else bits = sgn | ((e + 127 - 15) << 23) | (m << 13);
    float f; memcpy(&f, &bits, 4); return f;
}
static inline float softplusf(float v) { return v > 20.0f ? v : fmaxf(v, 0.0f) + log1pf(expf(-fabsf(v))); }
#endif
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + 1e-9 * t.tv_nsec; }

typedef struct { int rows, cols, pcols; const uint8_t* q; const uint16_t* s; } Q4;
typedef struct { float *norm, *convw, *convb, *dtb, *A, *D; Q4 in_proj, x_proj, dt_proj, out_proj; } Layer;
typedef struct { Q4 emb; Layer L[NL]; float *norm_f, *cq, *ck, *cg, cgb; uint8_t* blob; size_t nblob; } Model;

static size_t cur;
static Q4 take_q4(Model* m, int rows, int cols) {
    Q4 w; w.rows = rows; w.cols = cols; w.pcols = (cols + G - 1) / G * G;
    w.q = m->blob + cur; cur += (size_t)rows * w.pcols / 2;
    w.s = (const uint16_t*)(m->blob + cur); cur += (size_t)rows * (w.pcols / G) * 2; return w;
}
static float* take_h(Model* m, size_t n) {
    float* v = malloc(n * 4); const uint16_t* p = (const uint16_t*)(m->blob + cur);
    for (size_t i = 0; i < n; i++) v[i] = h2f(p[i]);
    cur += n * 2; return v;
}
static void load(Model* m, const char* path) {
    FILE* f = fopen(path, "rb"); if (!f) { perror(path); exit(1); }
    fseek(f, 0, SEEK_END); size_t n = ftell(f); fseek(f, 0, SEEK_SET);
    m->blob = malloc(n); m->nblob = n; if (fread(m->blob, 1, n, f) != n) { fprintf(stderr, "read fail\n"); exit(1); } fclose(f);
    if (memcmp(m->blob, "CR4G", 4)) { fprintf(stderr, "bad magic\n"); exit(1); }
    cur = 4 + 24;
    m->emb = take_q4(m, V, DM);
    for (int i = 0; i < NL; i++) {
        Layer* l = &m->L[i];
        l->norm = take_h(m, DM); l->in_proj = take_q4(m, 2 * DI, DM); l->convw = take_h(m, DI * 4); l->convb = take_h(m, DI);
        l->x_proj = take_q4(m, NXP, DI); l->dt_proj = take_q4(m, DI, R); l->dtb = take_h(m, DI);
        float* alog = take_h(m, DI * NS); l->A = malloc(DI * NS * 4);
        for (int c = 0; c < DI; c++) for (int s = 0; s < NS; s++) l->A[s * DI + c] = -expf(alog[c * NS + s]);
        free(alog);
        l->D = take_h(m, DI); l->out_proj = take_q4(m, DM, DI);
    }
    m->norm_f = take_h(m, DM); m->cq = take_h(m, DP * DM); m->ck = take_h(m, DP * DM); m->cg = take_h(m, 2 * DM);
    float* b = take_h(m, 1); m->cgb = b[0]; free(b);
    if (memcmp(m->blob + cur, "END!", 4)) { fprintf(stderr, "bad layout at %zu\n", cur); exit(1); }
}
#ifdef MC_AVX512
static inline void unpack_tile(const Q4* w, int o0, float* restrict wt) {
    const int rb = w->pcols / 2, ng = w->pcols / G;
    const __m512i ridx = _mm512_mullo_epi32(_mm512_setr_epi32(0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15), _mm512_set1_epi32(rb));
    const __m512i sidx = _mm512_mullo_epi32(_mm512_setr_epi32(0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15), _mm512_set1_epi32(ng * 2));
    const uint8_t* base = w->q + (size_t)o0 * rb; const uint8_t* sbase = (const uint8_t*)(w->s + (size_t)o0 * ng);
    const __m512i m15 = _mm512_set1_epi32(15), e8 = _mm512_set1_epi32(8);
    __m512 sc = _mm512_setzero_ps();
    for (int kb = 0; kb < w->cols; kb += 8) {
        if ((kb & (G - 1)) == 0) {
            __m512i sv = _mm512_i32gather_epi32(sidx, sbase + (kb / G) * 2, 1);
            sc = _mm512_cvtph_ps(_mm512_cvtepi32_epi16(_mm512_and_si512(sv, _mm512_set1_epi32(0xFFFF))));
        }
        __m512i v = _mm512_i32gather_epi32(ridx, base + kb / 2, 1);
        const int lim = (w->cols - kb) < 8 ? (w->cols - kb) : 8;
        for (int j = 0; j < lim; j++) {
            __m512i nib = _mm512_sub_epi32(_mm512_and_si512(_mm512_srli_epi32(v, 4 * j), m15), e8);
            _mm512_store_ps(wt + (kb + j) * 16, _mm512_mul_ps(_mm512_cvtepi32_ps(nib), sc));
        }
    }
}
#else
static inline void unpack_tile(const Q4* w, int o0, float* restrict wt) {
    const int rb = w->pcols / 2, ng = w->pcols / G;
    for (int r = 0; r < 16; r++) {
        const uint8_t* row = w->q + (size_t)(o0 + r) * rb; const uint16_t* sc = w->s + (size_t)(o0 + r) * ng;
        for (int g0 = 0; g0 < w->cols; g0 += G) {
            const float s = h2f(sc[g0 / G]); const int lim = (w->cols - g0) < G ? (w->cols - g0) : G;
            for (int k = g0; k < g0 + lim; k += 2) {
                const uint8_t b = row[k / 2];
                wt[k * 16 + r] = (float)((int)(b & 15) - 8) * s;
                if (k + 1 < w->cols) wt[(k + 1) * 16 + r] = (float)((int)(b >> 4) - 8) * s;
            }
        }
    }
}
#endif
#ifdef MC_AVX512
#define MICRO(T) \
static inline void micro##T(const float* X, int ldx, int I, const float* wt, const float* bias, float* Y, int ldy) { \
    __m512 acc[T]; __m512 b0 = bias ? _mm512_loadu_ps(bias) : _mm512_setzero_ps(); \
    for (int t = 0; t < T; t++) acc[t] = b0; \
    for (int k = 0; k < I; k++) { __m512 w = _mm512_load_ps(wt + k * 16); \
        for (int t = 0; t < T; t++) acc[t] = _mm512_fmadd_ps(_mm512_set1_ps(X[t * ldx + k]), w, acc[t]); } \
    for (int t = 0; t < T; t++) _mm512_storeu_ps(Y + t * ldy, acc[t]); }
MICRO(8) MICRO(4) MICRO(1)
#else
#define MICRO(T) \
static inline void micro##T(const float* X, int ldx, int I, const float* wt, const float* bias, float* Y, int ldy) { \
    for (int t = 0; t < T; t++) { float acc[16]; for (int r = 0; r < 16; r++) acc[r] = bias ? bias[r] : 0.0f; \
        const float* x = X + (size_t)t * ldx; \
        for (int k = 0; k < I; k++) { const float xv = x[k]; const float* w = wt + k * 16; for (int r = 0; r < 16; r++) acc[r] += xv * w[r]; } \
        for (int r = 0; r < 16; r++) Y[(size_t)t * ldy + r] = acc[r]; } }
MICRO(8) MICRO(4) MICRO(1)
#endif
#ifndef MC_AVX512
// plain-C fast path for short inputs (decode): dot products straight from the packed rows, no unpack buffer
static inline void rows_direct(const float* X, int L, int ldx, const Q4* w, const float* bias, float* Y, int ldy, int o0) {
    const int rb = w->pcols / 2, ng = w->pcols / G;
    for (int r = 0; r < 16; r++) {
        const uint8_t* row = w->q + (size_t)(o0 + r) * rb; const uint16_t* sc = w->s + (size_t)(o0 + r) * ng;
        for (int t = 0; t < L; t++) {
            const float* x = X + (size_t)t * ldx; float acc = 0.0f;
            for (int g0 = 0; g0 < w->cols; g0 += G) {
                const int lim = (w->cols - g0) < G ? (w->cols - g0) : G; float a = 0.0f;
                const uint8_t* p = row + g0 / 2; const float* xg = x + g0;
                if (lim == G) { for (int k = 0; k < G / 2; k++) a += (float)((int)(p[k] & 15) - 8) * xg[2 * k] + (float)((int)(p[k] >> 4) - 8) * xg[2 * k + 1]; }
                else for (int k = 0; k < lim; k++) a += (float)((int)((k & 1) ? (p[k / 2] >> 4) : (p[k / 2] & 15)) - 8) * xg[k];
                acc += a * h2f(sc[g0 / G]);
            }
            Y[(size_t)t * ldy + o0 + r] = acc + (bias ? bias[o0 + r] : 0.0f);
        }
    }
}
#endif
static inline void tile_body(const float* X, int L, int ldx, const Q4* w, const float* bias, float* Y, int ldy, int tile, float* buf) {
    const int o0 = tile * 16; 
#ifndef MC_AVX512
    if (L < 4) { rows_direct(X, L, ldx, w, bias, Y, ldy, o0); return; }
#endif
    unpack_tile(w, o0, buf);
    const float* bb = bias ? bias + o0 : NULL; int t = 0;
    for (; t + 8 <= L; t += 8) micro8(X + (size_t)t * ldx, ldx, w->cols, buf, bb, Y + (size_t)t * ldy + o0, ldy);
    for (; t + 4 <= L; t += 4) micro4(X + (size_t)t * ldx, ldx, w->cols, buf, bb, Y + (size_t)t * ldy + o0, ldy);
    for (; t < L; t++) micro1(X + (size_t)t * ldx, ldx, w->cols, buf, bb, Y + (size_t)t * ldy + o0, ldy);
}
static float* tbuf[256];
static void linear(const float* X, int L, int ldx, const Q4* w, const float* bias, float* Y, int ldy) {
    const int ntile = w->rows / 16;
    #pragma omp parallel
    {
        float* buf = tbuf[omp_get_thread_num()];
        #pragma omp for schedule(static)
        for (int tile = 0; tile < ntile; tile++) tile_body(X, L, ldx, w, bias, Y, ldy, tile, buf);
    }
}
static inline void rmsnorm(const float* x, const float* w, float* y) {
    double ss = 0; for (int i = 0; i < DM; i++) ss += (double)x[i] * x[i];
    const float r = 1.0f / sqrtf((float)(ss / DM) + 1e-5f);
    for (int i = 0; i < DM; i++) y[i] = x[i] * r * w[i];
}

typedef struct { float conv[NL][3 * DI]; float h[NL][NS * DI]; } State;   // conv: last 3 pre-conv inputs [t-3, t-2, t-1]; h stored [n][c]
typedef struct { float *x, *hn, *xz, *xc, *dbc, *dl, *y; } Work;
static void make_work(Work* w) {
    w->x = malloc(4 * CH * DM); w->hn = malloc(4 * CH * DM); w->xz = malloc(4 * CH * 2 * DI); w->xc = malloc(4 * CH * DI);
    w->dbc = malloc(4 * CH * NXP); w->dl = malloc(4 * CH * DI); w->y = malloc(4 * CH * DI);
}
#ifdef MC_AVX512
static void scan_block(const Layer* l, Work* w, float* hs, int L, int c0) {
    __m512 h[NS]; __m512 A[NS];
    for (int n = 0; n < NS; n++) { h[n] = _mm512_loadu_ps(&hs[(size_t)n * DI + c0]); A[n] = _mm512_loadu_ps(&l->A[(size_t)n * DI + c0]); }
    const __m512 Dv = _mm512_loadu_ps(&l->D[c0]);
    for (int t = 0; t < L; t++) {
        const __m512 dl = _mm512_loadu_ps(&w->dl[(size_t)t * DI + c0]); const __m512 xv = _mm512_loadu_ps(&w->xc[(size_t)t * DI + c0]);
        const float* B = &w->dbc[(size_t)t * NXP + R]; const float* C = B + NS; const __m512 dx = _mm512_mul_ps(dl, xv);
        __m512 yv = _mm512_setzero_ps();
        for (int n = 0; n < NS; n++) {
            h[n] = _mm512_fmadd_ps(vexp(_mm512_mul_ps(dl, A[n])), h[n], _mm512_mul_ps(dx, _mm512_set1_ps(B[n])));
            yv = _mm512_fmadd_ps(h[n], _mm512_set1_ps(C[n]), yv);
        }
        const __m512 z = _mm512_loadu_ps(&w->xz[(size_t)t * 2 * DI + DI + c0]);
        _mm512_storeu_ps(&w->y[(size_t)t * DI + c0], _mm512_mul_ps(_mm512_fmadd_ps(xv, Dv, yv), vsilu(z)));
    }
    for (int n = 0; n < NS; n++) _mm512_storeu_ps(&hs[(size_t)n * DI + c0], h[n]);
}
#else
static void scan_block(const Layer* l, Work* w, float* hs, int L, int c0) {
    for (int c = c0; c < c0 + 16; c++) {
        float h[NS]; for (int n = 0; n < NS; n++) h[n] = hs[(size_t)n * DI + c];
        for (int t = 0; t < L; t++) {
            const float dl = w->dl[(size_t)t * DI + c], xv = w->xc[(size_t)t * DI + c];
            const float* B = &w->dbc[(size_t)t * NXP + R]; const float* C = B + NS; float y = 0.0f;
            for (int n = 0; n < NS; n++) { h[n] = expf(dl * l->A[(size_t)n * DI + c]) * h[n] + dl * xv * B[n]; y += h[n] * C[n]; }
            const float z = w->xz[(size_t)t * 2 * DI + DI + c];
            w->y[(size_t)t * DI + c] = (xv * l->D[c] + y) * (z / (1.0f + expf(-z)));
        }
        for (int n = 0; n < NS; n++) hs[(size_t)n * DI + c] = h[n];
    }
}
#endif
// run L (<= CH) tokens from state st; writes final-normed hidden for each token into hout[t*DM]
static void forward(const Model* m, const int* ids, int L, State* st, Work* w, float* hout) {
    const int eng = DM / G;
    for (int t = 0; t < L; t++) {
        const uint8_t* p = m->emb.q + (size_t)ids[t] * (DM / 2); const uint16_t* s = m->emb.s + (size_t)ids[t] * eng; float* xr = &w->x[(size_t)t * DM];
        for (int k = 0; k < DM / 2; k++) { const float sc = h2f(s[(2 * k) / G]); xr[2 * k] = (float)((int)(p[k] & 15) - 8) * sc; xr[2 * k + 1] = (float)((int)(p[k] >> 4) - 8) * sc; }
    }
    for (int li = 0; li < NL; li++) {
        const Layer* l = &m->L[li]; float* cs = st->conv[li];
        for (int t = 0; t < L; t++) rmsnorm(&w->x[(size_t)t * DM], l->norm, &w->hn[(size_t)t * DM]);
        linear(w->hn, L, DM, &l->in_proj, NULL, w->xz, 2 * DI);
        #pragma omp parallel for schedule(static)
        for (int c = 0; c < DI; c++) {
            for (int t = 0; t < L; t++) {
                float a = l->convb[c];
                for (int j = 0; j < 4; j++) {
                    int tt = t - 3 + j;
                    float v = tt >= 0 ? w->xz[(size_t)tt * 2 * DI + c] : cs[(3 + tt) * DI + c];
                    a += l->convw[c * 4 + j] * v;
                }
                w->xc[(size_t)t * DI + c] = a / (1.0f + expf(-a));
            }
        }
        // update conv history with the last 3 pre-conv inputs
        float tmp[3 * DI];
        for (int j = 0; j < 3; j++) {
            int tt = L - 3 + j;
            for (int c = 0; c < DI; c++) tmp[j * DI + c] = tt >= 0 ? w->xz[(size_t)tt * 2 * DI + c] : cs[(3 + tt) * DI + c];
        }
        memcpy(cs, tmp, sizeof tmp);
        linear(w->xc, L, DI, &l->x_proj, NULL, w->dbc, NXP);
        linear(w->dbc, L, NXP, &l->dt_proj, l->dtb, w->dl, DI);
        #ifdef MC_AVX512
        for (size_t i = 0; i < (size_t)L * DI; i += 16) _mm512_storeu_ps(&w->dl[i], vsoftplus(_mm512_loadu_ps(&w->dl[i])));
#else
        for (size_t i = 0; i < (size_t)L * DI; i++) w->dl[i] = softplusf(w->dl[i]);
#endif
        #pragma omp parallel for schedule(static)
        for (int cb = 0; cb < DI / 16; cb++) scan_block(l, w, st->h[li], L, cb * 16);
        linear(w->y, L, DI, &l->out_proj, NULL, w->hn, DM);
        for (size_t i = 0; i < (size_t)L * DM; i++) w->x[i] += w->hn[i];
    }
    for (int t = 0; t < L; t++) rmsnorm(&w->x[(size_t)t * DM], m->norm_f, &hout[(size_t)t * DM]);
}

// identifier cache for the copy head
static uint8_t* ident;
typedef struct { int n; int tok[KC]; float k[KC][DP]; float h[KC][DM]; int head; } Cache;   // ring of the last KC identifier positions
static void cache_push(const Model* m, Cache* c, int tok, const float* h) {
    int slot = c->head; c->head = (c->head + 1) % KC; if (c->n < KC) c->n++;
    c->tok[slot] = tok; memcpy(c->h[slot], h, DM * 4);
    for (int o = 0; o < DP; o++) { float a = 0; const float* w = m->ck + (size_t)o * DM; for (int i = 0; i < DM; i++) a += w[i] * h[i]; c->k[slot][o] = a; }
}
static float logits[V], prob[V];
// next-token argmax of the mixture distribution given final hidden h (the cache already contains this position if it is an identifier)
static int predict(const Model* m, Cache* c, const float* h) {
    linear(h, 1, DM, &m->emb, NULL, logits, V);
    float mx = -1e30f; for (int i = 0; i < V; i++) if (logits[i] > mx) mx = logits[i];
    double z = 0; for (int i = 0; i < V; i++) { prob[i] = expf(logits[i] - mx); z += prob[i]; }
    float g = 1.0f;
    if (c->n > 0) {
        float q[DP]; for (int o = 0; o < DP; o++) { float a = 0; const float* w = m->cq + (size_t)o * DM; for (int i = 0; i < DM; i++) a += w[i] * h[i]; q[o] = a; }
        float sc[KC]; float smx = -1e30f;
        for (int j = 0; j < c->n; j++) { float a = 0; for (int o = 0; o < DP; o++) a += q[o] * c->k[j][o]; sc[j] = a / sqrtf((float)DP); if (sc[j] > smx) smx = sc[j]; }
        double sz = 0; for (int j = 0; j < c->n; j++) { sc[j] = expf(sc[j] - smx); sz += sc[j]; }
        float ctx[DM]; memset(ctx, 0, sizeof ctx);
        for (int j = 0; j < c->n; j++) { sc[j] /= (float)sz; for (int i = 0; i < DM; i++) ctx[i] += sc[j] * c->h[j][i]; }
        double a = m->cgb; for (int i = 0; i < DM; i++) a += (double)m->cg[i] * h[i] + (double)m->cg[DM + i] * ctx[i];
        g = 1.0f / (1.0f + expf(-(float)a));
        for (int i = 0; i < V; i++) prob[i] = g * (float)(prob[i] / z);
        for (int j = 0; j < c->n; j++) prob[c->tok[j]] += (1.0f - g) * sc[j];
    } else for (int i = 0; i < V; i++) prob[i] = (float)(prob[i] / z);
    int best = 0; for (int i = 1; i < V; i++) if (prob[i] > prob[best]) best = i;
    return best;
}
static float hbuf[CH * DM];
// feed tokens; returns final hidden of the last fed token in hlast
static void feed(const Model* m, const int* ids, int n, State* st, Work* w, Cache* c, float* hlast) {
    for (int s = 0; s < n; s += CH) {
        int L = n - s < CH ? n - s : CH;
        forward(m, ids + s, L, st, w, hbuf);
        for (int t = 0; t < L; t++) if (ident[ids[s + t]]) cache_push(m, c, ids[s + t], &hbuf[(size_t)t * DM]);
        memcpy(hlast, &hbuf[(size_t)(L - 1) * DM], DM * 4);
    }
}
int main(int argc, char** argv) {
    if (argc < 4) { fprintf(stderr, "usage: cr4gen MODEL.cr4g IDENT_MASK.u8 THREADS\n"); return 1; }
    omp_set_num_threads(atoi(argv[3]));
    for (int i = 0; i < 256; i++) tbuf[i] = aligned_alloc(64, sizeof(float) * DI * 16);
    double T0 = now(); Model m; load(&m, argv[1]);
    { FILE* f = fopen(argv[2], "rb"); ident = malloc(V); if (fread(ident, 1, V, f) != V) return 1; fclose(f); }
    fprintf(stderr, "{\"loaded\": true, \"load_s\": %.3f, \"model_file_MB\": %.1f}\n", now() - T0, m.nblob / 1e6); fflush(stderr);
    Work w; make_work(&w); State* st = malloc(sizeof(State)); Cache* c = malloc(sizeof(Cache));
    int* ids = malloc(sizeof(int) * MAXSEQ); int* out = malloc(sizeof(int) * MAXSEQ); float h[DM];
    char op;
    while (scanf(" %c", &op) == 1) {
        if (op == 'Q') break;
        int a, n; if (scanf("%d %d", &a, &n) != 2 || n < 1 || n > MAXSEQ) return 2;
        for (int i = 0; i < n; i++) if (scanf("%d", &ids[i]) != 1) return 3;
        memset(st, 0, sizeof(State)); c->n = 0; c->head = 0;
        if (op == 'G') {
            double t1 = now(); feed(&m, ids, n, st, &w, c, h); double tp = now() - t1; t1 = now(); int k = 0;
            while (k < a) {
                int nx = predict(&m, c, h); out[k++] = nx; if (nx == 0) break;
                feed(&m, &nx, 1, st, &w, c, h);
            }
            double td = now() - t1;
            printf("O %d", k); for (int i = 0; i < k; i++) printf(" %d", out[i]); printf(" %.4f %.4f\n", tp, td); fflush(stdout);
        } else if (op == 'S') {
            int plen = a; feed(&m, ids, plen, st, &w, c, h); int k = 0;
            for (int t = plen; t < n; t++) { out[k++] = predict(&m, c, h); feed(&m, &ids[t], 1, st, &w, c, h); }
            printf("A %d", k); for (int i = 0; i < k; i++) printf(" %d", out[i]); printf("\n"); fflush(stdout);
        }
    }
    struct rusage ru; getrusage(RUSAGE_SELF, &ru);
    fprintf(stderr, "{\"peak_rss_MB\": %.1f}\n", ru.ru_maxrss / 1024.0);
    return 0;
}
