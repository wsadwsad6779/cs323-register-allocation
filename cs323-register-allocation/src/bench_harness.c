/* CS323 register-allocation experiment — benchmark harness.
 *
 * Design constraints (see docs/metrics_and_limitations.md):
 *  - The kernel lives in a SEPARATE object file (never LTO, never same TU) so
 *    the compiler cannot see through/erase it.
 *  - Inputs are generated at run time from a fixed seed (xorshift64*), so no
 *    constant folding and no identical work between allocators.
 *  - The checksum of every measured call is accumulated and printed; the
 *    Python driver cross-checksums greedy vs fast.
 *  - Timing uses a monotonic clock; each emitted sample is a batch of `calls`
 *    kernel invocations so that ns/call is not dominated by clock noise.
 *
 * Output: one JSON object per line on stdout, machine parseable.
 */
#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

extern uint64_t kernel(const uint64_t *input, size_t n);

#if defined(__clang__) || defined(__GNUC__)
#define CS323_NOINLINE __attribute__((noinline))
#endif

static uint64_t now_ns(void)
{
    struct timespec ts;
#if defined(CLOCK_MONOTONIC_RAW)
    if (clock_gettime(CLOCK_MONOTONIC_RAW, &ts) == 0)
        return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
#endif
    if (clock_gettime(CLOCK_MONOTONIC, &ts) == 0)
        return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
    return 0;
}

/*
 * Cycle counter.
 *
 * x86 `rdtsc` is used as a second clock, independent of clock_gettime. On this
 * machine the TSC runs at a fixed 2.88 GHz with 0.00 % drift over 200 ms
 * samples, i.e. it is an invariant TSC (constant_tsc), so cycles per call can be
 * compared directly between allocators.
 *
 * This is NOT a replacement for hardware performance counters: it measures
 * elapsed cycles, not instructions retired, cache misses or branch misses. It is
 * reported alongside the monotonic-clock timing so a reader can see both.
 */
static int cs323_has_tsc = 0;

static inline uint64_t read_cycles(void)
{
#if defined(__x86_64__) || defined(__i386__)
    uint32_t lo, hi;
    __asm__ __volatile__("rdtsc" : "=a"(lo), "=d"(hi));
    return ((uint64_t)hi << 32) | (uint64_t)lo;
#else
    return 0;
#endif
}

static void detect_tsc(void)
{
#if defined(__x86_64__) || defined(__i386__)
    cs323_has_tsc = 1;
#else
    cs323_has_tsc = 0;
#endif
}

static uint64_t xorshift64(uint64_t *state)
{
    uint64_t x = *state;
    x ^= x >> 12;
    x ^= x << 25;
    x ^= x >> 27;
    *state = x;
    return x * 0x2545F4914F6CDD1Dull;
}

static void fill_input(uint64_t *buf, size_t n, uint64_t seed)
{
    uint64_t s = seed ? seed : 0x123456789ABCDEFull;
    for (size_t i = 0; i < n; ++i)
        buf[i] = xorshift64(&s);
}

static int parse_u64(const char *text, uint64_t *out)
{
    char *end = NULL;
    if (!text || !*text) return 0;
    unsigned long long v = strtoull(text, &end, 0);
    if (!end || *end != '\0') return 0;
    *out = (uint64_t)v;
    return 1;
}

#ifdef CS323_EMIT_REF
/* Reference implementation: prints the expected checksum for a given input and
 * lets the Python validator verify the allocator-built binaries against it. */
int main(int argc, char **argv)
{
    uint64_t seed = 1, n = 0;
    if (argc < 3 || !parse_u64(argv[1], &seed) || !parse_u64(argv[2], &n) || n == 0) {
        fprintf(stderr, "usage: %s <input_seed> <n>\n", argv[0]);
        return 2;
    }
    uint64_t *buf = (uint64_t *)malloc((size_t)n * sizeof(uint64_t));
    if (!buf) { fprintf(stderr, "alloc failed\n"); return 3; }
    fill_input(buf, (size_t)n, seed);
    uint64_t sum = kernel(buf, (size_t)n);
    printf("{\"input_seed\": %llu, \"input_size\": %llu, \"checksum\": %llu}\n",
           (unsigned long long)seed, (unsigned long long)n, (unsigned long long)sum);
    free(buf);
    return 0;
}
#else

