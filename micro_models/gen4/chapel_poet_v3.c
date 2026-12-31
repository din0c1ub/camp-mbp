/*
 * chapel_poet_v3.c — Camp MBP Gen 4 (CPOE v3) Pure-C Q4_0 Inference Engine
 * Backbone: SmolLM2-360M (32L, dim=960, hidden=2560, 15Q/5KV GQA, NeoX RoPE, tied 49K vocab)
 * Superpowers:
 *   - Q4_0 Block-32 weights (~221 MiB single shared core, 0 MiB idle RAM)
 *   - Optional mmap-ed 64 MiB O(1) INT8 DeepSeek Engram (ENG2) + multi-delta Cartridge Algebra (+ / -)
 *   - Built-in LatentMAS Silent Telepathy: --think-steps <m>, --save-kv <file>, --load-kv <file>
 *   - Built-in Platonic-Context Layer-8 state export: --dump-layer <L> <file.f32>
 *   - Multi-threaded Q4_0 matvec via pthreads (--threads 1..4)
 */
#define _POSIX_C_SOURCE 200809L
#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#if defined(__ARM_NEON) || defined(__aarch64__)
#include <arm_neon.h>
#elif defined(__AVX2__)
#include <immintrin.h>
#endif

#define ENGRAM_HEADS 11
#define MAX_DELTAS 8
#define PAD_SENTINEL 0xFFFFFFFFULL

typedef struct __attribute__((packed)) {
    float s;
    uint8_t q[16]; // 32 signed 4-bit ints in [-7..+7] biased by +8 (low nibble first)
} Q4Block;

typedef struct __attribute__((packed)) {
    char magic[4];
    uint32_t version;
    uint32_t vocab_size;
    uint32_t dim;
    uint32_t hidden_dim;
    uint32_t n_layers;
    uint32_t n_heads;
    uint32_t n_kv_heads;
    uint32_t max_seq_len;
    uint32_t engram_dim;
    uint32_t engram_slots;
    uint32_t engram_l0;
    uint32_t engram_l1;
    uint32_t n_merges;
    float rope_theta;
    float rms_eps;
    float emb_rms;
} CPO3Header;

typedef struct __attribute__((packed)) {
    char magic[4];
    uint32_t version;
    uint32_t n_slots;
    uint32_t engram_dim;
    uint32_t n_heads;
    float scale;
    uint8_t pad[40];
} ENG2Header;

typedef struct __attribute__((packed)) {
    char magic[4]; // "LKV3"
    uint32_t n_layers;
    uint32_t kv_dim;
    uint32_t n_tokens;
} LKVHeader;

typedef struct __attribute__((packed)) {
    char magic[4]; // "LOR1"
    uint32_t version;
    uint32_t start_layer;
    uint32_t end_layer;
    uint32_t rank;
    float scale;
    uint8_t pad[8];
} LOR1Header;

typedef struct {
    const float *a;   // [rank, in_dim]
    const float *bt;  // [rank, out_dim] (pre-transposed B for contiguous axpy!)
} LoraProj;

typedef struct {
    LoraProj q, k, v, o, gate, up, down;
} LoraLayer;

typedef struct {
    void *mmap_base;
    size_t mmap_size;
    LOR1Header h;
    LoraLayer *layers; // indexed by [0 .. n_layers-1]; NULL pointers outside [start_layer, end_layer)
    float scale_mult;
} LoraMap;

typedef struct { uint16_t a, b, m; } MergeRule;

typedef struct {
    const float *wv, *wq, *wk, *q_norm, *k_norm;
    float gate_bias;
} EngramSite;

typedef struct {
    const float *rms_att;
    const Q4Block *wq, *wk, *wv, *wo;
    const float *rms_ffn;
    const Q4Block *w_gate, *w_up, *w_down;
} LayerW;

typedef struct {
    void *mmap_base;
    size_t mmap_size;
    CPO3Header h;
    const uint16_t *byte_to_tid;
    uint8_t **vocab;
    uint16_t *vocab_len;
    const MergeRule *merges;
    const uint16_t *canon_lut;
    const Q4Block *tok_emb;
    EngramSite sites[2];
    LayerW *layers;
    const float *rms_final;
    const float *latent_wa; // [dim, dim] row-major (x @ Wa -> out[j] = sum_i x[i] * Wa[i*dim + j])
    // Fast hash table for BPE merge lookup: key = ((uint32)a << 16) | b -> rank
    uint32_t *mht_keys;
    int32_t *mht_rank;
    uint32_t mht_mask;
} Model;

typedef struct {
    void *mmap_base;
    size_t mmap_size;
    ENG2Header h;
    const int8_t *table;
    int sign;
} EngramMap;

/* --- SplitMix64 11-head Engram Hashing (bit-identical to engram_hash.py) --- */
static inline uint64_t mix64(uint64_t x) {
    x ^= x >> 30; x *= 0xBF58476D1CE4E5B9ULL;
    x ^= x >> 27; x *= 0x94D049BB133111EBULL;
    x ^= x >> 31;
    return x;
}

static inline uint32_t hash_head(uint32_t hid, uint64_t a, uint64_t b, uint64_t d, uint64_t e, uint32_t mask) {
    uint64_t h = 0x9E3779B97F4A7C15ULL * (uint64_t)(hid + 1);
    h = mix64(h ^ a); h = mix64(h ^ b); h = mix64(h ^ d); h = mix64(h ^ e);
    return (uint32_t)(h & (uint64_t)mask);
}

static void compute_slots_at(const int *toks, const uint16_t *canon_lut, int pos, uint32_t mask, uint32_t out[ENGRAM_HEADS]) {
    uint64_t r0 = (uint64_t)toks[pos];
    uint64_t r1 = (pos >= 1) ? (uint64_t)toks[pos - 1] : PAD_SENTINEL;
    uint64_t c[9];
    for (int k = 0; k < 9; k++) c[k] = (pos >= k) ? (uint64_t)canon_lut[toks[pos - k]] : PAD_SENTINEL;
    out[0] = hash_head(0, r1, r0, 0, 0, mask);
    out[1] = hash_head(1, c[1], c[0], 0, 0, mask);
    out[2] = hash_head(2, c[2], c[1], c[0], 0, mask);
    out[3] = hash_head(3, c[3], c[2], c[1], c[0], mask);
    out[4] = hash_head(4, c[2], c[0], 0, 0, mask);
    out[5] = hash_head(5, c[3], c[0], 0, 0, mask);
    out[6] = hash_head(6, c[4], c[0], 0, 0, mask);
    out[7] = hash_head(7, c[5], c[0], 0, 0, mask);
    out[8] = hash_head(8, c[6], c[0], 0, 0, mask);
    out[9] = hash_head(9, c[7], c[0], 0, 0, mask);
    out[10] = hash_head(10, c[8], c[4], c[0], 0, mask);
}

/* --- Multi-threaded Q4_0 matvec with persistent pthread pool --- */
typedef struct {
    float *out;
    const float *x;
    const Q4Block *w;
    int rows, cols;
} MvTask;

