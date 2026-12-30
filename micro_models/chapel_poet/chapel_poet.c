/*
 * chapel_poet_mt.c — Zero-dependency pure-C inference engine (CPOE v1 FP16) with optional 2-thread pthreads.
 * Architecture: Pre-RMSNorm Transformer with RoPE, causal multi-head attention, SwiGLU,
 * weight-tied token embeddings, embedded byte-level BPE tokenizer, FP16 weights on disk.
 *
 * Build (Linux/MBA): gcc -O3 -march=native -pthread chapel_poet_mt.c -o chapel-poet -lm
 * Build (macOS):     cc  -O3 -pthread chapel_poet_mt.c -o chapel-poet-mt-mac -lm
 */
#include <math.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define BOS_ID 256
#define EOS_ID 257

typedef struct {
    uint32_t vocab_size, dim, hidden_dim, n_layers, n_heads, max_seq_len, num_merges;
    uint16_t *tok_len;
    uint8_t **tok_bytes;
    uint16_t *merge_a, *merge_b, *merge_m;

    float *tok_emb;       /* [vocab_size, dim] */
    float *attn_norm;     /* [n_layers, dim] */
    float *wq, *wk, *wv, *wo; /* [n_layers, dim, dim] */
    float *ffn_norm;      /* [n_layers, dim] */
    float *w1, *w3;       /* [n_layers, hidden_dim, dim] */
    float *w2;            /* [n_layers, dim, hidden_dim] */
    float *final_norm;    /* [dim] */
} Model;

/* Persistent 1-worker thread pool so 2-thread matvec has near-zero dispatch overhead on macOS & Linux. */
typedef struct {
    int enabled;
    pthread_t worker;
    pthread_mutex_t mu;
    pthread_cond_t cv_work;
    pthread_cond_t cv_done;
    int has_work;
    int quit;
    float *out;
    const float *W;
    const float *x;
    int r0, r1, cols;
} Pool;

static Pool g_pool;

static void matvec_range(float *out, const float *W, const float *x, int r0, int r1, int cols) {
    for (int r = r0; r < r1; r++) {
        const float *row = W + (size_t)r * cols;
        float sum = 0.0f;
        for (int c = 0; c < cols; c++) sum += row[c] * x[c];
        out[r] = sum;
    }
}

static void *pool_worker(void *arg) {
    Pool *p = (Pool *)arg;
    pthread_mutex_lock(&p->mu);
    for (;;) {
        while (!p->has_work && !p->quit) pthread_cond_wait(&p->cv_work, &p->mu);
        if (p->quit) break;
        float *out = p->out;
        const float *W = p->W;
        const float *x = p->x;
        int r0 = p->r0, r1 = p->r1, cols = p->cols;
        pthread_mutex_unlock(&p->mu);

        matvec_range(out, W, x, r0, r1, cols);

        pthread_mutex_lock(&p->mu);
        p->has_work = 0;
        pthread_cond_signal(&p->cv_done);
    }
    pthread_mutex_unlock(&p->mu);
    return NULL;
}

static void pool_init(int threads) {
    memset(&g_pool, 0, sizeof(g_pool));
    if (threads < 2) return;
    pthread_mutex_init(&g_pool.mu, NULL);
    pthread_cond_init(&g_pool.cv_work, NULL);
    pthread_cond_init(&g_pool.cv_done, NULL);
    if (pthread_create(&g_pool.worker, NULL, pool_worker, &g_pool) == 0) {
        g_pool.enabled = 1;
    }
}

static void pool_destroy(void) {
    if (!g_pool.enabled) return;
    pthread_mutex_lock(&g_pool.mu);
    g_pool.quit = 1;
    pthread_cond_signal(&g_pool.cv_work);
    pthread_mutex_unlock(&g_pool.mu);
    pthread_join(g_pool.worker, NULL);
    pthread_mutex_destroy(&g_pool.mu);
    pthread_cond_destroy(&g_pool.cv_work);
    pthread_cond_destroy(&g_pool.cv_done);
    g_pool.enabled = 0;
}

static void matvec(float *out, const float *W, const float *x, int rows, int cols) {
    if (!g_pool.enabled || rows < 256) {
        matvec_range(out, W, x, 0, rows, cols);
        return;
    }
    int mid = rows / 2;
    pthread_mutex_lock(&g_pool.mu);
    g_pool.out = out;
    g_pool.W = W;
    g_pool.x = x;
    g_pool.r0 = mid;
    g_pool.r1 = rows;
    g_pool.cols = cols;
    g_pool.has_work = 1;
    pthread_cond_signal(&g_pool.cv_work);
    pthread_mutex_unlock(&g_pool.mu);

    matvec_range(out, W, x, 0, mid, cols);

    pthread_mutex_lock(&g_pool.mu);
    while (g_pool.has_work) pthread_cond_wait(&g_pool.cv_done, &g_pool.mu);
    pthread_mutex_unlock(&g_pool.mu);
}

