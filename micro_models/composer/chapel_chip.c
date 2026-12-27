/* chapel_chip — the Little Composer's sound chip (Camp MBP, Round 69).
 *
 * A small sound chip in software, built to the limits a 16-bit console had around 1990: eight voices, 64 KB of sound
 * memory for everything (instruments and echo together), instruments squeezed to 4 bits a sample, a soft 4-point
 * interpolator, an envelope per voice, and one shared echo with an 8-tap filter. 32 kHz, 16-bit, stereo.
 *
 * Every instrument is worked out from sums of sines and a seeded noise when the chip is switched on. Nothing here is
 * copied from any console, game or recording.
 *
 * It reads a list of notes on stdin and writes a WAV on stdout:
 *     L <samples>                                      how long to run
 *     E <delay 1-15, 16 ms each> <feedback> <volume>   the echo (-128..127)
 *     N <at> <voice 0-7> <instrument> <midi note> <samples held> <volume 0-127> <pan -64..64> <echo 0/1>
 *
 *     cc -O2 -o chapel-chip chapel_chip.c -lm
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define RATE 32000
#define VOICES 8
#define RAM 65536
#define MAX_NOTES 20000
#define MAX_SECONDS 180

static uint8_t ram[RAM];
static int ram_top = 0x200;                 /* where the next instrument goes; the echo has the far end */

typedef struct { const char *name; int start, loop; double base; int a, d, s, r, vib; } Inst;
/* a: ms to rise, d: ms to fall to the held level, s: held level /128, r: ms to die away while held (0: stays), vib: cents */
static Inst inst[16];
static int n_inst = 0;

static uint32_t seed = 1987;
static double noise(void) { seed ^= seed << 13; seed ^= seed >> 17; seed ^= seed << 5; return (double)seed / 2147483648.0 - 1.0; }
static int clamp16(int v) { return v > 32767 ? 32767 : v < -32768 ? -32768 : v; }

/* ---- 4 bits a sample: nine bytes hold sixteen samples, each predicted from the two before it */
static int predict(int filter, int p1, int p2) {
    switch (filter) {
        case 1: return p1 - (p1 >> 4);
        case 2: return 2 * p1 - ((3 * p1) >> 5) - p2 + (p2 >> 4);
        case 3: return 2 * p1 - ((13 * p1) >> 6) - p2 + ((3 * p2) >> 4);
    }
    return 0;
}

static int squeeze(const double *x, int n, int loop) {   /* returns where it starts in sound memory, or -1 if it's full */
    int start = ram_top, p1 = 0, p2 = 0;
    if (ram_top + n / 16 * 9 > RAM) return -1;
    for (int b = 0; b < n; b += 16) {
        double best = 1e30; int bf = 0, bs = 0, b1 = 0, b2 = 0; uint8_t bn[16] = {0};
        for (int f = 0; f < ((b == 0 || b == loop) ? 1 : 4); f++)
            for (int sh = 0; sh <= 12; sh++) {
                int q1 = p1, q2 = p2; double err = 0; uint8_t nib[16];
                for (int i = 0; i < 16; i++) {
                    int want = (int)lrint(x[b + i] * 15000.0), base = predict(f, q1, q2), step = (1 << sh) >> 1;
                    int q = step ? (int)lrint((double)(want - base) / step) : 0;
                    q = q > 7 ? 7 : q < -8 ? -8 : q;
                    int got = clamp16(base + ((q * (1 << sh)) >> 1));
                    err += (double)(got - want) * (got - want); nib[i] = (uint8_t)(q & 15); q2 = q1; q1 = got;
                }
                if (err < best) { best = err; bf = f; bs = sh; b1 = q1; b2 = q2; memcpy(bn, nib, 16); }
            }
        int last = b + 16 >= n;
        ram[ram_top++] = (uint8_t)(bs << 4 | bf << 2 | (last && loop >= 0) << 1 | last);
        for (int i = 0; i < 16; i += 2) ram[ram_top++] = (uint8_t)(bn[i] << 4 | bn[i + 1]);
        p1 = b1; p2 = b2;
    }
    return start;
}

static void add(const char *name, const double *x, int n, int loop, double base, int a, int d, int s, int r, int vib) {
    double top = 1e-9; static double y[65536];
    for (int i = 0; i < n; i++) top = fmax(top, fabs(x[i]));
    for (int i = 0; i < n; i++) y[i] = x[i] / top;
    int at = squeeze(y, n, loop);
    if (at < 0) { fprintf(stderr, "no room for %s\n", name); exit(1); }
    inst[n_inst++] = (Inst){name, at, loop < 0 ? -1 : at + loop / 16 * 9, base, a, d, s, r, vib};
}