static void matvec_q4_slice(float *out, const float *x, const Q4Block *w, int cols, int r0, int r1) {
    int nb = cols / 32;
#if defined(__ARM_NEON) || defined(__aarch64__)
    const uint8x16_t mask_lo = vdupq_n_u8(0x0F);
    const int8x16_t bias8 = vdupq_n_s8(-8);
    for (int r = r0; r < r1; r++) {
        const Q4Block *row = w + (size_t)r * nb;
        float32x4_t acc_total = vdupq_n_f32(0.0f);
        for (int b = 0; b < nb; b++) {
            uint8x16_t raw = vld1q_u8(row[b].q);
            int8x16_t lo = vaddq_s8(vreinterpretq_s8_u8(vandq_u8(raw, mask_lo)), bias8);
            int8x16_t hi = vaddq_s8(vreinterpretq_s8_u8(vshrq_n_u8(raw, 4)), bias8);
            const float *xb = x + b * 32;
            int16x8_t lo0 = vmovl_s8(vget_low_s8(lo));
            int16x8_t lo1 = vmovl_s8(vget_high_s8(lo));
            int16x8_t hi0 = vmovl_s8(vget_low_s8(hi));
            int16x8_t hi1 = vmovl_s8(vget_high_s8(hi));
            float32x4_t a0 = vmulq_f32(vcvtq_f32_s32(vmovl_s16(vget_low_s16(lo0))),  vld1q_f32(xb + 0));
            float32x4_t a1 = vmulq_f32(vcvtq_f32_s32(vmovl_s16(vget_high_s16(lo0))), vld1q_f32(xb + 4));
            a0 = vfmaq_f32(a0, vcvtq_f32_s32(vmovl_s16(vget_low_s16(lo1))),  vld1q_f32(xb + 8));
            a1 = vfmaq_f32(a1, vcvtq_f32_s32(vmovl_s16(vget_high_s16(lo1))), vld1q_f32(xb + 12));
            a0 = vfmaq_f32(a0, vcvtq_f32_s32(vmovl_s16(vget_low_s16(hi0))),  vld1q_f32(xb + 16));
            a1 = vfmaq_f32(a1, vcvtq_f32_s32(vmovl_s16(vget_high_s16(hi0))), vld1q_f32(xb + 20));
            a0 = vfmaq_f32(a0, vcvtq_f32_s32(vmovl_s16(vget_low_s16(hi1))),  vld1q_f32(xb + 24));
            a1 = vfmaq_f32(a1, vcvtq_f32_s32(vmovl_s16(vget_high_s16(hi1))), vld1q_f32(xb + 28));
            acc_total = vfmaq_n_f32(acc_total, vaddq_f32(a0, a1), row[b].s);
        }
        out[r] = vaddvq_f32(acc_total);
    }
#elif defined(__AVX2__)
    const __m128i mask_lo = _mm_set1_epi8(0x0F);
    const __m128i bias8 = _mm_set1_epi8(-8);
    for (int r = r0; r < r1; r++) {
        const Q4Block *row = w + (size_t)r * nb;
        __m256 acc_total = _mm256_setzero_ps();
        for (int b = 0; b < nb; b++) {
            __m128i raw = _mm_loadu_si128((const __m128i *)row[b].q);
            __m128i lo = _mm_add_epi8(_mm_and_si128(raw, mask_lo), bias8);
            __m128i hi = _mm_add_epi8(_mm_and_si128(_mm_srli_epi16(raw, 4), mask_lo), bias8);
            const float *xb = x + b * 32;
            __m256 a0 = _mm256_mul_ps(_mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(lo)), _mm256_loadu_ps(xb + 0));
            __m256 a1 = _mm256_mul_ps(_mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_srli_si128(lo, 8))), _mm256_loadu_ps(xb + 8));
            a0 = _mm256_fmadd_ps(_mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(hi)), _mm256_loadu_ps(xb + 16), a0);
            a1 = _mm256_fmadd_ps(_mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_srli_si128(hi, 8))), _mm256_loadu_ps(xb + 24), a1);
            acc_total = _mm256_fmadd_ps(_mm256_add_ps(a0, a1), _mm256_set1_ps(row[b].s), acc_total);
        }
        __m128 vlow = _mm256_castps256_ps128(acc_total);
        __m128 vhigh = _mm256_extractf128_ps(acc_total, 1);
        vlow = _mm_add_ps(vlow, vhigh);
        __m128 shuf = _mm_movehdup_ps(vlow);
        __m128 sums = _mm_add_ps(vlow, shuf);
        shuf = _mm_movehl_ps(shuf, sums);
        sums = _mm_add_ss(sums, shuf);
        out[r] = _mm_cvtss_f32(sums);
    }
#else
    for (int r = r0; r < r1; r++) {
        const Q4Block *row = w + (size_t)r * nb;
        float sum = 0.0f;
        for (int b = 0; b < nb; b++) {
            const uint8_t *q = row[b].q;
            const float *xb = x + b * 32;
            float acc = 0.0f;
            for (int k = 0; k < 16; k++) {
                uint8_t byte = q[k];
                float v0 = (float)((int)(byte & 0x0F) - 8);
                float v1 = (float)((int)(byte >> 4) - 8);
                acc += v0 * xb[k] + v1 * xb[k + 16];
            }
            sum += row[b].s * acc;
        }
        out[r] = sum;
    }
#endif
}

#define MAX_POOL_THREADS 8
typedef struct {
    pthread_mutex_t mu;
    pthread_cond_t cv_start;
    pthread_cond_t cv_done;
    pthread_t tids[MAX_POOL_THREADS];
    int n_threads;
    int initialized;
    int shutdown;
    uint64_t gen;
    int active_workers;
    MvTask task;
} ThreadPool;

static ThreadPool g_pool;

typedef struct { int tid; } WorkerArg;
static WorkerArg g_wargs[MAX_POOL_THREADS];

static void *pool_worker(void *arg) {
    int tid = ((WorkerArg *)arg)->tid;
    uint64_t my_gen = 0;
    for (;;) {
        pthread_mutex_lock(&g_pool.mu);
        while (g_pool.gen == my_gen && !g_pool.shutdown) {
            pthread_cond_wait(&g_pool.cv_start, &g_pool.mu);
        }
        if (g_pool.shutdown) { pthread_mutex_unlock(&g_pool.mu); return NULL; }
        my_gen = g_pool.gen;
        MvTask t = g_pool.task;
        int nt = g_pool.n_threads;
        pthread_mutex_unlock(&g_pool.mu);

        int chunk = (t.rows + nt - 1) / nt;
        int r0 = tid * chunk, r1 = r0 + chunk;
        if (r0 < t.rows) {
            if (r1 > t.rows) r1 = t.rows;
            matvec_q4_slice(t.out, t.x, t.w, t.cols, r0, r1);
        }

        pthread_mutex_lock(&g_pool.mu);
        if (--g_pool.active_workers == 0) pthread_cond_signal(&g_pool.cv_done);
        pthread_mutex_unlock(&g_pool.mu);
    }
}

static void pool_ensure(int n_threads) {
    if (n_threads <= 1) return;
    if (n_threads > MAX_POOL_THREADS) n_threads = MAX_POOL_THREADS;
    if (g_pool.initialized) return;
    pthread_mutex_init(&g_pool.mu, NULL);
    pthread_cond_init(&g_pool.cv_start, NULL);
    pthread_cond_init(&g_pool.cv_done, NULL);
    g_pool.n_threads = n_threads;
    g_pool.gen = 0;
    g_pool.shutdown = 0;
    g_pool.initialized = 1;
    for (int t = 1; t < n_threads; t++) {
        g_wargs[t].tid = t;
        pthread_create(&g_pool.tids[t], NULL, pool_worker, &g_wargs[t]);
    }
}

