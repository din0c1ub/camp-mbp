/*
 * chapel_poet_v2.c — Camp MBP Gen 3 (CPOE v2) Pure-C Inference Engine
 * Supports:
 *   - Q8_0 Block-32 Looped Transformer Core (Prelude -> Loop x R -> Coda)
 *   - Optional mmap-ed 64 MiB O(1) INT8 DeepSeek-style Engram (ENG2)
 *   - Live Cartridge Algebra: multiple --delta (+Δ) and --sub-delta (-Δ) overlays!
 *   - Toggleable --loops 2 (normal) / --loops 3 (Summit Lookout Fort) & --engram-off
 *   - Multi-threaded Q8_0 matvec via pthreads (--threads 1..4)
 *   - Zero external dependencies beyond libc, libm, libpthread.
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

#define BOS_ID 256
#define EOS_ID 257
#define ENGRAM_HEADS 11
#define MAX_DELTAS 8
#define MAX_LOOPS 5
#define PAD_SENTINEL 0xFFFFFFFFULL

typedef struct __attribute__((packed)) {
    float s;
    int8_t q[32];
} Q8Block;

typedef struct __attribute__((packed)) {
    char magic[4];
    uint32_t version;
    uint32_t vocab_size;
    uint32_t dim;
    uint32_t hidden_dim;
    uint32_t n_blocks;
    uint32_t n_pre;
    uint32_t n_loop;
    uint32_t n_coda;
    uint32_t n_heads;
    uint32_t max_seq_len;
    uint32_t engram_dim;
    uint32_t engram_slots;
    uint32_t n_merges;
    float rope_theta;
    float loop_betas[4];
} CPO2Header;

typedef struct __attribute__((packed)) {
    char magic[4];
    uint32_t version;
    uint32_t n_slots;
    uint32_t engram_dim;
    uint32_t n_heads;
    float scale;
    uint8_t pad[40];
} ENG2Header;

typedef struct {
    uint16_t a, b, m;
} MergeRule;

typedef struct {
    const float *wv;        // [dim, edim]
    const float *wq;        // [edim, dim]
    const float *wk;        // [edim, edim]
    const float *q_norm;    // [edim]
    const float *k_norm;    // [edim]
    float gate_bias;
} EngramSiteWeights;

typedef struct {
    const float *rms_att;
    const Q8Block *wq;
    const Q8Block *wk;
    const Q8Block *wv;
    const Q8Block *wo;
    const float *rms_ffn;
    const Q8Block *w1;
    const Q8Block *w2;
    const Q8Block *w3;
} BlockWeights;

typedef struct {
    void *mmap_base;
    size_t mmap_size;
    CPO2Header h;
    uint8_t **vocab;
    uint16_t *vocab_len;
    MergeRule *merges;
    const uint16_t *canon_lut;
    const Q8Block *tok_emb;
    EngramSiteWeights sites[2];
    BlockWeights *blocks;
    const float *rms_final;
} Model;

typedef struct {
    void *mmap_base;
    size_t mmap_size;
    ENG2Header h;
    const int8_t *table;
    int sign; // +1 for base or add-delta, -1 for sub-delta
} EngramMap;

/* --- Deterministic SplitMix64 11-head Engram Hashing (bit-identical to engram_hash.py) --- */
static inline uint64_t mix64(uint64_t x) {
    x ^= x >> 30;
    x *= 0xBF58476D1CE4E5B9ULL;
    x ^= x >> 27;
    x *= 0x94D049BB133111EBULL;
    x ^= x >> 31;
    return x;
}

static inline uint32_t hash_head(uint32_t head_id, uint64_t a, uint64_t b, uint64_t d, uint64_t e, uint32_t mask) {
    uint64_t h = 0x9E3779B97F4A7C15ULL * (uint64_t)(head_id + 1);
    h = mix64(h ^ a);
    h = mix64(h ^ b);
    h = mix64(h ^ d);
    h = mix64(h ^ e);
    return (uint32_t)(h & (uint64_t)mask);
}

