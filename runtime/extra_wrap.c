#include <stdint.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
#include <sys/time.h>

typedef int64_t word;

/* ---------- random ---------- */
static uint64_t rng_state = 0x853c49e6748fea9bULL;

void mg_rnd_seed(word s) {
    rng_state = (uint64_t)s;
    if (rng_state == 0) rng_state = 0x853c49e6748fea9bULL;
}

static uint64_t xorshift64(void) {
    uint64_t x = rng_state;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    rng_state = x;
    return x;
}

word mg_rnd_int(word lo, word hi) {
    if (hi < lo) { word t = lo; lo = hi; hi = t; }
    uint64_t range = (uint64_t)(hi - lo) + 1;
    return lo + (word)(xorshift64() % range);
}

/* ---------- time ---------- */
word mg_time_now(void) {
    return (word)time(NULL);
}

word mg_time_millis(void) {
    struct timeval tv;
    gettimeofday(&tv, NULL);
    return (word)tv.tv_sec * 1000 + tv.tv_usec / 1000;
}

void mg_time_sleep(word ms) {
    if (ms <= 0) return;
    struct timespec ts;
    ts.tv_sec  = ms / 1000;
    ts.tv_nsec = (ms % 1000) * 1000000L;
    nanosleep(&ts, NULL);
}
#include <math.h>
#include <string.h>
#include <stdlib.h>
#include <stdio.h>

typedef int64_t word;
extern word mg_new_string(const char *data, word length);

static word from_f64(double v) {
    word r;
    memcpy(&r, &v, sizeof(word));
    return r;
}

static double to_f64(word v) {
    double r;
    memcpy(&r, &v, sizeof(double));
    return r;
}

word mg_math_sqrt(word x) { return from_f64(sqrt(to_f64(x))); }
word mg_math_sin(word x) { return from_f64(sin(to_f64(x))); }
word mg_math_cos(word x) { return from_f64(cos(to_f64(x))); }
word mg_math_pow(word a, word b) { return from_f64(pow(to_f64(a), to_f64(b))); }
word mg_math_floor(word x) { return from_f64(floor(to_f64(x))); }
word mg_math_ceil(word x) { return from_f64(ceil(to_f64(x))); }
word mg_math_abs(word x) { return from_f64(fabs(to_f64(x))); }

word mg_float_to_str(word x) {
    char buf[64];
    double v = to_f64(x);
    int len = snprintf(buf, sizeof(buf), "%.17g", v);
    return mg_new_string(buf, len);
}

word mg_str_to_float(word x) {
    const char *s = (const char *)x + 8;
    double v = strtod(s, NULL);
    return from_f64(v);
}

word mg_int_to_float(word x) {
    return from_f64((double)x);
}

word mg_float_to_int(word x) {
    return (word)to_f64(x);
}