static float f16_to_f32(uint16_t h) {
    uint32_t sign = (uint32_t)(h & 0x8000u) << 16;
    uint32_t exp  = (h >> 10) & 0x1Fu;
    uint32_t mant = h & 0x03FFu;
    uint32_t bits;
    if (exp == 0) {
        if (mant == 0) {
            bits = sign;
        } else {
            exp = 1;
            while ((mant & 0x0400u) == 0) { mant <<= 1; exp--; }
            mant &= 0x03FFu;
            bits = sign | ((exp + 112u) << 23) | (mant << 13);
        }
    } else if (exp == 31) {
        bits = sign | 0x7F800000u | (mant << 13);
    } else {
        bits = sign | ((exp + 112u) << 23) | (mant << 13);
    }
    float out;
    memcpy(&out, &bits, sizeof(out));
    return out;
}

static float *read_f16_tensor(FILE *f, size_t n) {
    uint16_t *tmp = (uint16_t *)malloc(n * sizeof(uint16_t));
    float *out = (float *)malloc(n * sizeof(float));
    if (!tmp || !out) { fprintf(stderr, "OOM reading tensor (%zu)\n", n); exit(1); }
    if (fread(tmp, sizeof(uint16_t), n, f) != n) { fprintf(stderr, "Unexpected EOF\n"); exit(1); }
    for (size_t i = 0; i < n; i++) out[i] = f16_to_f32(tmp[i]);
    free(tmp);
    return out;
}

static void load_model(Model *m, const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) { fprintf(stderr, "Cannot open model: %s\n", path); exit(1); }
    char magic[4];
    uint32_t hdr[8];
    if (fread(magic, 1, 4, f) != 4 || memcmp(magic, "CPOE", 4) != 0) {
        fprintf(stderr, "Invalid magic header\n"); exit(1);
    }
    if (fread(hdr, sizeof(uint32_t), 8, f) != 8 || hdr[0] != 1) {
        fprintf(stderr, "Unsupported model version\n"); exit(1);
    }
    m->vocab_size  = hdr[1];
    m->dim         = hdr[2];
    m->hidden_dim  = hdr[3];
    m->n_layers    = hdr[4];
    m->n_heads     = hdr[5];
    m->max_seq_len = hdr[6];
    m->num_merges  = hdr[7];

    m->tok_len = (uint16_t *)calloc(m->vocab_size, sizeof(uint16_t));
    m->tok_bytes = (uint8_t **)calloc(m->vocab_size, sizeof(uint8_t *));
    for (uint32_t i = 0; i < m->vocab_size; i++) {
        if (fread(&m->tok_len[i], sizeof(uint16_t), 1, f) != 1) { fprintf(stderr, "EOF vocab\n"); exit(1); }
        if (m->tok_len[i] > 0) {
            m->tok_bytes[i] = (uint8_t *)malloc(m->tok_len[i]);
            if (fread(m->tok_bytes[i], 1, m->tok_len[i], f) != m->tok_len[i]) { fprintf(stderr, "EOF tok\n"); exit(1); }
        }
    }
    m->merge_a = (uint16_t *)malloc(m->num_merges * sizeof(uint16_t));
    m->merge_b = (uint16_t *)malloc(m->num_merges * sizeof(uint16_t));
    m->merge_m = (uint16_t *)malloc(m->num_merges * sizeof(uint16_t));
    for (uint32_t i = 0; i < m->num_merges; i++) {
        uint16_t t[3];
        if (fread(t, sizeof(uint16_t), 3, f) != 3) { fprintf(stderr, "EOF merges\n"); exit(1); }
        m->merge_a[i] = t[0]; m->merge_b[i] = t[1]; m->merge_m[i] = t[2];
    }

    size_t D = m->dim, H = m->hidden_dim, L = m->n_layers, V = m->vocab_size;
    m->tok_emb   = read_f16_tensor(f, V * D);
    m->attn_norm = (float *)malloc(L * D * sizeof(float));
    m->wq        = (float *)malloc(L * D * D * sizeof(float));
    m->wk        = (float *)malloc(L * D * D * sizeof(float));
    m->wv        = (float *)malloc(L * D * D * sizeof(float));
    m->wo        = (float *)malloc(L * D * D * sizeof(float));
    m->ffn_norm  = (float *)malloc(L * D * sizeof(float));
    m->w1        = (float *)malloc(L * H * D * sizeof(float));
    m->w2        = (float *)malloc(L * D * H * sizeof(float));
    m->w3        = (float *)malloc(L * H * D * sizeof(float));

    for (size_t l = 0; l < L; l++) {
        float *p;
        p = read_f16_tensor(f, D);     memcpy(m->attn_norm + l * D, p, D * sizeof(float)); free(p);
        p = read_f16_tensor(f, D * D); memcpy(m->wq + l * D * D, p, D * D * sizeof(float)); free(p);
        p = read_f16_tensor(f, D * D); memcpy(m->wk + l * D * D, p, D * D * sizeof(float)); free(p);
        p = read_f16_tensor(f, D * D); memcpy(m->wv + l * D * D, p, D * D * sizeof(float)); free(p);
        p = read_f16_tensor(f, D * D); memcpy(m->wo + l * D * D, p, D * D * sizeof(float)); free(p);
        p = read_f16_tensor(f, D);     memcpy(m->ffn_norm + l * D, p, D * sizeof(float)); free(p);
        p = read_f16_tensor(f, H * D); memcpy(m->w1 + l * H * D, p, H * D * sizeof(float)); free(p);
        p = read_f16_tensor(f, D * H); memcpy(m->w2 + l * D * H, p, D * H * sizeof(float)); free(p);
        p = read_f16_tensor(f, H * D); memcpy(m->w3 + l * H * D, p, H * D * sizeof(float)); free(p);
    }
    m->final_norm = read_f16_tensor(f, D);
    fclose(f);
}