/* the note a stretch of samples sounds when it holds one cycle every `period` samples */
static double note_of(double period) { return 69.0 + 12.0 * log2(RATE / period / 440.0); }

/* a pluck: bright partials that fade into one plain, looping cycle */
static void pluck(const char *name, const double *amp, const double *ratio, const double *life, int parts, int period, int cycles,
                  int a, int d, int s, int r) {
    static double x[65536]; int n = period * cycles, loop = n - period * 2;
    for (int i = 0; i < n; i++) {
        double t = (double)i / RATE, v = 0;
        for (int k = 0; k < parts; k++) {
            double fade = life[k] > 0 ? exp(-t / life[k]) * (i < loop ? 1.0 - (double)i / loop : 0.0) : 1.0;
            v += amp[k] * fade * sin(2 * M_PI * ratio[k] * i / period);
        }
        x[i] = v;
    }
    add(name, x, n, loop, note_of(period), a, d, s, r, 0);
}

/* many players at once: every partial spread a little either side of itself, so the loop shimmers and still joins up */
static void section(const char *name, int len, int cycles, int partials, double (*shape)(int), int spread, int a, int d, int s, int r, int vib) {
    static double x[65536]; memset(x, 0, sizeof(double) * (size_t)len);
    for (int p = 1; p <= partials; p++)
        for (int j = -spread; j <= spread; j++) {
            double amp = shape(p) * (j ? .42 : 1), ph = (noise() + 1) * M_PI; int bin = p * (cycles + j);
            for (int i = 0; i < len; i++) x[i] += amp * sin(2 * M_PI * bin * i / len + ph);
        }
    add(name, x, len, 0, note_of((double)len / cycles), a, d, s, r, vib);
}
static double strings_shape(int p) { return 1.0 / pow(p, 1.35); }
static double choir_shape(int p) { double f = p * 500.0; return 0.25 / p + exp(-pow((f - 700) / 260, 2)) * .5 + exp(-pow((f - 1150) / 300, 2)) * .3 + exp(-pow((f - 2700) / 400, 2)) * .06; }
static double flute_shape(int p) { static const double h[] = {0, 1, .34, .16, .05, .02}; return p < 6 ? h[p] : 0; }
static double reed_shape(int p) { return p % 2 ? 1.0 / pow(p, 1.25) : .16 / p; }

static void one_shot(const char *name, double secs, double (*f)(double), double base) {
    static double x[65536]; int n = (int)(secs * RATE) / 16 * 16;
    for (int i = 0; i < n; i++) x[i] = f((double)i / RATE) * fmin(1.0, (n - i) / 200.0);
    add(name, x, n, -1, base, 0, 0, 128, 0, 0);
}
static double hp_last = 0, hp_out = 0;
static double hiss(double keep) { double w = noise(); hp_out = keep * (hp_out + w - hp_last); hp_last = w; return hp_out; }
static double kick(double t) { return sin(2 * M_PI * (47 * t + 5.2 * (1 - exp(-t * 26)))) * exp(-t * 15) + .12 * noise() * exp(-t * 350); }
static double snare(double t) { return .5 * sin(2 * M_PI * 188 * t) * exp(-t * 30) + .55 * hiss(.55) * exp(-t * 21); }
static double hat(double t) { return hiss(.15) * exp(-t * 85); }
static double open_hat(double t) { return hiss(.15) * exp(-t * 19); }
static double rim(double t) { return (sin(2 * M_PI * 1720 * t) + .6 * sin(2 * M_PI * 2630 * t)) * exp(-t * 130); }
static double shaker(double t) { return hiss(.3) * sin(M_PI * fmin(1, t / .055)) * exp(-t * 22); }