static void compute_slots_at(const int *toks, const uint16_t *canon_lut, int pos, uint32_t mask, uint32_t out[ENGRAM_HEADS]) {
    uint64_t r0 = (uint64_t)toks[pos];
    uint64_t r1 = (pos >= 1) ? (uint64_t)toks[pos - 1] : PAD_SENTINEL;
    uint64_t c[9];
    for (int k = 0; k < 9; k++) {
        c[k] = (pos >= k) ? (uint64_t)canon_lut[toks[pos - k]] : PAD_SENTINEL;
    }
    out[0]  = hash_head(0,  r1,   r0,   0,    0,    mask);
    out[1]  = hash_head(1,  c[1], c[0], 0,    0,    mask);
    out[2]  = hash_head(2,  c[2], c[1], c[0], 0,    mask);
    out[3]  = hash_head(3,  c[3], c[2], c[1], c[0], mask);
    out[4]  = hash_head(4,  c[2], c[0], 0,    0,    mask);
    out[5]  = hash_head(5,  c[3], c[0], 0,    0,    mask);
    out[6]  = hash_head(6,  c[4], c[0], 0,    0,    mask);
    out[7]  = hash_head(7,  c[5], c[0], 0,    0,    mask);
    out[8]  = hash_head(8,  c[6], c[0], 0,    0,    mask);
    out[9]  = hash_head(9,  c[7], c[0], 0,    0,    mask);
    out[10] = hash_head(10, c[8], c[4], c[0], 0,    mask);
}

/* --- Multi-threaded Q8_0 matvec --- */
typedef struct {
    float *out;
    const float *x;
    const Q8Block *w;
    int rows;
    int cols;
    int r0, r1;
} MatvecJob;

static void matvec_q8_slice(float *out, const float *x, const Q8Block *w, int cols, int r0, int r1) {
    int nb = cols / 32;
    for (int r = r0; r < r1; r++) {
        const Q8Block *row = w + (size_t)r * nb;
        float sum = 0.0f;
        for (int b = 0; b < nb; b++) {
            const int8_t *q = row[b].q;
            const float *xb = x + b * 32;
            float acc = 0.0f;
            for (int k = 0; k < 32; k++) {
                acc += (float)q[k] * xb[k];
            }
            sum += row[b].s * acc;
        }
        out[r] = sum;
    }
}

static void *matvec_worker(void *arg) {
    MatvecJob *j = (MatvecJob *)arg;
    matvec_q8_slice(j->out, j->x, j->w, j->cols, j->r0, j->r1);
    return NULL;
}

static void matvec_q8(float *out, const float *x, const Q8Block *w, int rows, int cols, int n_threads) {
    if (n_threads <= 1 || rows < 128) {
        matvec_q8_slice(out, x, w, cols, 0, rows);
        return;
    }
    if (n_threads > 8) n_threads = 8;
    pthread_t tids[8];
    MatvecJob jobs[8];
    int chunk = (rows + n_threads - 1) / n_threads;
    int launched = 0;
    for (int t = 1; t < n_threads; t++) {
        int r0 = t * chunk;
        int r1 = r0 + chunk;
        if (r0 >= rows) break;
        if (r1 > rows) r1 = rows;
        jobs[t] = (MatvecJob){out, x, w, rows, cols, r0, r1};
        pthread_create(&tids[t], NULL, matvec_worker, &jobs[t]);
        launched = t;
    }
    int r1_0 = chunk < rows ? chunk : rows;
    matvec_q8_slice(out, x, w, cols, 0, r1_0);
    for (int t = 1; t <= launched; t++) {
        pthread_join(tids[t], NULL);
    }
}

static void matvec_f32(float *out, const float *x, const float *w, int rows, int cols) {
    for (int r = 0; r < rows; r++) {
        const float *row = w + (size_t)r * cols;
        float sum = 0.0f;
        for (int c = 0; c < cols; c++) sum += row[c] * x[c];
        out[r] = sum;
    }
}