static void rmsnorm(float *out, const float *x, const float *w, int n) {
    float ss = 0.0f;
    for (int i = 0; i < n; i++) ss += x[i] * x[i];
    ss = 1.0f / sqrtf(ss / n + 1e-5f);
    for (int i = 0; i < n; i++) out[i] = w[i] * (ss * x[i]);
}

static void softmax(float *x, int n) {
    float mx = x[0];
    for (int i = 1; i < n; i++) if (x[i] > mx) mx = x[i];
    float s = 0.0f;
    for (int i = 0; i < n; i++) { x[i] = expf(x[i] - mx); s += x[i]; }
    float inv = 1.0f / s;
    for (int i = 0; i < n; i++) x[i] *= inv;
}

static int bpe_encode(const Model *m, const char *text, int *out, int max_out) {
    int len = 0;
    if (!text || !*text) return 0;
    const unsigned char *s = (const unsigned char *)text;
    while (*s && len < max_out) out[len++] = (int)(*s++);
    while (len >= 2) {
        int best_rank = -1;
        for (int i = 0; i < len - 1; i++) {
            uint16_t a = (uint16_t)out[i], b = (uint16_t)out[i + 1];
            for (uint32_t r = 0; r < m->num_merges; r++) {
                if (best_rank != -1 && (int)r >= best_rank) break;
                if (m->merge_a[r] == a && m->merge_b[r] == b) {
                    best_rank = (int)r;
                    break;
                }
            }
        }
        if (best_rank < 0) break;
        uint16_t a = m->merge_a[best_rank], b = m->merge_b[best_rank], mid = m->merge_m[best_rank];
        int nl = 0;
        for (int i = 0; i < len; i++) {
            if (i + 1 < len && out[i] == (int)a && out[i + 1] == (int)b) {
                out[nl++] = (int)mid;
                i++;
            } else {
                out[nl++] = out[i];
            }
        }
        len = nl;
    }
    return len;
}

static uint64_t rng_state = 88172645463325252ULL;
static float rng_f32(void) {
    uint64_t x = rng_state;
    x ^= x >> 12; x ^= x << 25; x ^= x >> 27;
    rng_state = x;
    return (float)((x * 2685821657736338717ULL) >> 40) / (float)(1ULL << 24);
}

typedef struct { float prob; int id; } ProbIdx;
static int cmp_prob(const void *a, const void *b) {
    float pa = ((const ProbIdx *)a)->prob, pb = ((const ProbIdx *)b)->prob;
    return (pb > pa) - (pb < pa);
}