static void switch_on(void) {
    { double a[] = {1, .30, .42, .22, .10}, q[] = {1, 2, 3.0, 5.4, 8.9}, l[] = {0, 0, .10, .05, .02}; pluck("bell", a, q, l, 5, 48, 60, 1, 0, 128, 900); }
    { double a[] = {1, .5, .33, .24, .16, .10, .07}, q[] = {1, 2, 3, 4, 5, 6, 7}, l[] = {0, 0, .11, .07, .05, .035, .025}; pluck("harp", a, q, l, 7, 96, 36, 1, 0, 128, 620); }
    { double a[] = {1, .22, .5, .2}, q[] = {1, 2, 3.98, 9.9}, l[] = {0, 0, .055, .02}; pluck("marimba", a, q, l, 4, 96, 30, 1, 0, 128, 300); }
    { double a[] = {1, .16, .30, .35, .12}, q[] = {1, 2, 3, 7, 14}, l[] = {0, 0, .30, .10, .03}; pluck("tines", a, q, l, 5, 64, 60, 2, 0, 128, 1100); }
    { double a[] = {1, .62, .34, .20, .12, .07}, q[] = {1, 2, 3, 4, 5, 6}, l[] = {0, 0, .16, .09, .06, .03}; pluck("bass", a, q, l, 6, 256, 14, 3, 140, 84, 1500); }
    section("strings", 8192, 128, 14, strings_shape, 1, 190, 0, 128, 0, 0);
    section("choir", 8192, 128, 10, choir_shape, 1, 240, 0, 128, 0, 0);
    section("flute", 1024, 16, 5, flute_shape, 0, 40, 200, 104, 0, 14);
    section("reed", 1024, 16, 11, reed_shape, 0, 14, 260, 92, 0, 11);
    one_shot("kick", .22, kick, 60);
    one_shot("snare", .20, snare, 60);
    one_shot("hat", .05, hat, 60);
    one_shot("open_hat", .20, open_hat, 60);
    one_shot("rim", .035, rim, 60);
    one_shot("shaker", .09, shaker, 60);
}

/* ---- the eight voices */
typedef struct { const Inst *in; int addr, pos, on, left, buf[4], p1, p2, phase, vol, pan, echo, age; double env, tail_l, tail_r, step; int stage; } Voice;
typedef struct { int at, voice, inst, len, vol, pan, echo, n; double midi; } Note;
static Voice voice[VOICES];
static Note notes[MAX_NOTES];
static int gauss_w[256][4];

static int next_sample(Voice *v) {
    if (v->addr < 0) return 0;
    int head = ram[v->addr], nib = ram[v->addr + 1 + v->pos / 2];
    nib = v->pos % 2 ? nib & 15 : nib >> 4; if (nib > 7) nib -= 16;
    int s = clamp16(predict(head >> 2 & 3, v->p1, v->p2) + ((nib * (1 << (head >> 4))) >> 1));
    v->p2 = v->p1; v->p1 = s;
    if (++v->pos == 16) { v->pos = 0; v->addr = head & 1 ? (head & 2 ? v->in->loop : -1) : v->addr + 9; }
    return s;
}

static int by_time(const void *a, const void *b) { const Note *x = a, *y = b; return x->at != y->at ? (x->at > y->at) - (x->at < y->at) : x->n - y->n; }
static void put16(int v) { fputc(v & 255, stdout); fputc(v >> 8 & 255, stdout); }
static void put32(uint32_t v) { put16((int)(v & 65535)); put16((int)(v >> 16)); }