static void matvec_q4(float *out, const float *x, const Q4Block *w, int rows, int cols, int n_threads) {
    if (n_threads <= 1 || rows < 128) {
        matvec_q4_slice(out, x, w, cols, 0, rows);
        return;
    }
    pool_ensure(n_threads);
    int nt = g_pool.n_threads;
    pthread_mutex_lock(&g_pool.mu);
    g_pool.task = (MvTask){out, x, w, rows, cols};
    g_pool.active_workers = nt - 1;
    g_pool.gen++;
    pthread_cond_broadcast(&g_pool.cv_start);
    pthread_mutex_unlock(&g_pool.mu);

    int chunk = (rows + nt - 1) / nt;
    matvec_q4_slice(out, x, w, cols, 0, chunk < rows ? chunk : rows);

    pthread_mutex_lock(&g_pool.mu);
    while (g_pool.active_workers > 0) pthread_cond_wait(&g_pool.cv_done, &g_pool.mu);
    pthread_mutex_unlock(&g_pool.mu);
}

static void matvec_f32(float *out, const float *x, const float *w, int rows, int cols) {
    for (int r = 0; r < rows; r++) {
        const float *row = w + (size_t)r * cols;
        float s = 0.0f;
        for (int c = 0; c < cols; c++) s += row[c] * x[c];
        out[r] = s;
    }
}

static void add_lora(float *out, const float *x, const LoraProj *lp, int out_dim, int in_dim, int rank, float scale) {
    if (!lp || !lp->a) return;
    float tmp[64];
    if (rank > 64) rank = 64;
#if defined(__ARM_NEON) || defined(__aarch64__)
    for (int r = 0; r < rank; r++) {
        const float *ar = lp->a + (size_t)r * in_dim;
        float32x4_t a0 = vdupq_n_f32(0.0f), a1 = vdupq_n_f32(0.0f);
        int c = 0;
        for (; c + 8 <= in_dim; c += 8) {
            a0 = vfmaq_f32(a0, vld1q_f32(ar + c),     vld1q_f32(x + c));
            a1 = vfmaq_f32(a1, vld1q_f32(ar + c + 4), vld1q_f32(x + c + 4));
        }
        float s = vaddvq_f32(vaddq_f32(a0, a1));
        for (; c < in_dim; c++) s += ar[c] * x[c];
        tmp[r] = s * scale;
    }
    for (int r = 0; r < rank; r++) {
        float sc = tmp[r];
        const float *br = lp->bt + (size_t)r * out_dim;
        int o = 0;
        for (; o + 8 <= out_dim; o += 8) {
            vst1q_f32(out + o,     vfmaq_n_f32(vld1q_f32(out + o),     vld1q_f32(br + o),     sc));
            vst1q_f32(out + o + 4, vfmaq_n_f32(vld1q_f32(out + o + 4), vld1q_f32(br + o + 4), sc));
        }
        for (; o < out_dim; o++) out[o] += sc * br[o];
    }
#elif defined(__AVX2__)
    for (int r = 0; r < rank; r++) {
        const float *ar = lp->a + (size_t)r * in_dim;
        __m256 a0 = _mm256_setzero_ps(), a1 = _mm256_setzero_ps();
        int c = 0;
        for (; c + 16 <= in_dim; c += 16) {
            a0 = _mm256_fmadd_ps(_mm256_loadu_ps(ar + c),     _mm256_loadu_ps(x + c),     a0);
            a1 = _mm256_fmadd_ps(_mm256_loadu_ps(ar + c + 8), _mm256_loadu_ps(x + c + 8), a1);
        }
        a0 = _mm256_add_ps(a0, a1);
        __m128 vl = _mm256_castps256_ps128(a0), vh = _mm256_extractf128_ps(a0, 1);
        vl = _mm_add_ps(vl, vh);
        __m128 sh = _mm_movehdup_ps(vl); vl = _mm_add_ps(vl, sh);
        sh = _mm_movehl_ps(sh, vl); vl = _mm_add_ss(vl, sh);
        float s = _mm_cvtss_f32(vl);
        for (; c < in_dim; c++) s += ar[c] * x[c];
        tmp[r] = s * scale;
    }
    for (int r = 0; r < rank; r++) {
        __m256 vsc = _mm256_set1_ps(tmp[r]);
        const float *br = lp->bt + (size_t)r * out_dim;
        int o = 0;
        for (; o + 16 <= out_dim; o += 16) {
            _mm256_storeu_ps(out + o,     _mm256_fmadd_ps(_mm256_loadu_ps(br + o),     vsc, _mm256_loadu_ps(out + o)));
            _mm256_storeu_ps(out + o + 8, _mm256_fmadd_ps(_mm256_loadu_ps(br + o + 8), vsc, _mm256_loadu_ps(out + o + 8)));
        }
        for (; o < out_dim; o++) out[o] += tmp[r] * br[o];
    }
#else
    for (int r = 0; r < rank; r++) {
        const float *ar = lp->a + (size_t)r * in_dim;
        float s = 0.0f;
        for (int c = 0; c < in_dim; c++) s += ar[c] * x[c];
        tmp[r] = s * scale;
    }
    for (int r = 0; r < rank; r++) {
        float sc = tmp[r];
        const float *br = lp->bt + (size_t)r * out_dim;
        for (int o = 0; o < out_dim; o++) out[o] += sc * br[o];
    }
#endif
}

static void rmsnorm(float *out, const float *x, const float *w, int dim, float eps) {
    float ss = 0.0f;
    for (int i = 0; i < dim; i++) ss += x[i] * x[i];
    float inv = 1.0f / sqrtf(ss / (float)dim + eps);
    for (int i = 0; i < dim; i++) out[i] = x[i] * inv * w[i];
}

static void dequant_row_q4(float *out, const Q4Block *mat, int row_idx, int cols) {
    int nb = cols / 32;
    const Q4Block *row = mat + (size_t)row_idx * nb;
    for (int b = 0; b < nb; b++) {
        float s = row[b].s;
        for (int k = 0; k < 16; k++) {
            uint8_t byte = row[b].q[k];
            out[b * 32 + k]      = (float)((int)(byte & 0x0F) - 8) * s;
            out[b * 32 + k + 16] = (float)((int)(byte >> 4) - 8) * s;
        }
    }
}

/* --- Fast BPE Merge Hash Table --- */
static void build_merge_ht(Model *m) {
    uint32_t sz = 1;
    while (sz < m->h.n_merges * 3) sz <<= 1;
    m->mht_mask = sz - 1;
    m->mht_keys = malloc(sz * sizeof(uint32_t));
    m->mht_rank = malloc(sz * sizeof(int32_t));
    for (uint32_t i = 0; i < sz; i++) m->mht_rank[i] = -1;
    for (uint32_t r = 0; r < m->h.n_merges; r++) {
        uint32_t key = ((uint32_t)m->merges[r].a << 16) | (uint32_t)m->merges[r].b;
        uint32_t slot = (key * 2654435761U) & m->mht_mask;
        while (m->mht_rank[slot] >= 0) slot = (slot + 1) & m->mht_mask;
        m->mht_keys[slot] = key;
        m->mht_rank[slot] = (int32_t)r;
    }
}