static int sample_top_p(float *logits, int V, float temp, float top_p, const int *seen_counts, float rep_pen) {
    if (rep_pen > 1.0f) {
        for (int i = 0; i < V; i++) {
            if (i == '\n') continue;
            if (seen_counts[i] > 0) {
                if (logits[i] > 0) logits[i] /= rep_pen;
                else logits[i] *= rep_pen;
            }
        }
    }
    if (temp <= 0.0f) {
        int best = 0;
        for (int i = 1; i < V; i++) if (logits[i] > logits[best]) best = i;
        return best;
    }
    for (int i = 0; i < V; i++) logits[i] /= temp;
    softmax(logits, V);
    ProbIdx *pi = (ProbIdx *)malloc(V * sizeof(ProbIdx));
    for (int i = 0; i < V; i++) { pi[i].prob = logits[i]; pi[i].id = i; }
    qsort(pi, V, sizeof(ProbIdx), cmp_prob);
    float cum = 0.0f;
    int cut = 0;
    for (int i = 0; i < V; i++) {
        cum += pi[i].prob;
        cut = i + 1;
        if (cum >= top_p) break;
    }
    float r = rng_f32() * cum, acc = 0.0f;
    int chosen = pi[0].id;
    for (int i = 0; i < cut; i++) {
        acc += pi[i].prob;
        if (r <= acc) { chosen = pi[i].id; break; }
    }
    free(pi);
    return chosen;
}

static void forward_step(const Model *m, int token, int pos,
                         float *kcache, float *vcache,
                         float *x, float *xb, float *q, float *att, float *hb, float *hb2, float *logits) {
    int D = (int)m->dim, H = (int)m->hidden_dim, L = (int)m->n_layers;
    int NH = (int)m->n_heads, HD = D / NH, MS = (int)m->max_seq_len, V = (int)m->vocab_size;

    memcpy(x, m->tok_emb + (size_t)token * D, D * sizeof(float));

    for (int l = 0; l < L; l++) {
        rmsnorm(xb, x, m->attn_norm + (size_t)l * D, D);
        float *kpos = kcache + ((size_t)l * MS + pos) * D;
        float *vpos = vcache + ((size_t)l * MS + pos) * D;
        matvec(q,    m->wq + (size_t)l * D * D, xb, D, D);
        matvec(kpos, m->wk + (size_t)l * D * D, xb, D, D);
        matvec(vpos, m->wv + (size_t)l * D * D, xb, D, D);

        for (int h = 0; h < NH; h++) {
            float *qh = q + h * HD;
            float *kh = kpos + h * HD;
            for (int i = 0; i < HD; i += 2) {
                float freq = powf(10000.0f, -((float)i) / (float)HD);
                float ang = (float)pos * freq;
                float c = cosf(ang), s = sinf(ang);
                float q0 = qh[i], q1 = qh[i + 1];
                float k0 = kh[i], k1 = kh[i + 1];
                qh[i] = q0 * c - q1 * s; qh[i + 1] = q0 * s + q1 * c;
                kh[i] = k0 * c - k1 * s; kh[i + 1] = k0 * s + k1 * c;
            }
        }

        float scale = 1.0f / sqrtf((float)HD);
        for (int h = 0; h < NH; h++) {
            float *qh = q + h * HD;
            float *ah = att + h * MS;
            for (int t = 0; t <= pos; t++) {
                float *kh = kcache + ((size_t)l * MS + t) * D + h * HD;
                float dot = 0.0f;
                for (int i = 0; i < HD; i++) dot += qh[i] * kh[i];
                ah[t] = dot * scale;
            }
            softmax(ah, pos + 1);
            float *oh = xb + h * HD;
            for (int i = 0; i < HD; i++) {
                float sum = 0.0f;
                for (int t = 0; t <= pos; t++) {
                    float *vh = vcache + ((size_t)l * MS + t) * D + h * HD;
                    sum += ah[t] * vh[i];
                }
                oh[i] = sum;
            }
        }
        float *o_proj = att;
        matvec(o_proj, m->wo + (size_t)l * D * D, xb, D, D);
        for (int i = 0; i < D; i++) x[i] += o_proj[i];

        rmsnorm(xb, x, m->ffn_norm + (size_t)l * D, D);
        matvec(hb,  m->w1 + (size_t)l * H * D, xb, H, D);
        matvec(hb2, m->w3 + (size_t)l * H * D, xb, H, D);
        for (int i = 0; i < H; i++) {
            float v = hb[i];
            hb[i] = (v / (1.0f + expf(-v))) * hb2[i];
        }
        matvec(xb, m->w2 + (size_t)l * D * H, hb, D, H);
        for (int i = 0; i < D; i++) x[i] += xb[i];
    }
    rmsnorm(x, x, m->final_norm, D);
    matvec(logits, m->tok_emb, x, V, D);
}