static void rmsnorm(float *out, const float *x, const float *w, int dim) {
    float ss = 0.0f;
    for (int i = 0; i < dim; i++) ss += x[i] * x[i];
    float inv = 1.0f / sqrtf(ss / (float)dim + 1e-5f);
    for (int i = 0; i < dim; i++) out[i] = x[i] * inv * w[i];
}

static void dequant_row_q8(float *out, const Q8Block *mat, int row_idx, int cols) {
    int nb = cols / 32;
    const Q8Block *row = mat + (size_t)row_idx * nb;
    for (int b = 0; b < nb; b++) {
        float s = row[b].s;
        for (int k = 0; k < 32; k++) out[b * 32 + k] = (float)row[b].q[k] * s;
    }
}

/* --- Loaders --- */
static int load_model(const char *path, Model *m) {
    memset(m, 0, sizeof(*m));
    int fd = open(path, O_RDONLY);
    if (fd < 0) { perror("open model"); return -1; }
    struct stat st;
    fstat(fd, &st);
    m->mmap_size = (size_t)st.st_size;
    m->mmap_base = mmap(NULL, m->mmap_size, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (m->mmap_base == MAP_FAILED) { perror("mmap model"); return -1; }

    const uint8_t *p = (const uint8_t *)m->mmap_base;
    memcpy(&m->h, p, sizeof(CPO2Header));
    p += sizeof(CPO2Header);
    if (memcmp(m->h.magic, "CPO2", 4) != 0 || m->h.version != 2) {
        fprintf(stderr, "Invalid CPO2 header\n");
        return -1;
    }
    uint32_t V = m->h.vocab_size, D = m->h.dim, H = m->h.hidden_dim, ED = m->h.engram_dim;
    m->vocab = calloc(V, sizeof(uint8_t *));
    m->vocab_len = calloc(V, sizeof(uint16_t));
    for (uint32_t i = 0; i < V; i++) {
        uint16_t len;
        memcpy(&len, p, 2); p += 2;
        m->vocab_len[i] = len;
        m->vocab[i] = malloc(len + 1);
        memcpy(m->vocab[i], p, len);
        m->vocab[i][len] = 0;
        p += len;
    }
    m->merges = malloc(m->h.n_merges * sizeof(MergeRule));
    memcpy(m->merges, p, m->h.n_merges * sizeof(MergeRule));
    p += m->h.n_merges * sizeof(MergeRule);
    m->canon_lut = (const uint16_t *)p;
    p += V * sizeof(uint16_t);

    size_t q8_emb = (size_t)V * (D / 32) * sizeof(Q8Block);
    m->tok_emb = (const Q8Block *)p; p += q8_emb;

    for (int s = 0; s < 2; s++) {
        m->sites[s].wv = (const float *)p; p += (size_t)D * ED * 4;
        m->sites[s].wq = (const float *)p; p += (size_t)ED * D * 4;
        m->sites[s].wk = (const float *)p; p += (size_t)ED * ED * 4;
        m->sites[s].q_norm = (const float *)p; p += (size_t)ED * 4;
        m->sites[s].k_norm = (const float *)p; p += (size_t)ED * 4;
        memcpy(&m->sites[s].gate_bias, p, 4); p += 4;
    }

    m->blocks = calloc(m->h.n_blocks, sizeof(BlockWeights));
    size_t q8_dd = (size_t)D * (D / 32) * sizeof(Q8Block);
    size_t q8_hd = (size_t)H * (D / 32) * sizeof(Q8Block);
    size_t q8_dh = (size_t)D * (H / 32) * sizeof(Q8Block);
    for (uint32_t b = 0; b < m->h.n_blocks; b++) {
        m->blocks[b].rms_att = (const float *)p; p += D * 4;
        m->blocks[b].wq = (const Q8Block *)p; p += q8_dd;
        m->blocks[b].wk = (const Q8Block *)p; p += q8_dd;
        m->blocks[b].wv = (const Q8Block *)p; p += q8_dd;
        m->blocks[b].wo = (const Q8Block *)p; p += q8_dd;
        m->blocks[b].rms_ffn = (const float *)p; p += D * 4;
        m->blocks[b].w1 = (const Q8Block *)p; p += q8_hd;
        m->blocks[b].w2 = (const Q8Block *)p; p += q8_dh;
        m->blocks[b].w3 = (const Q8Block *)p; p += q8_hd;
    }
    m->rms_final = (const float *)p; p += D * 4;
    return 0;
}

static int load_engram(const char *path, int sign, EngramMap *em) {
    memset(em, 0, sizeof(*em));
    int fd = open(path, O_RDONLY);
    if (fd < 0) { perror("open engram"); return -1; }
    struct stat st;
    fstat(fd, &st);
    em->mmap_size = (size_t)st.st_size;
    em->mmap_base = mmap(NULL, em->mmap_size, PROT_READ, MAP_SHARED, fd, 0);
    close(fd);
    if (em->mmap_base == MAP_FAILED) { perror("mmap engram"); return -1; }
    memcpy(&em->h, em->mmap_base, sizeof(ENG2Header));
    if (memcmp(em->h.magic, "ENG2", 4) != 0 || em->h.version != 2) {
        fprintf(stderr, "Invalid ENG2 file: %s\n", path);
        return -1;
    }
    em->table = (const int8_t *)em->mmap_base + sizeof(ENG2Header);
    em->sign = sign;
    return 0;
}

/* --- Tokenizer --- */
/* 2026-12-30 (Round 82 lab): a pair's merge rank from a small hash table instead of a scan of all the merges for every
   pair, so a whole page encodes quickly. Same rule as before: the lowest-ranked pair is merged first. */
static uint32_t *g_mkey = NULL;
static int *g_mrank = NULL;
static uint32_t g_mmask = 0;

static void build_merge_index(const Model *m) {
    uint32_t cap = 1;
    while (cap < 2u * m->h.n_merges + 2u) cap <<= 1;
    g_mkey = malloc(cap * sizeof(uint32_t));
    g_mrank = malloc(cap * sizeof(int));
    g_mmask = cap - 1;
    for (uint32_t i = 0; i < cap; i++) g_mrank[i] = -1;
    for (uint32_t r = 0; r < m->h.n_merges; r++) {
        uint32_t key = ((uint32_t)m->merges[r].a << 16) | m->merges[r].b, h = (key * 2654435761u) & g_mmask;
        while (g_mrank[h] >= 0 && g_mkey[h] != key) h = (h + 1) & g_mmask;
        if (g_mrank[h] < 0) { g_mkey[h] = key; g_mrank[h] = (int)r; }   /* the first (lowest) rank for a pair, as the scan found */
    }
}

static int merge_rank(uint16_t a, uint16_t b) {
    uint32_t key = ((uint32_t)a << 16) | b, h = (key * 2654435761u) & g_mmask;
    while (g_mrank[h] >= 0) {
        if (g_mkey[h] == key) return g_mrank[h];
        h = (h + 1) & g_mmask;
    }
    return -1;
}

static int encode_bpe(const Model *m, const char *text, int *out, int max_out) {
    int n = (int)strlen(text);
    if (n > max_out) n = max_out;
    for (int i = 0; i < n; i++) out[i] = (uint8_t)text[i];
    if (!g_mrank) build_merge_index(m);
    // Greedy lowest-rank merge loop matching ByteBPE4K.encode
    while (n >= 2) {
        int best_rank = -1;
        uint16_t best_a = 0, best_b = 0, best_m = 0;
        for (int i = 0; i < n - 1; i++) {
            uint16_t a = (uint16_t)out[i], b = (uint16_t)out[i + 1];
            int r = merge_rank(a, b);
            if (r >= 0 && (best_rank < 0 || r < best_rank)) {
                best_rank = r;
                best_a = a; best_b = b; best_m = m->merges[r].m;
            }
        }
        if (best_rank < 0) break;
        int w = 0;
        for (int i = 0; i < n; ) {
            if (i + 1 < n && out[i] == best_a && out[i + 1] == best_b) {
                out[w++] = best_m;
                i += 2;
            } else {
                out[w++] = out[i++];
            }
        }
        n = w;
    }
    return n;
}

/* --- Runtime State & Forward --- */
typedef struct {
    float *x, *xb, *h_pre, *q, *k, *v, *att_out, *hb, *hb2, *logits;
    float *e_raw, *ev, *eq, *ek, *eq_n, *ek_n;
    float *att_scores;
    float *k_cache, *v_cache; // [n_exec_layers, max_seq, dim]
    int n_exec_layers;
} RunState;

static void alloc_state(RunState *s, const Model *m, int loops) {
    int D = (int)m->h.dim, H = (int)m->h.hidden_dim, ED = (int)m->h.engram_dim;
    int MS = (int)m->h.max_seq_len, NH = (int)m->h.n_heads, V = (int)m->h.vocab_size;
    s->n_exec_layers = (int)(m->h.n_pre + (uint32_t)loops * m->h.n_loop + m->h.n_coda);
    s->x = calloc(D, 4); s->xb = calloc(D, 4); s->h_pre = calloc(D, 4);
    s->q = calloc(D, 4); s->k = calloc(D, 4); s->v = calloc(D, 4); s->att_out = calloc(D, 4);
    s->hb = calloc(H, 4); s->hb2 = calloc(H, 4); s->logits = calloc(V, 4);
    s->e_raw = calloc(ED, 4); s->ev = calloc(D, 4);
    s->eq = calloc(ED, 4); s->ek = calloc(ED, 4); s->eq_n = calloc(ED, 4); s->ek_n = calloc(ED, 4);
    s->att_scores = calloc((size_t)NH * MS, 4);
    size_t kv_sz = (size_t)s->n_exec_layers * MS * D;
    s->k_cache = calloc(kv_sz, 4);
    s->v_cache = calloc(kv_sz, 4);
}

static void apply_engram_site(float *x, const float *e_raw, const EngramSiteWeights *site, RunState *s, int D, int ED) {
    matvec_f32(s->ev, e_raw, site->wv, D, ED);
    matvec_f32(s->eq, x, site->wq, ED, D);
    matvec_f32(s->ek, e_raw, site->wk, ED, ED);
    rmsnorm(s->eq_n, s->eq, site->q_norm, ED);
    rmsnorm(s->ek_n, s->ek, site->k_norm, ED);
    float dot = 0.0f;
    for (int i = 0; i < ED; i++) dot += s->eq_n[i] * s->ek_n[i];
    float gate = 1.0f / (1.0f + expf(-(dot / sqrtf((float)ED) + site->gate_bias)));
    for (int i = 0; i < D; i++) x[i] += gate * s->ev[i];
}

static void run_block(const Model *m, const BlockWeights *bw, RunState *s, int exec_layer, int pos, int n_threads) {
    int D = (int)m->h.dim, H = (int)m->h.hidden_dim, NH = (int)m->h.n_heads, HD = D / NH, MS = (int)m->h.max_seq_len;
    rmsnorm(s->xb, s->x, bw->rms_att, D);
    matvec_q8(s->q, s->xb, bw->wq, D, D, n_threads);
    matvec_q8(s->k, s->xb, bw->wk, D, D, n_threads);
    matvec_q8(s->v, s->xb, bw->wv, D, D, n_threads);

    // Interleaved RoPE
    for (int h = 0; h < NH; h++) {
        float *qh = s->q + h * HD;
        float *kh = s->k + h * HD;
        for (int i = 0; i < HD; i += 2) {
            float freq = 1.0f / powf(m->h.rope_theta, (float)i / (float)HD);
            float ang = (float)pos * freq;
            float c = cosf(ang), sn = sinf(ang);
            float q0 = qh[i], q1 = qh[i + 1];
            qh[i] = q0 * c - q1 * sn;
            qh[i + 1] = q0 * sn + q1 * c;
            float k0 = kh[i], k1 = kh[i + 1];
            kh[i] = k0 * c - k1 * sn;
            kh[i + 1] = k0 * sn + k1 * c;
        }
    }

    size_t layer_off = (size_t)exec_layer * MS * D;
    memcpy(s->k_cache + layer_off + (size_t)pos * D, s->k, D * sizeof(float));
    memcpy(s->v_cache + layer_off + (size_t)pos * D, s->v, D * sizeof(float));

    float inv_sqrt_hd = 1.0f / sqrtf((float)HD);
    for (int h = 0; h < NH; h++) {
        const float *qh = s->q + h * HD;
        float *sc = s->att_scores + (size_t)h * MS;
        float max_s = -1e30f;
        for (int t = 0; t <= pos; t++) {
            const float *kt = s->k_cache + layer_off + (size_t)t * D + h * HD;
            float dot = 0.0f;
            for (int i = 0; i < HD; i++) dot += qh[i] * kt[i];
            float val = dot * inv_sqrt_hd;
            sc[t] = val;
            if (val > max_s) max_s = val;
        }
        float sum_e = 0.0f;
        for (int t = 0; t <= pos; t++) {
            sc[t] = expf(sc[t] - max_s);
            sum_e += sc[t];
        }
        float inv_sum = 1.0f / sum_e;
        float *oh = s->att_out + h * HD;
        memset(oh, 0, HD * sizeof(float));
        for (int t = 0; t <= pos; t++) {
            float w = sc[t] * inv_sum;
            const float *vt = s->v_cache + layer_off + (size_t)t * D + h * HD;
            for (int i = 0; i < HD; i++) oh[i] += w * vt[i];
        }
    }

    matvec_q8(s->xb, s->att_out, bw->wo, D, D, n_threads);
    for (int i = 0; i < D; i++) s->x[i] += s->xb[i];

    rmsnorm(s->xb, s->x, bw->rms_ffn, D);
    matvec_q8(s->hb, s->xb, bw->w1, H, D, n_threads);
    matvec_q8(s->hb2, s->xb, bw->w3, H, D, n_threads);
    for (int i = 0; i < H; i++) {
        float v1 = s->hb[i];
        s->hb[i] = (v1 / (1.0f + expf(-v1))) * s->hb2[i];
    }
    matvec_q8(s->xb, s->hb, bw->w2, D, H, n_threads);
    for (int i = 0; i < D; i++) s->x[i] += s->xb[i];
}

static void forward_step(
    const Model *m,
    RunState *s,
    const int *toks,
    int pos,
    int loops,
    const EngramMap *engrams,
    int n_engrams,
    int n_threads,
    int compute_logits
) {
    int D = (int)m->h.dim, ED = (int)m->h.engram_dim;
    dequant_row_q8(s->x, m->tok_emb, toks[pos], D);

    int use_engram = (n_engrams > 0);
    if (use_engram) {
        uint32_t slots[ENGRAM_HEADS];
        compute_slots_at(toks, m->canon_lut, pos, m->h.engram_slots - 1, slots);
        float scale = engrams[0].h.scale / (float)ENGRAM_HEADS;
        memset(s->e_raw, 0, ED * sizeof(float));
        for (int h = 0; h < ENGRAM_HEADS; h++) {
            size_t off = (size_t)slots[h] * ED;
            for (int d = 0; d < ED; d++) {
                int32_t val = 0;
                for (int e = 0; e < n_engrams; e++) {
                    val += engrams[e].sign * (int32_t)engrams[e].table[off + d];
                }
                if (val > 127) val = 127;
                if (val < -127) val = -127;
                s->e_raw[d] += (float)val * scale;
            }
        }
    }

    int el = 0;
    // Prelude: B0 -> Engram site 0 -> B1
    run_block(m, &m->blocks[0], s, el++, pos, n_threads);
    if (use_engram) apply_engram_site(s->x, s->e_raw, &m->sites[0], s, D, ED);
    run_block(m, &m->blocks[1], s, el++, pos, n_threads);
    memcpy(s->h_pre, s->x, D * sizeof(float));

    // Looped Core: B2..B5 x loops
    for (int r = 0; r < loops; r++) {
        if (r > 0) {
            float beta = 1.0f / (1.0f + expf(-m->h.loop_betas[r - 1]));
            for (int i = 0; i < D; i++) s->x[i] += beta * s->h_pre[i];
        }
        for (uint32_t bi = m->h.n_pre; bi < m->h.n_pre + m->h.n_loop; bi++) {
            run_block(m, &m->blocks[bi], s, el++, pos, n_threads);
        }
    }

    // Coda: Engram site 1 -> B6 -> B7
    if (use_engram) apply_engram_site(s->x, s->e_raw, &m->sites[1], s, D, ED);
    for (uint32_t bi = m->h.n_pre + m->h.n_loop; bi < m->h.n_blocks; bi++) {
        run_block(m, &m->blocks[bi], s, el++, pos, n_threads);
    }

    if (compute_logits) {
        rmsnorm(s->xb, s->x, m->rms_final, D);
        matvec_q8(s->logits, s->xb, m->tok_emb, (int)m->h.vocab_size, D, n_threads);
    }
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
            if (t >= 0 && t < V) {
                logits[t] = (logits[t] > 0.0f) ? (logits[t] / rep_pen) : (logits[t] * rep_pen);
            }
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
        pi[i] = (ProbIdx){e, i};
        sum += e;
    }
    for (int i = 0; i < V; i++) pi[i].p /= sum;
    qsort(pi, (size_t)V, sizeof(ProbIdx), cmp_prob);
    float cum = 0.0f;
    int cut = V;
    for (int i = 0; i < V; i++) {
        cum += pi[i].p;
        if (cum >= top_p) { cut = i + 1; break; }
    }
    float r = randf() * cum;
    float acc = 0.0f;
    int chosen = pi[0].id;
    for (int i = 0; i < cut; i++) {
        acc += pi[i].p;
        if (acc >= r) { chosen = pi[i].id; break; }
    }
    free(pi);
    return chosen;
}