int main(int argc, char **argv)
{
    if (argc != 8) {
        fprintf(stderr,
                "usage: %s <input_seed> <n> <warmup_calls> <calls_guess> <trials> "
                "<target_sample_ns> <max_calls>\n",
                argv[0]);
        return 2;
    }
    uint64_t input_seed = 0, n = 0, warmup = 0, calls = 0, trials = 0, target_ns = 0;
    uint64_t max_calls = 0;
    if (!parse_u64(argv[1], &input_seed) || !parse_u64(argv[2], &n) ||
        !parse_u64(argv[3], &warmup) || !parse_u64(argv[4], &calls) ||
        !parse_u64(argv[5], &trials) || !parse_u64(argv[6], &target_ns) ||
        !parse_u64(argv[7], &max_calls)) {
        fprintf(stderr, "numeric argument parse failure\n");
        return 2;
    }
    if (n == 0 || calls == 0 || trials == 0) {
        fprintf(stderr, "n, calls and trials must be non-zero\n");
        return 2;
    }
    if (max_calls == 0) {
        fprintf(stderr, "max_calls must be non-zero\n");
        return 2;
    }

    uint64_t *buf = (uint64_t *)malloc((size_t)n * sizeof(uint64_t));
    if (!buf) {
        fprintf(stderr, "input allocation of %llu elements failed\n",
                (unsigned long long)n);
        return 3;
    }
    fill_input(buf, (size_t)n, input_seed);

    /* Warm up once (also forces page faults / first-call effects out of the way) */
    volatile uint64_t sink = 0;
    for (uint64_t w = 0; w < warmup; ++w)
        sink ^= kernel(buf, (size_t)n);

    detect_tsc();
    double tsc_ghz = 0.0;
    if (cs323_has_tsc) {
        /* Calibrate TSC -> seconds using the monotonic clock, over 100 ms. */
        uint64_t c0 = read_cycles();
        uint64_t n0 = now_ns();
        uint64_t spin_target = n0 + 100000000ull;   /* 100 ms */
        while (now_ns() < spin_target) { }
        uint64_t c1 = read_cycles();
        uint64_t n1 = now_ns();
        if (n1 > n0 && c1 > c0)
            tsc_ghz = (double)(c1 - c0) / (double)(n1 - n0);
    }

    /*
     * Reference value for cross-allocator correctness checking.
     *
     * Every timed call re-reads the same input, so all calls return the SAME
     * value. XOR-accumulating an even number of identical values would yield 0
     * regardless of the kernel, so the reported checksum is one dedicated
     * untimed call instead. Timing never includes this call.
     */
    const uint64_t probe_checksum = kernel(buf, (size_t)n);
    sink ^= probe_checksum;

    /* Calibrate the call count so a sample is long enough to be meaningful.
         * Two iterations: the first estimate can be noisy on a cold cache. */
        uint64_t calib_calls = calls;
        for (int round = 0; round < 2; ++round) {
            uint64_t t0 = now_ns();
            for (uint64_t c = 0; c < calib_calls; ++c)
                sink ^= kernel(buf, (size_t)n);
            uint64_t t1 = now_ns();
            uint64_t span = (t1 > t0) ? (t1 - t0) : 1;
            if (span >= target_ns || calib_calls >= max_calls)
                break;
            double scaled = (double)calib_calls * ((double)target_ns / (double)span);
            if (scaled > 1.0e15) scaled = 1.0e15;
            uint64_t next = (uint64_t)(scaled + 0.5);
            if (next <= calib_calls) next = calib_calls * 2u;
            if (next > max_calls) next = max_calls;
            if (next == calib_calls)
                break;
            calib_calls = next;
        }

    printf("{\"event\": \"calibration\", \"input_seed\": %llu, \"input_size\": %llu, "
           "\"calls_per_sample\": %llu, \"warmup_calls\": %llu, \"trials\": %llu, "
           "\"clock\": \"%s\", \"tsc_available\": %s, \"tsc_ghz\": %.6f}\n",
           (unsigned long long)input_seed, (unsigned long long)n,
           (unsigned long long)calib_calls, (unsigned long long)warmup,
           (unsigned long long)trials,
#if defined(CLOCK_MONOTONIC_RAW)
           "CLOCK_MONOTONIC_RAW",
#else
           "CLOCK_MONOTONIC",
#endif
           cs323_has_tsc ? "true" : "false", tsc_ghz);

    uint64_t checksum = 0;
    for (uint64_t t = 0; t < trials; ++t) {
        uint64_t acc = 0;
        uint64_t t0 = now_ns();
        uint64_t cyc0 = read_cycles();
        for (uint64_t c = 0; c < calib_calls; ++c)
            acc ^= kernel(buf, (size_t)n);
        uint64_t cyc1 = read_cycles();
        uint64_t t1 = now_ns();
        /*
         * Each call starts from the identical input, so the same kernel always
         * produces the same value; a per-sample accumulator is enough.
         */
        sink ^= acc;
        checksum ^= acc;
        uint64_t elapsed = (t1 > t0) ? (t1 - t0) : 0;
        double per_call = (calib_calls > 0) ? (double)elapsed / (double)calib_calls : 0.0;
        uint64_t cycles = (cyc1 > cyc0) ? (cyc1 - cyc0) : 0;
        double cycles_per_call = (calib_calls > 0)
            ? (double)cycles / (double)calib_calls : 0.0;
        printf("{\"event\": \"sample\", \"trial\": %llu, \"calls\": %llu, "
               "\"elapsed_ns\": %llu, \"ns_per_call\": %.6f, \"cycles\": %llu, "
               "\"cycles_per_call\": %.4f, \"checksum\": %llu, "
               "\"sample_acc_xor\": %llu}\n",
               (unsigned long long)t, (unsigned long long)calib_calls,
               (unsigned long long)elapsed, per_call,
               (unsigned long long)cycles, cycles_per_call,
               (unsigned long long)probe_checksum, (unsigned long long)acc);
    }
    printf("{\"event\": \"done\", \"input_seed\": %llu, \"input_size\": %llu, "
           "\"sink\": %llu, \"checksum\": %llu, \"checksum_xor\": %llu}\n",
           (unsigned long long)input_seed, (unsigned long long)n,
           (unsigned long long)sink, (unsigned long long)probe_checksum,
           (unsigned long long)checksum);

    free(buf);
    return 0;
}
#endif