static inline int lookup_merge(const Model *m, uint16_t a, uint16_t b) {
    uint32_t key = ((uint32_t)a << 16) | (uint32_t)b;
    uint32_t slot = (key * 2654435761U) & m->mht_mask;
    while (m->mht_rank[slot] >= 0) {
        if (m->mht_keys[slot] == key) return m->mht_rank[slot];
        slot = (slot + 1) & m->mht_mask;
    }
    return -1;
}

static int encode_bpe_piece(const Model *m, const uint8_t *buf, int len, int *out, int max_out) {
    if (len <= 0 || max_out <= 0) return 0;
    int n = len < max_out ? len : max_out;
    for (int i = 0; i < n; i++) out[i] = (int)m->byte_to_tid[buf[i]];
    while (n >= 2) {
        int best_r = -1;
        uint16_t ba = 0, bb = 0, bm = 0;
        for (int i = 0; i < n - 1; i++) {
            int r = lookup_merge(m, (uint16_t)out[i], (uint16_t)out[i + 1]);
            if (r >= 0 && (best_r < 0 || r < best_r)) {
                best_r = r; ba = m->merges[r].a; bb = m->merges[r].b; bm = m->merges[r].m;
            }
        }
        if (best_r < 0) break;
        int w = 0;
        for (int i = 0; i < n; ) {
            if (i + 1 < n && out[i] == ba && out[i + 1] == bb) { out[w++] = bm; i += 2; }
            else { out[w++] = out[i++]; }
        }
        n = w;
    }
    return n;
}