int main(int argc, char **argv) {
    const char *model_path = NULL;
    const char *seed_text = "";
    int max_tokens = 120, max_lines = 6, threads = 2, continuation = 0;
    float temp = 0.85f, top_p = 0.9f, rep_pen = 1.12f;
    uint64_t rng = (uint64_t)time(NULL) ^ ((uint64_t)clock() << 17);

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--model") && i + 1 < argc) model_path = argv[++i];
        else if (!strcmp(argv[i], "--seed") && i + 1 < argc) seed_text = argv[++i];
        else if (!strcmp(argv[i], "--max-tokens") && i + 1 < argc) max_tokens = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--max-lines") && i + 1 < argc) max_lines = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--temp") && i + 1 < argc) temp = (float)atof(argv[++i]);
        else if (!strcmp(argv[i], "--top-p") && i + 1 < argc) top_p = (float)atof(argv[++i]);
        else if (!strcmp(argv[i], "--rep-penalty") && i + 1 < argc) rep_pen = (float)atof(argv[++i]);
        else if (!strcmp(argv[i], "--rng") && i + 1 < argc) rng = strtoull(argv[++i], NULL, 10);
        else if (!strcmp(argv[i], "--threads") && i + 1 < argc) threads = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--continuation")) continuation = 1;
    }
    if (!model_path) { fprintf(stderr, "Usage: %s --model model.bin [--seed ...] [--threads 2] [--continuation]\n", argv[0]); return 1; }
    rng_state = rng ? rng : 42ULL;

    pool_init(threads);
    Model m;
    load_model(&m, model_path);

    int D = (int)m.dim, H = (int)m.hidden_dim, L = (int)m.n_layers;
    int NH = (int)m.n_heads, MS = (int)m.max_seq_len, V = (int)m.vocab_size;

    float *kcache = (float *)calloc((size_t)L * MS * D, sizeof(float));
    float *vcache = (float *)calloc((size_t)L * MS * D, sizeof(float));
    float *x      = (float *)malloc(D * sizeof(float));
    float *xb     = (float *)malloc(D * sizeof(float));
    float *q      = (float *)malloc(D * sizeof(float));
    float *att    = (float *)malloc(((size_t)NH * MS > (size_t)D ? (size_t)NH * MS : (size_t)D) * sizeof(float));
    float *hb     = (float *)malloc(H * sizeof(float));
    float *hb2    = (float *)malloc(H * sizeof(float));
    float *logits = (float *)malloc(V * sizeof(float));
    int *seen     = (int *)calloc(V, sizeof(int));

    int max_seed = MS > 96 ? MS - 64 : MS / 2;
    if (max_seed > 256) max_seed = 256;
    int prompt[260];
    int plen = 0;
    prompt[plen++] = BOS_ID;
    if (seed_text && *seed_text) {
        int slen = bpe_encode(&m, seed_text, prompt + plen, max_seed);
        plen += slen;
        for (int i = 1; i < plen; i++) seen[prompt[i]]++;
        if (!continuation) fwrite(seed_text, 1, strlen(seed_text), stdout);
    }

    int token = prompt[0], pos = 0, lines = 0;
    if (!continuation) {
        for (size_t i = 0; i < strlen(seed_text); i++) if (seed_text[i] == '\n') lines++;
    }

    int end_pos = plen + max_tokens;
    if (end_pos >= MS) end_pos = MS - 1;

    while (pos < end_pos) {
        forward_step(&m, token, pos, kcache, vcache, x, xb, q, att, hb, hb2, logits);
        if (pos + 1 < plen) {
            token = prompt[pos + 1];
        } else {
            logits[BOS_ID] = -1e9f;
            int next = sample_top_p(logits, V, temp, top_p, seen, rep_pen);
            if (next == EOS_ID) break;
            if (next < V && m.tok_len[next] > 0) {
                fwrite(m.tok_bytes[next], 1, m.tok_len[next], stdout);
                for (uint16_t k = 0; k < m.tok_len[next]; k++) {
                    if (m.tok_bytes[next][k] == '\n') lines++;
                }
            }
            seen[next]++;
            token = next;
            if (max_lines > 0 && lines >= max_lines) break;
        }
        pos++;
    }
    putchar('\n');
    pool_destroy();
    return 0;
}