int main(int argc, char **argv) {
    int total = 0, delay = 10, feedback = 52, echo_vol = 34, n = 0; char line[256];
    switch_on();
    if (argc > 1 && !strcmp(argv[1], "--about")) {
        for (int i = 0; i < n_inst; i++) printf("%d %s\n", i, inst[i].name);
        printf("instruments %d bytes of %d\n", ram_top - 0x200, RAM); return 0;
    }
    while (fgets(line, sizeof line, stdin)) {
        Note k = {0};
        if (line[0] == 'L') sscanf(line + 1, "%d", &total);
        else if (line[0] == 'E') sscanf(line + 1, "%d %d %d", &delay, &feedback, &echo_vol);
        else if (line[0] == 'N' && n < MAX_NOTES && sscanf(line + 1, "%d %d %d %lf %d %d %d %d", &k.at, &k.voice, &k.inst, &k.midi, &k.len, &k.vol, &k.pan, &k.echo) == 8
                 && k.voice >= 0 && k.voice < VOICES && k.inst >= 0 && k.inst < n_inst) { k.n = n; notes[n++] = k; }
    }
    if (total < 1 || total > MAX_SECONDS * RATE) { fprintf(stderr, "how long?\n"); return 1; }
    delay = delay < 1 ? 1 : delay > 15 ? 15 : delay;
    if (ram_top > RAM - delay * 2048) { fprintf(stderr, "instruments and echo don't fit in 64 KB\n"); return 1; }
    qsort(notes, (size_t)n, sizeof(Note), by_time);
    for (int f = 0; f < 256; f++) {
        double w[4], sum = 0;
        for (int i = 0; i < 4; i++) { double d = i - 1 - f / 256.0; w[i] = exp(-d * d / (2 * .55 * .55)); sum += w[i]; }
        for (int i = 0; i < 4; i++) gauss_w[f][i] = (int)lrint(w[i] / sum * 2048);
    }
    static const int fir[8] = {12, 33, 43, 43, 19, -2, -13, -7};   /* takes the top off each repeat; sums to 128 */
    int echo_at = RAM - delay * 2048, echo_n = delay * 512, ep = 0, hist[2][8] = {{0}}, hp = 0, next = 0;
    fwrite("RIFF", 1, 4, stdout); put32((uint32_t)(36 + total * 4)); fwrite("WAVEfmt ", 1, 8, stdout);
    put32(16); put16(1); put16(2); put32(RATE); put32(RATE * 4); put16(4); put16(16); fwrite("data", 1, 4, stdout); put32((uint32_t)total * 4);
    for (int t = 0; t < total; t++) {
        for (; next < n && notes[next].at <= t; next++) {
            const Note *k = &notes[next]; Voice *v = &voice[k->voice]; double tl = v->tail_l, tr = v->tail_r;
            memset(v, 0, sizeof *v); v->tail_l = tl; v->tail_r = tr;   /* what was sounding is let go over 2 ms, not cut */
            v->in = &inst[k->inst]; v->addr = v->in->start; v->on = 1; v->left = k->len; v->vol = k->vol; v->pan = k->pan; v->echo = k->echo;
            v->step = pow(2, (k->midi - v->in->base) / 12) * 4096; for (int i = 0; i < 4; i++) v->buf[i] = next_sample(v);
        }
        double dry[2] = {0, 0}, send[2] = {0, 0};
        for (int i = 0; i < VOICES; i++) {
            Voice *v = &voice[i]; double l = 0, r = 0;
            if (v->on) {
                const Inst *in = v->in; double ms = RATE / 1000.0;
                if (v->left-- <= 0) { v->env -= 1.0 / (30 * ms) * (v->env * 1.4 + .05); if (v->env <= 0) v->on = 0; }
                else if (v->stage == 0) { v->env += 1.0 / ((in->a + .5) * ms); if (v->env >= 1) { v->env = 1; v->stage = 1; } }
                else if (v->stage == 1 && in->d && v->env > in->s / 128.0) v->env += (in->s / 128.0 * .98 - v->env) / (in->d * ms * .5);
                else if (in->r) v->env -= v->env / (in->r * ms);
                const int *w = gauss_w[v->phase >> 4 & 255];
                double s = (v->buf[0] * w[0] + v->buf[1] * w[1] + v->buf[2] * w[2] + v->buf[3] * w[3]) / 2048.0 * v->env * v->vol / 128.0;
                double p = (v->pan + 64) / 128.0; l = s * cos(p * M_PI / 2); r = s * sin(p * M_PI / 2);
                double bend = in->vib && v->age > RATE / 4 ? 1 + in->vib / 1731.0 * sin(2 * M_PI * 5.1 * v->age / RATE) * fmin(1, (v->age - RATE / 4) / (RATE * .4)) : 1;
                int step = (int)(v->step * bend); v->phase += step > 0x3fff ? 0x3fff : step; v->age++;
                while (v->phase >= 4096) { v->phase -= 4096; v->buf[0] = v->buf[1]; v->buf[1] = v->buf[2]; v->buf[2] = v->buf[3]; v->buf[3] = next_sample(v); }
                if (v->age < 64) { l = l * v->age / 64 + v->tail_l * (64 - v->age) / 64; r = r * v->age / 64 + v->tail_r * (64 - v->age) / 64; }
                else { v->tail_l = l; v->tail_r = r; }
                if (v->addr < 0 && !v->buf[0] && !v->buf[3]) v->on = 0;
            }
            if (!v->on) { v->tail_l = v->tail_r = 0; }
            dry[0] += l; dry[1] += r; if (v->echo) { send[0] += l; send[1] += r; }
        }
        int out[2];
        for (int c = 0; c < 2; c++) {
            uint8_t *e = &ram[echo_at + ep * 4 + c * 2]; hist[c][hp] = (int16_t)(e[0] | e[1] << 8); int wet = 0;
            for (int i = 0; i < 8; i++) wet += hist[c][(hp + 8 - i) & 7] * fir[i];
            wet >>= 7; int back = clamp16((int)send[c] + (wet * feedback >> 7)); e[0] = (uint8_t)(back & 255); e[1] = (uint8_t)(back >> 8 & 255);
            out[c] = clamp16((int)(dry[c] * .62) + (wet * echo_vol >> 7));
        }
        ep = (ep + 1) % echo_n; hp = (hp + 1) & 7; put16(out[0]); put16(out[1]);
    }
    return 0;
}