int main(int argc, char **argv) {
    const char *model_path = NULL;
    const char *engram_paths[MAX_DELTAS + 1];
    int engram_signs[MAX_DELTAS + 1];
    int n_engrams = 0;
    int engram_off = 0;
    int loops = 2;
    int n_threads = 2;
    int max_tokens = 120;
    int max_lines = 0; // 0 = unlimited
    int continuation = 0;
    int dump_logits = 0;
    float temp = 0.80f, top_p = 0.90f, rep_pen = 1.12f;
    const char *seed_str = "";
    rng_state = (uint64_t)time(NULL) ^ ((uint64_t)getpid() << 16) ^ 0x9E3779B97F4A7C15ULL;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--model") && i + 1 < argc) model_path = argv[++i];
        else if (!strcmp(argv[i], "--engram") && i + 1 < argc) {
            if (n_engrams < MAX_DELTAS + 1) { engram_paths[n_engrams] = argv[++i]; engram_signs[n_engrams++] = +1; }
        }
        else if (!strcmp(argv[i], "--delta") && i + 1 < argc) {
            if (n_engrams < MAX_DELTAS + 1) { engram_paths[n_engrams] = argv[++i]; engram_signs[n_engrams++] = +1; }
        }
        else if (!strcmp(argv[i], "--sub-delta") && i + 1 < argc) {
            if (n_engrams < MAX_DELTAS + 1) { engram_paths[n_engrams] = argv[++i]; engram_signs[n_engrams++] = -1; }
        }
        else if (!strcmp(argv[i], "--engram-off")) engram_off = 1;
        else if (!strcmp(argv[i], "--loops") && i + 1 < argc) loops = atoi(argv[++i]);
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
    }

    if (!model_path) {
        fprintf(stderr, "Usage: %s --model gen3_core_q8.bin [--engram engram_base.bin] [--delta d.bin] [--loops 2|3] [--seed text]\n", argv[0]);
        return 1;
    }
    if (loops < 1) loops = 1;
    if (loops > MAX_LOOPS) loops = MAX_LOOPS;

    Model m;
    if (load_model(model_path, &m) != 0) return 1;

    EngramMap emaps[MAX_DELTAS + 1];
    int active_engrams = 0;
    if (!engram_off) {
        for (int i = 0; i < n_engrams; i++) {
            if (load_engram(engram_paths[i], engram_signs[i], &emaps[active_engrams]) != 0) return 1;
            active_engrams++;
        }
    }

    RunState s;
    alloc_state(&s, &m, loops);

    int MS = (int)m.h.max_seq_len;
    int *toks = calloc((size_t)MS, sizeof(int));
    int n_toks = 0;
    toks[n_toks++] = BOS_ID;
    if (seed_str[0]) {
        /* 2026-12-30 (Round 82 lab): read the whole page. It used to cut the text at 384 bytes before encoding, so on a longer
           page the model never saw its end and went on from wherever the cut fell, often mid-word. If a page is still too long
           for the context, keep its end: that's what the model goes on from. */
        int nb = (int)strlen(seed_str);
        int *seed_buf = malloc((size_t)(nb > 0 ? nb : 1) * sizeof(int));
        int ns = encode_bpe(&m, seed_str, seed_buf, nb);
        int max_seed = MS - 64;
        int from = ns > max_seed ? ns - max_seed : 0;
        for (int i = from; i < ns; i++) toks[n_toks++] = seed_buf[i];
        free(seed_buf);
    }

    for (int pos = 0; pos < n_toks; pos++) {
        forward_step(&m, &s, toks, pos, loops, emaps, active_engrams, n_threads, pos == n_toks - 1);
    }

    if (dump_logits) {
        ProbIdx *pi = malloc(m.h.vocab_size * sizeof(ProbIdx));
        for (uint32_t i = 0; i < m.h.vocab_size; i++) pi[i] = (ProbIdx){s.logits[i], (int)i};
        qsort(pi, m.h.vocab_size, sizeof(ProbIdx), cmp_prob);
        for (int i = 0; i < 5; i++) printf("TOP%d id=%d logit=%.4f\n", i, pi[i].id, pi[i].p);
        free(pi);
        return 0;
    }

    if (!continuation && seed_str[0]) fputs(seed_str, stdout);

    int gen = 0;
    int newlines_seen = 0;
    while (gen < max_tokens && n_toks < MS) {
        int next_id = sample_token(s.logits, (int)m.h.vocab_size, temp, top_p, rep_pen, toks, n_toks);
        if (next_id == EOS_ID || next_id == BOS_ID) break;
        fwrite(m.vocab[next_id], 1, m.vocab_len[next_id], stdout);
        fflush(stdout);
        for (uint16_t k = 0; k < m.vocab_len[next_id]; k++) {
            if (m.vocab[next_id][k] == '\n') newlines_seen++;
        }
        toks[n_toks++] = next_id;
        gen++;
        if (max_lines > 0 && newlines_seen >= max_lines) break;
        if (gen < max_tokens && n_toks < MS) {
            forward_step(&m, &s, toks, n_toks - 1, loops, emaps, active_engrams, n_threads, 1);
        }
    }
    fputc('\n', stdout);
    return 0;
}