static inline int is_ascii_letter(uint8_t c) { return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z'); }
static inline int is_ascii_digit(uint8_t c)  { return (c >= '0' && c <= '9'); }
static inline int is_ascii_space(uint8_t c)  { return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\v' || c == '\f'; }

/* Exact SmolLM2 Pre-Tokenizer: Digits(individual_digits=true) -> GPT-2 ByteLevel regex */
static int encode_bpe(const Model *m, const char *text, int *out, int max_out) {
    const uint8_t *s = (const uint8_t *)text;
    int total = (int)strlen(text);
    int out_n = 0, pos = 0;
    while (pos < total && out_n < max_out) {
        if (is_ascii_digit(s[pos])) {
            out_n += encode_bpe_piece(m, s + pos, 1, out + out_n, max_out - out_n);
            pos++;
            continue;
        }
        int seg_end = pos;
        while (seg_end < total && !is_ascii_digit(s[seg_end])) seg_end++;
        int p = pos;
        while (p < seg_end && out_n < max_out) {
            int start = p, rem = seg_end - p;
            // 1. GPT-2 contractions: 's|'t|'re|'ve|'m|'ll|'d
            if (s[p] == '\'' && rem >= 2) {
                uint8_t c1 = s[p + 1];
                if (c1 == 's' || c1 == 't' || c1 == 'm' || c1 == 'd') { p += 2; goto emit; }
                if (rem >= 3) {
                    uint8_t c2 = s[p + 2];
                    if ((c1 == 'r' && c2 == 'e') || (c1 == 'v' && c2 == 'e') || (c1 == 'l' && c2 == 'l')) {
                        p += 3; goto emit;
                    }
                }
            }
            // 2. Optional single space + 1+ letters
            if (is_ascii_letter(s[p]) || (s[p] == ' ' && rem >= 2 && is_ascii_letter(s[p + 1]))) {
                if (s[p] == ' ') p++;
                while (p < seg_end && is_ascii_letter(s[p])) p++;
                goto emit;
            }
            // 3. Optional single space + 1+ non-space, non-letter, non-digit
            if ((!is_ascii_space(s[p]) && !is_ascii_letter(s[p])) ||
                (s[p] == ' ' && rem >= 2 && !is_ascii_space(s[p + 1]) && !is_ascii_letter(s[p + 1]))) {
                if (s[p] == ' ') p++;
                while (p < seg_end && !is_ascii_space(s[p]) && !is_ascii_letter(s[p])) p++;
                goto emit;
            }
            // 4. Whitespace: \s+(?!\S) | \s+
            while (p < seg_end && is_ascii_space(s[p])) p++;
            if (p < seg_end && p - start > 1) p--; // leave last whitespace char for next piece
emit:
            out_n += encode_bpe_piece(m, s + start, p - start, out + out_n, max_out - out_n);
        }
        pos = seg_end;
    }
    return out_n;
}

static int load_model(const char *path, Model *m) {
    memset(m, 0, sizeof(*m));
    int fd = open(path, O_RDONLY);
    if (fd < 0) { perror("open model"); return -1; }
    struct stat st; fstat(fd, &st);
    m->mmap_size = (size_t)st.st_size;
    m->mmap_base = mmap(NULL, m->mmap_size, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (m->mmap_base == MAP_FAILED) { perror("mmap"); return -1; }

    const uint8_t *p = (const uint8_t *)m->mmap_base;
    memcpy(&m->h, p, sizeof(CPO3Header)); p += sizeof(CPO3Header);
    if (memcmp(m->h.magic, "CPO3", 4) != 0 || m->h.version != 3) {
        fprintf(stderr, "Invalid CPO3 header\n"); return -1;
    }
    uint32_t V = m->h.vocab_size, D = m->h.dim, H = m->h.hidden_dim, ED = m->h.engram_dim;
    uint32_t KVD = (D / m->h.n_heads) * m->h.n_kv_heads;

    m->byte_to_tid = (const uint16_t *)p; p += 256 * sizeof(uint16_t);
    m->vocab = calloc(V, sizeof(uint8_t *));
    m->vocab_len = calloc(V, sizeof(uint16_t));
    for (uint32_t i = 0; i < V; i++) {
        uint16_t len; memcpy(&len, p, 2); p += 2;
        m->vocab_len[i] = len;
        m->vocab[i] = malloc(len + 1);
        memcpy(m->vocab[i], p, len); m->vocab[i][len] = 0;
        p += len;
    }
    m->merges = (const MergeRule *)p; p += m->h.n_merges * sizeof(MergeRule);
    m->canon_lut = (const uint16_t *)p; p += V * sizeof(uint16_t);
    build_merge_ht(m);

    m->tok_emb = (const Q4Block *)p; p += (size_t)V * (D / 32) * sizeof(Q4Block);
    for (int s = 0; s < 2; s++) {
        m->sites[s].wv = (const float *)p; p += (size_t)D * ED * 4;
        m->sites[s].wq = (const float *)p; p += (size_t)ED * D * 4;
        m->sites[s].wk = (const float *)p; p += (size_t)ED * ED * 4;
        m->sites[s].q_norm = (const float *)p; p += (size_t)ED * 4;
        m->sites[s].k_norm = (const float *)p; p += (size_t)ED * 4;
        memcpy(&m->sites[s].gate_bias, p, 4); p += 4;
    }
    m->layers = calloc(m->h.n_layers, sizeof(LayerW));
    size_t q4_dd = (size_t)D * (D / 32) * sizeof(Q4Block);
    size_t q4_kd = (size_t)KVD * (D / 32) * sizeof(Q4Block);
    size_t q4_hd = (size_t)H * (D / 32) * sizeof(Q4Block);
    size_t q4_dh = (size_t)D * (H / 32) * sizeof(Q4Block);
    for (uint32_t l = 0; l < m->h.n_layers; l++) {
        m->layers[l].rms_att = (const float *)p; p += D * 4;
        m->layers[l].wq = (const Q4Block *)p; p += q4_dd;
        m->layers[l].wk = (const Q4Block *)p; p += q4_kd;
        m->layers[l].wv = (const Q4Block *)p; p += q4_kd;
        m->layers[l].wo = (const Q4Block *)p; p += q4_dd;
        m->layers[l].rms_ffn = (const float *)p; p += D * 4;
        m->layers[l].w_gate = (const Q4Block *)p; p += q4_hd;
        m->layers[l].w_up   = (const Q4Block *)p; p += q4_hd;
        m->layers[l].w_down = (const Q4Block *)p; p += q4_dh;
    }
    m->rms_final = (const float *)p; p += D * 4;
    m->latent_wa = (const float *)p; p += (size_t)D * D * 4;
    return 0;
}

static int load_engram(const char *path, int sign, EngramMap *em) {
    memset(em, 0, sizeof(*em));
    int fd = open(path, O_RDONLY);
    if (fd < 0) { perror("open engram"); return -1; }
    struct stat st; fstat(fd, &st);
    em->mmap_size = (size_t)st.st_size;
    em->mmap_base = mmap(NULL, em->mmap_size, PROT_READ, MAP_SHARED, fd, 0);
    close(fd);
    if (em->mmap_base == MAP_FAILED) { perror("mmap engram"); return -1; }
    memcpy(&em->h, em->mmap_base, sizeof(ENG2Header));
    if (memcmp(em->h.magic, "ENG2", 4) != 0) { fprintf(stderr, "Bad ENG2: %s\n", path); return -1; }
    em->table = (const int8_t *)em->mmap_base + sizeof(ENG2Header);
    em->sign = sign;
    return 0;
}

static int load_lora(const char *path, const Model *m, float scale_mult, LoraMap *lm) {
    memset(lm, 0, sizeof(*lm));
    int fd = open(path, O_RDONLY);
    if (fd < 0) { perror("open lora"); return -1; }
    struct stat st; fstat(fd, &st);
    lm->mmap_size = (size_t)st.st_size;
    lm->mmap_base = mmap(NULL, lm->mmap_size, PROT_READ, MAP_SHARED, fd, 0);
    close(fd);
    if (lm->mmap_base == MAP_FAILED) { perror("mmap lora"); return -1; }
    const uint8_t *p = (const uint8_t *)lm->mmap_base;
    memcpy(&lm->h, p, sizeof(LOR1Header)); p += sizeof(LOR1Header);
    if (memcmp(lm->h.magic, "LOR1", 4) != 0 || lm->h.version != 1) {
        fprintf(stderr, "Bad LOR1 header: %s\n", path); return -1;
    }
    lm->scale_mult = scale_mult;
    lm->layers = calloc(m->h.n_layers, sizeof(LoraLayer));
    size_t R = lm->h.rank, D = m->h.dim, H = m->h.hidden_dim;
    size_t KVD = (D / m->h.n_heads) * m->h.n_kv_heads;
    for (uint32_t l = lm->h.start_layer; l < lm->h.end_layer && l < m->h.n_layers; l++) {
        LoraLayer *ll = &lm->layers[l];
        ll->q.a = (const float *)p;    p += R * D * 4;   ll->q.bt = (const float *)p;    p += R * D * 4;
        ll->k.a = (const float *)p;    p += R * D * 4;   ll->k.bt = (const float *)p;    p += R * KVD * 4;
        ll->v.a = (const float *)p;    p += R * D * 4;   ll->v.bt = (const float *)p;    p += R * KVD * 4;
        ll->o.a = (const float *)p;    p += R * D * 4;   ll->o.bt = (const float *)p;    p += R * D * 4;
        ll->gate.a = (const float *)p; p += R * D * 4;   ll->gate.bt = (const float *)p; p += R * H * 4;
        ll->up.a = (const float *)p;   p += R * D * 4;   ll->up.bt = (const float *)p;   p += R * H * 4;
        ll->down.a = (const float *)p; p += R * H * 4;   ll->down.bt = (const float *)p; p += R * D * 4;
    }
    return 0;
}

typedef struct {
    float *x, *xb, *h_final, *q, *k, *v, *att_out, *hb, *hb2, *logits;
    float *e_raw, *ev, *eq, *ek, *eq_n, *ek_n;
    float *att_scores;
    float *k_cache, *v_cache; // PRE-RoPE K and V! [n_layers, max_seq, kv_dim]
    float *rope_cos, *rope_sin; // [max_seq, head_dim/2]
    int kv_dim, head_dim;
} RunState;

static void alloc_state(RunState *s, const Model *m) {
    int D = (int)m->h.dim, H = (int)m->h.hidden_dim, ED = (int)m->h.engram_dim;
    int MS = (int)m->h.max_seq_len, NH = (int)m->h.n_heads, NKV = (int)m->h.n_kv_heads;
    int HD = D / NH, KVD = HD * NKV, V = (int)m->h.vocab_size;
    s->kv_dim = KVD; s->head_dim = HD;
    s->x = calloc(D, 4); s->xb = calloc(D, 4); s->h_final = calloc(D, 4);
    s->q = calloc(D, 4); s->k = calloc(KVD, 4); s->v = calloc(KVD, 4); s->att_out = calloc(D, 4);
    s->hb = calloc(H, 4); s->hb2 = calloc(H, 4); s->logits = calloc(V, 4);
    s->e_raw = calloc(ED, 4); s->ev = calloc(D, 4);
    s->eq = calloc(ED, 4); s->ek = calloc(ED, 4); s->eq_n = calloc(ED, 4); s->ek_n = calloc(ED, 4);
    s->att_scores = calloc((size_t)NH * MS, 4);
    size_t kv_sz = (size_t)m->h.n_layers * MS * KVD;
    s->k_cache = calloc(kv_sz, 4);
    s->v_cache = calloc(kv_sz, 4);
    int half = HD / 2;
    s->rope_cos = malloc((size_t)MS * half * 4);
    s->rope_sin = malloc((size_t)MS * half * 4);
    for (int pos = 0; pos < MS; pos++) {
        for (int i = 0; i < half; i++) {
            float freq = 1.0f / powf(m->h.rope_theta, (float)(2 * i) / (float)HD);
            float ang = (float)pos * freq;
            s->rope_cos[pos * half + i] = cosf(ang);
            s->rope_sin[pos * half + i] = sinf(ang);
        }
    }
}

static void apply_engram_site(float *x, const float *e_raw, const EngramSite *site, RunState *s, int D, int ED, float eps) {
    matvec_f32(s->ev, e_raw, site->wv, D, ED);
    matvec_f32(s->eq, x, site->wq, ED, D);
    matvec_f32(s->ek, e_raw, site->wk, ED, ED);
    rmsnorm(s->eq_n, s->eq, site->q_norm, ED, eps);
    rmsnorm(s->ek_n, s->ek, site->k_norm, ED, eps);
    float dot = 0.0f;
    for (int i = 0; i < ED; i++) dot += s->eq_n[i] * s->ek_n[i];
    float gate = 1.0f / (1.0f + expf(-(dot / sqrtf((float)ED) + site->gate_bias)));
    for (int i = 0; i < D; i++) x[i] += gate * s->ev[i];
}

static inline void neox_rope_vec(float *dst, const float *src, const float *c, const float *sn, int half) {
    for (int i = 0; i < half; i++) {
        float x0 = src[i], x1 = src[i + half];
        dst[i]        = x0 * c[i] - x1 * sn[i];
        dst[i + half] = x1 * c[i] + x0 * sn[i];
    }
}

static void forward_one(
    const Model *m, RunState *s,
    const int *toks, int tok_pos, int kv_pos,
    const float *custom_embed, // non-NULL during LatentMAS silent thoughts!
    const EngramMap *emaps, int n_emaps,
    const LoraMap *lora,
    int n_threads, int compute_logits,
    int dump_layer, FILE *dump_fp
) {
    int D = (int)m->h.dim, H = (int)m->h.hidden_dim, ED = (int)m->h.engram_dim;
    int NH = (int)m->h.n_heads, NKV = (int)m->h.n_kv_heads, G = NH / NKV;
    int HD = s->head_dim, half = HD / 2, KVD = s->kv_dim, MS = (int)m->h.max_seq_len;
    float eps = m->h.rms_eps;

    if (custom_embed) memcpy(s->x, custom_embed, (size_t)D * 4);
    else dequant_row_q4(s->x, m->tok_emb, toks[tok_pos], D);

    int use_eng = (!custom_embed && n_emaps > 0);
    if (use_eng) {
        uint32_t slots[ENGRAM_HEADS];
        compute_slots_at(toks, m->canon_lut, tok_pos, m->h.engram_slots - 1, slots);
        float scale = emaps[0].h.scale / (float)ENGRAM_HEADS;
        memset(s->e_raw, 0, (size_t)ED * 4);
        for (int h = 0; h < ENGRAM_HEADS; h++) {
            size_t off = (size_t)slots[h] * ED;
            for (int d = 0; d < ED; d++) {
                int32_t val = 0;
                for (int e = 0; e < n_emaps; e++) val += emaps[e].sign * (int32_t)emaps[e].table[off + d];
                if (val > 127) val = 127;
                if (val < -127) val = -127;
                s->e_raw[d] += (float)val * scale;
            }
        }
    }

    float inv_sqrt_hd = 1.0f / sqrtf((float)HD);
    const float *qc = s->rope_cos + (size_t)kv_pos * half;
    const float *qs = s->rope_sin + (size_t)kv_pos * half;
    float k_rot[64];

    for (uint32_t l = 0; l < m->h.n_layers; l++) {
        const LayerW *lw = &m->layers[l];
        const LoraLayer *ll = (lora && lora->layers && l >= lora->h.start_layer && l < lora->h.end_layer) ? &lora->layers[l] : NULL;
        int lr = ll ? (int)lora->h.rank : 0;
        float ls = ll ? (lora->h.scale * lora->scale_mult) : 0.0f;

        rmsnorm(s->xb, s->x, lw->rms_att, D, eps);
        matvec_q4(s->q, s->xb, lw->wq, D, D, n_threads);
        matvec_q4(s->k, s->xb, lw->wk, KVD, D, n_threads);
        matvec_q4(s->v, s->xb, lw->wv, KVD, D, n_threads);
        if (ll) {
            add_lora(s->q, s->xb, &ll->q, D, D, lr, ls);
            add_lora(s->k, s->xb, &ll->k, KVD, D, lr, ls);
            add_lora(s->v, s->xb, &ll->v, KVD, D, lr, ls);
        }

        // Store PRE-RoPE K and V cleanly so --save-kv / --load-kv re-RoPEs losslessly at any offset!
        size_t loff = (size_t)l * MS * KVD;
        memcpy(s->k_cache + loff + (size_t)kv_pos * KVD, s->k, (size_t)KVD * 4);
        memcpy(s->v_cache + loff + (size_t)kv_pos * KVD, s->v, (size_t)KVD * 4);

        // Apply NeoX RoPE to Q at kv_pos
        for (int h = 0; h < NH; h++) {
            float q_tmp[64];
            neox_rope_vec(q_tmp, s->q + h * HD, qc, qs, half);
            memcpy(s->q + h * HD, q_tmp, (size_t)HD * 4);
        }

        // GQA attention: rotate cached K_t on the fly at position t (exact & tiny!)
        for (int h = 0; h < NH; h++) {
            int kvh = h / G;
            const float *qh = s->q + h * HD;
            float *sc = s->att_scores + (size_t)h * MS;
            float max_s = -1e30f;
            for (int t = 0; t <= kv_pos; t++) {
                const float *kt_raw = s->k_cache + loff + (size_t)t * KVD + kvh * HD;
                neox_rope_vec(k_rot, kt_raw, s->rope_cos + (size_t)t * half, s->rope_sin + (size_t)t * half, half);
                float dot = 0.0f;
                for (int i = 0; i < HD; i++) dot += qh[i] * k_rot[i];
                float val = dot * inv_sqrt_hd;
                sc[t] = val;
                if (val > max_s) max_s = val;
            }
            float sum_e = 0.0f;
            for (int t = 0; t <= kv_pos; t++) { sc[t] = expf(sc[t] - max_s); sum_e += sc[t]; }
            float inv_sum = 1.0f / sum_e;
            float *oh = s->att_out + h * HD;
            memset(oh, 0, (size_t)HD * 4);
            for (int t = 0; t <= kv_pos; t++) {
                float w = sc[t] * inv_sum;
                const float *vt = s->v_cache + loff + (size_t)t * KVD + kvh * HD;
                for (int i = 0; i < HD; i++) oh[i] += w * vt[i];
            }
        }

        matvec_q4(s->xb, s->att_out, lw->wo, D, D, n_threads);
        if (ll) add_lora(s->xb, s->att_out, &ll->o, D, D, lr, ls);
        for (int i = 0; i < D; i++) s->x[i] += s->xb[i];

        rmsnorm(s->xb, s->x, lw->rms_ffn, D, eps);
        matvec_q4(s->hb,  s->xb, lw->w_gate, H, D, n_threads);
        matvec_q4(s->hb2, s->xb, lw->w_up,   H, D, n_threads);
        if (ll) {
            add_lora(s->hb,  s->xb, &ll->gate, H, D, lr, ls);
            add_lora(s->hb2, s->xb, &ll->up,   H, D, lr, ls);
        }
        for (int i = 0; i < H; i++) {
            float v1 = s->hb[i];
            s->hb[i] = (v1 / (1.0f + expf(-v1))) * s->hb2[i];
        }
        matvec_q4(s->xb, s->hb, lw->w_down, D, H, n_threads);
        if (ll) add_lora(s->xb, s->hb, &ll->down, D, H, lr, ls);
        for (int i = 0; i < D; i++) s->x[i] += s->xb[i];

        if (use_eng && l == m->h.engram_l0) apply_engram_site(s->x, s->e_raw, &m->sites[0], s, D, ED, eps);
        if (use_eng && l == m->h.engram_l1) apply_engram_site(s->x, s->e_raw, &m->sites[1], s, D, ED, eps);
        if (dump_fp && (int)l == dump_layer) fwrite(s->x, 4, (size_t)D, dump_fp);
    }

    rmsnorm(s->h_final, s->x, m->rms_final, D, eps);
    if (compute_logits) {
        matvec_q4(s->logits, s->h_final, m->tok_emb, (int)m->h.vocab_size, D, n_threads);
    }
}

/* --- LatentMAS KV packet Save / Load (preserves pos-0 attention sink when start_pos > 0!) --- */
static int save_kv_packet(const char *path, const Model *m, const RunState *s, int start_pos, int end_pos) {
    FILE *f = fopen(path, "wb");
    if (!f) { perror("save_kv"); return -1; }
    int keep_sink = (start_pos > 0 && end_pos > start_pos) ? 1 : 0;
    uint32_t total_toks = (uint32_t)(keep_sink + (end_pos - start_pos));
    LKVHeader hdr = {{'L','K','V','3'}, m->h.n_layers, (uint32_t)s->kv_dim, total_toks};
    fwrite(&hdr, sizeof(hdr), 1, f);
    int MS = (int)m->h.max_seq_len, KVD = s->kv_dim;
    size_t tail_n = (size_t)(end_pos - start_pos);
    for (uint32_t l = 0; l < m->h.n_layers; l++) {
        size_t loff = (size_t)l * MS * KVD;
        if (keep_sink) fwrite(s->k_cache + loff, 4, (size_t)KVD, f);
        fwrite(s->k_cache + loff + (size_t)start_pos * KVD, 4, tail_n * KVD, f);
        if (keep_sink) fwrite(s->v_cache + loff, 4, (size_t)KVD, f);
        fwrite(s->v_cache + loff + (size_t)start_pos * KVD, 4, tail_n * KVD, f);
    }
    fclose(f);
    return 0;
}

static int load_kv_packet(const char *path, const Model *m, RunState *s) {
    FILE *f = fopen(path, "rb");
    if (!f) { perror("load_kv"); return -1; }
    LKVHeader hdr;
    if (fread(&hdr, sizeof(hdr), 1, f) != 1 || memcmp(hdr.magic, "LKV3", 4) != 0) {
        fprintf(stderr, "Invalid LKV3 packet\n"); fclose(f); return -1;
    }
    int MS = (int)m->h.max_seq_len, KVD = s->kv_dim;
    int nt = (int)hdr.n_tokens;
    if (nt > MS - 64) nt = MS - 64;
    for (uint32_t l = 0; l < m->h.n_layers; l++) {
        size_t loff = (size_t)l * MS * KVD;
        if (fread(s->k_cache + loff, 4, (size_t)nt * KVD, f) != (size_t)nt * KVD) break;
        if (hdr.n_tokens > (uint32_t)nt) fseek(f, (long)(hdr.n_tokens - (uint32_t)nt) * KVD * 4, SEEK_CUR);
        if (fread(s->v_cache + loff, 4, (size_t)nt * KVD, f) != (size_t)nt * KVD) break;
        if (hdr.n_tokens > (uint32_t)nt) fseek(f, (long)(hdr.n_tokens - (uint32_t)nt) * KVD * 4, SEEK_CUR);
    }
    fclose(f);
    return nt;
}

/* --- Sampling --- */
static uint64_t rng_state = 88172645463325252ULL;
static float randf(void) {
    uint64_t x = rng_state;
    x ^= x >> 12; x ^= x << 25; x ^= x >> 27;
    rng_state = x;
    return (float)((x * 2685821657736338717ULL) >> 40) / 16777216.0f;
}
typedef struct { float p; int id; } ProbIdx;
static int cmp_prob(const void *a, const void *b) {
    float pa = ((const ProbIdx *)a)->p, pb = ((const ProbIdx *)b)->p;
    return (pb > pa) - (pb < pa);
}

static int sample_token(float *logits, int V, float temp, float top_p, float rep_pen, const int *hist, int n_hist) {
    if (rep_pen > 1.0f && n_hist > 0) {
        int start = n_hist > 96 ? n_hist - 96 : 0;
        for (int i = start; i < n_hist; i++) {
            int t = hist[i];
            if (t >= 0 && t < V) logits[t] = (logits[t] > 0.0f) ? (logits[t] / rep_pen) : (logits[t] * rep_pen);
        }
    }
    if (temp <= 0.0f) {
        int best = 0;
        for (int i = 1; i < V; i++) if (logits[i] > logits[best]) best = i;
        return best;
    }
    float max_l = logits[0];
    for (int i = 1; i < V; i++) if (logits[i] > max_l) max_l = logits[i];
    ProbIdx *pi = malloc((size_t)V * sizeof(ProbIdx));
    float sum = 0.0f;
    for (int i = 0; i < V; i++) {
        float e = expf((logits[i] - max_l) / temp);
        pi[i] = (ProbIdx){e, i}; sum += e;
    }
    for (int i = 0; i < V; i++) pi[i].p /= sum;
    qsort(pi, (size_t)V, sizeof(ProbIdx), cmp_prob);
    float cum = 0.0f; int cut = V;
    for (int i = 0; i < V; i++) { cum += pi[i].p; if (cum >= top_p) { cut = i + 1; break; } }
    float r = randf() * cum, acc = 0.0f; int chosen = pi[0].id;
    for (int i = 0; i < cut; i++) { acc += pi[i].p; if (acc >= r) { chosen = pi[i].id; break; } }
    free(pi);
    return chosen;
}

int main(int argc, char **argv) {
    const char *model_path = NULL, *seed_str = "", *save_kv_path = NULL, *load_kv_path = NULL, *dump_layer_path = NULL, *lora_path = NULL;
    const char *epaths[MAX_DELTAS + 1]; int esigns[MAX_DELTAS + 1]; int n_engrams = 0;
    int engram_off = 0, n_threads = 2, max_tokens = 96, max_lines = 0, continuation = 0, dump_logits = 0, dump_tokens = 0;
    int think_steps = 0, save_latent_only = 0, dump_layer = -1;
    float temp = 0.75f, top_p = 0.90f, rep_pen = 1.12f, lora_scale = 1.0f;
    rng_state = (uint64_t)time(NULL) ^ ((uint64_t)getpid() << 16) ^ 0x9E3779B97F4A7C15ULL;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--model") && i + 1 < argc) model_path = argv[++i];
        else if ((!strcmp(argv[i], "--engram") || !strcmp(argv[i], "--delta")) && i + 1 < argc) {
            if (n_engrams < MAX_DELTAS + 1) { epaths[n_engrams] = argv[++i]; esigns[n_engrams++] = +1; }
        }
        else if (!strcmp(argv[i], "--sub-delta") && i + 1 < argc) {
            if (n_engrams < MAX_DELTAS + 1) { epaths[n_engrams] = argv[++i]; esigns[n_engrams++] = -1; }
        }
        else if (!strcmp(argv[i], "--engram-off")) engram_off = 1;
        else if (!strcmp(argv[i], "--threads") && i + 1 < argc) n_threads = atoi(argv[++i]);
        else if ((!strcmp(argv[i], "--tokens") || !strcmp(argv[i], "--max-tokens")) && i + 1 < argc) max_tokens = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--max-lines") && i + 1 < argc) max_lines = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--temp") && i + 1 < argc) temp = (float)atof(argv[++i]);
        else if (!strcmp(argv[i], "--top-p") && i + 1 < argc) top_p = (float)atof(argv[++i]);
        else if ((!strcmp(argv[i], "--rep-pen") || !strcmp(argv[i], "--rep-penalty")) && i + 1 < argc) rep_pen = (float)atof(argv[++i]);
        else if (!strcmp(argv[i], "--seed") && i + 1 < argc) seed_str = argv[++i];
        else if (!strcmp(argv[i], "--rng") && i + 1 < argc) rng_state = strtoull(argv[++i], NULL, 10);
        else if (!strcmp(argv[i], "--continuation")) continuation = 1;
        else if (!strcmp(argv[i], "--dump-logits")) dump_logits = 1;
        else if (!strcmp(argv[i], "--dump-tokens")) dump_tokens = 1;
        else if (!strcmp(argv[i], "--think-steps") && i + 1 < argc) think_steps = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--save-kv") && i + 1 < argc) save_kv_path = argv[++i];
        else if (!strcmp(argv[i], "--save-latent-only")) save_latent_only = 1;
        else if (!strcmp(argv[i], "--load-kv") && i + 1 < argc) load_kv_path = argv[++i];
        else if (!strcmp(argv[i], "--lora") && i + 1 < argc) lora_path = argv[++i];
        else if (!strcmp(argv[i], "--lora-scale") && i + 1 < argc) lora_scale = (float)atof(argv[++i]);
        else if (!strcmp(argv[i], "--dump-layer") && i + 2 < argc) { dump_layer = atoi(argv[++i]); dump_layer_path = argv[++i]; }
    }
    if (!model_path) {
        fprintf(stderr, "Usage: %s --model gen4_smol360_q4.bin [--engram base.bin] [--delta d.bin] [--think-steps 4 --save-kv f.kv] [--load-kv f.kv]\n", argv[0]);
        return 1;
    }

    Model m;
    if (load_model(model_path, &m) != 0) return 1;
    EngramMap emaps[MAX_DELTAS + 1];
    int active_em = 0;
    if (!engram_off) {
        for (int i = 0; i < n_engrams; i++) {
            if (load_engram(epaths[i], esigns[i], &emaps[active_em]) != 0) return 1;
            active_em++;
        }
    }
    LoraMap lmap;
    const LoraMap *active_lora = NULL;
    if (lora_path) {
        if (load_lora(lora_path, &m, lora_scale, &lmap) != 0) return 1;
        active_lora = &lmap;
    }

    RunState s;
    alloc_state(&s, &m);
    int MS = (int)m.h.max_seq_len, D = (int)m.h.dim;
    int kv_pos = 0;
    if (load_kv_path) {
        kv_pos = load_kv_packet(load_kv_path, &m, &s);
        if (kv_pos < 0) return 1;
    }

    int *toks = calloc((size_t)MS, sizeof(int));
    int n_toks = 0;
    if (seed_str[0]) {
        int max_keep = MS - kv_pos - 64;
        if (max_keep < 16) max_keep = 16;
        int raw_cap = (int)strlen(seed_str) + 16;
        int *tmp_toks = malloc((size_t)raw_cap * sizeof(int));
        int full_n = encode_bpe(&m, seed_str, tmp_toks, raw_cap);
        if (full_n > max_keep) {
            // Keep the TAIL of long pages (Opus Round 83 rule: always continue from the real end!)
            memcpy(toks, tmp_toks + (full_n - max_keep), (size_t)max_keep * sizeof(int));
            n_toks = max_keep;
        } else {
            memcpy(toks, tmp_toks, (size_t)full_n * sizeof(int));
            n_toks = full_n;
        }
        free(tmp_toks);
    }
    if (n_toks == 0 && kv_pos == 0) toks[n_toks++] = 0;
    if (dump_tokens) {
        for (int i = 0; i < n_toks; i++) printf("%d%s", toks[i], (i + 1 < n_toks) ? "," : "\n");
        return 0;
    }

    FILE *dump_fp = (dump_layer >= 0 && dump_layer_path) ? fopen(dump_layer_path, "wb") : NULL;
    for (int i = 0; i < n_toks; i++) {
        int is_last = (i == n_toks - 1 && think_steps == 0 && !save_kv_path);
        forward_one(&m, &s, toks, i, kv_pos, NULL, emaps, active_em, active_lora, n_threads, is_last, dump_layer, dump_fp);
        kv_pos++;
    }
    if (dump_fp) { fclose(dump_fp); return 0; }

    // LatentMAS silent thought rollout: h_final @ Wa rescaled to emb_rms!
    int pre_latent_pos = kv_pos;
    float *e_lat = calloc((size_t)D, 4);
    for (int t = 0; t < think_steps && kv_pos < MS - 4; t++) {
        // e_lat[j] = sum_i h_final[i] * Wa[i*D + j]
        memset(e_lat, 0, (size_t)D * 4);
        for (int i = 0; i < D; i++) {
            float hi = s.h_final[i];
            const float *wrow = m.latent_wa + (size_t)i * D;
            for (int j = 0; j < D; j++) e_lat[j] += hi * wrow[j];
        }
        float nrm = 0.0f;
        for (int j = 0; j < D; j++) nrm += e_lat[j] * e_lat[j];
        float sc = m.h.emb_rms / (sqrtf(nrm) + 1e-6f);
        for (int j = 0; j < D; j++) e_lat[j] *= sc;
        int is_last = (t == think_steps - 1 && !save_kv_path);
        forward_one(&m, &s, toks, 0, kv_pos, e_lat, emaps, active_em, active_lora, n_threads, is_last, -1, NULL);
        kv_pos++;
    }
    free(e_lat);

    if (save_kv_path) {
        int start = save_latent_only ? pre_latent_pos : 0;
        if (save_kv_packet(save_kv_path, &m, &s, start, kv_pos) != 0) return 1;
        return 0;
    }

    if (dump_logits) {
        ProbIdx *pi = malloc((size_t)m.h.vocab_size * sizeof(ProbIdx));
        for (uint32_t i = 0; i < m.h.vocab_size; i++) pi[i] = (ProbIdx){s.logits[i], (int)i};
        qsort(pi, m.h.vocab_size, sizeof(ProbIdx), cmp_prob);
        for (int i = 0; i < 5; i++) printf("TOP%d id=%d logit=%.4f\n", i, pi[i].id, pi[i].p);
        free(pi);
        return 0;
    }

    if (!continuation && seed_str[0]) fputs(seed_str, stdout);
    int gen = 0, nl = 0;
    while (gen < max_tokens && kv_pos < MS && n_toks < MS) {
        int nid = sample_token(s.logits, (int)m.h.vocab_size, temp, top_p, rep_pen, toks, n_toks);
        if (nid == 0) break;
        fwrite(m.vocab[nid], 1, m.vocab_len[nid], stdout);
        fflush(stdout);
        for (uint16_t k = 0; k < m.vocab_len[nid]; k++) if (m.vocab[nid][k] == '\n') nl++;
        toks[n_toks++] = nid;
        gen++;
        if (max_lines > 0 && nl >= max_lines) break;
        if (gen < max_tokens && kv_pos < MS) {
            forward_one(&m, &s, toks, n_toks - 1, kv_pos, NULL, emaps, active_em, active_lora, n_threads, 1, -1, NULL);
            kv_pos++;
        }
    }
    fputc('\n', stdout);
    return 0;
}
