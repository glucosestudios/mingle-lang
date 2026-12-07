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