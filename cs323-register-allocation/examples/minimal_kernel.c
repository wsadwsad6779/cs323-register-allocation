/** Minimal hand-written kernel used by the doctor / smoke path and by reviewers
 * who want to look at one small function instead of a generated case.
 *
 * ABI is identical to generated kernels:  uint64_t kernel(const uint64_t *, size_t)
 * Six independent accumulators are kept live across the loop back edge.
 */
#include <stdint.h>
#include <stddef.h>

#if defined(__clang__) || defined(__GNUC__)
#define CS323_NOINLINE __attribute__((noinline))
#else
#define CS323_NOINLINE
#endif

CS323_NOINLINE uint64_t kernel(const uint64_t *input, size_t n)
{
    if (n < 8u)
        return 0;

    const uint64_t k0 = 0x9E3779B97F4A7C15ull;
    const uint64_t k1 = 0xBF58476D1CE4E5B9ull;
    const uint64_t k2 = 0x94D049BB133111EBull;
    const uint64_t k3 = 0xD6E8FEB86659FD93ull;
    const uint64_t k4 = 0xA0761D6478BD642Full;
    const uint64_t k5 = 0xE7037ED1A0B428DBull;

    uint64_t a0 = input[0] ^ k0;
    uint64_t a1 = input[1] ^ k1;
    uint64_t a2 = input[2] ^ k2;
    uint64_t a3 = input[3] ^ k3;
    uint64_t a4 = input[4] ^ k4;
    uint64_t a5 = input[5] ^ k5;

    for (size_t i = 6; i < n; ++i) {
        const uint64_t x = input[i];
        a0 = (a0 ^ x) * k0 + a1;
        a1 = (a1 ^ x) * k1 + a2;
        a2 = (a2 ^ x) * k2 + a3;
        a3 = (a3 ^ x) * k3 + a4;
        a4 = (a4 ^ x) * k4 + a5;
        a5 = (a5 ^ x) * k5 + a0;
    }

    uint64_t h = a0 ^ a1;
    h = (h << 1) ^ a2;
    h = (h << 2) ^ a3;
    h = (h << 3) ^ a4;
    h = (h << 4) ^ a5;
    return h;
}