# Metrics, Provenance and Limitations

This document is the **audit trail** for every number the project exports. It is
the file B must review first, and the file C must read before plotting anything.

Machine used for the recorded run:

| Item | Value |
|---|---|
| Host OS | Windows 11 (build 10.0.26300) |
| Execution environment | WSL2, Ubuntu 26.04.1 LTS (Resolute Raccoon), kernel 6.18.58.1-microsoft-standard-WSL2 |
| Architecture | x86_64 |
| CPU | Arrow Lake (Intel), reported by `llc --version` as `arrowlake-s` |
| Clang | `/usr/bin/clang`, Ubuntu clang version **21.1.8** (6ubuntu1), **release build** |
| LLVM / llc | `/home/asus/llvm-build/bin/llc`, LLVM **21.1.8**, **Optimized build with assertions** (built locally) |
| llvm-size | `/usr/bin/llvm-size`, LLVM 21.1.8 |
| Python | 3.14.4 |

**The two tools are deliberately different builds**, and this matters:

| Tool | Build | Why this one |
|---|---|---|
| `clang` | Ubuntu **release** build (`/usr/bin/clang`) | only generates LLVM IR; `-stats` plays no role, so assertions add nothing |
| `llc` | locally built **asserts-enabled** build (`/home/asus/llvm-build/bin/llc`) | `llc -stats` exists **only** when assertions are on; the spill counters depend on it |

Both are LLVM/clang **21.1.8**, so the major versions match; `run.py --mode doctor`
enforces that and refuses to continue on a mismatch.

The authoritative record is the run itself:
`data/exports/latest/environment.json -> tools.llc.version` contains
`"Optimized build with assertions."`, and
`data/exports/latest/toolchain_probe.json -> supports_stats_flag` is `true`.
If those two ever disagree with this document, **the JSON is right** - this page
describes the reference machine, the JSON describes the machine that actually ran.

(An earlier draft of this page claimed both tools were release builds. That was
true before the asserts-enabled llc was built and is kept here only as a warning
about how easy this distinction is to get wrong: a release `llc` silently emits
**no** statistics while still exiting 0, so the mistake does not announce itself.)

---

## 1. The three metric families — never mix them

| Family | Source | Unit | What it does **not** mean |
|---|---|---|---|
| Machine-level pressure | backward liveness dataflow over pre-RA MIR | simultaneously live virtual registers, per register class | not "number of C variables"; not a spill count |
| Spill traffic | post-RA MIR `%stack.N` annotations | store / load / slot **counts** | not LLVM's `NumSpills`; not a runtime cycle count |
| Wall clock | monotonic clock around process / batch | ms (compile), ns/call (run) | `llc_wall_ms` is **not** the RA pass time |

`docs/../contracts/schema.md` lists every column and which family it belongs to.

---

## 2. RQ1 — measuring register pressure (no source-level proxy)

### Why `target_pressure` is not evidence

`config/experiment.json` defines `level_pressure = {low: 4, medium: 12, high: 24}`.
That number is a **generator parameter**: it is the number of accumulator values
the generated `kernel` keeps live across the loop back edge. Source-level counts
are not machine-level pressure, so `target_pressure` is exported as
`target_pressure` and is *never* placed in `measured_pressure`.

### What `measured_pressure` actually is

`src/pressure_check.py` implements:

1. **MIR extraction** with `llc -print-before=<pass>` (see §2.1 for why not
   `-stop-before`).
2. **Parsing** of the machine function `kernel`: basic blocks, instructions,
   `successors:` edges, virtual-register operands (`%N:class`).
3. **Canonicalisation**: `%446.sub_32bit` and `%446` are one virtual register;
   x86 classes `gr8/gr16/gr32/gr64` (and their `_nosp`/`_nop`/`_with_sub_8bit`
   variants) all consume the same physical file, so they are one pressure set.
4. **Backward live-variable dataflow** over the MIR CFG:
   `live_out[b] = ∪ live_in[succ]`, `live_in[b] = use[b] ∪ (live_out[b] − def[b])`,
   iterated to a fixed point (≤ 500 rounds).
5. **Constant exclusion.** LLVM hoists loop-invariant immediates into registers
   with `MOV64ri`/`MOV32ri`. Those vregs are identified (a vreg counts as a
   constant only if *every* definition is immediate materialisation), removed
   from the live sets, and re-removed after each use-merge so they cannot
   re-enter. Without this, measured pressure partly reflects constant
   materialisation rather than live program values. Both figures are kept:
   `measured_pressure` (excluded) and `detail.pressure_including_constants`.
6. **Per-block reverse walk** from `live_out`, updating the live set instruction
   by instruction, recording the maximum count of live virtual registers per
   register class.

`measured_pressure` = peak of the dominant register class, constants excluded.
`pressure_method` = `mir_liveness`, `pressure_units` =
`simultaneously live virtual registers (dominant class)`, and
`pressure_verified = true` **only** for this method.

Weaker levels are recorded but never claim verification:

| `pressure_method` | Meaning | `pressure_verified` |
|---|---|---|
| `mir_liveness` | dataflow peak described above | `true` |
| `vreg_count` | only distinct vreg names were counted — a lower bound on names, not a peak | `false` |
| `none` | no MIR was obtainable; `measured_pressure` is empty | `false` |

### 2.1 `-stop-before` does not work on this toolchain (verified)

On LLVM 21.1.8 the stop-* IR pass names shadow the machine pass names:
`llc -stop-before=greedy` (and `regallocfast`, `virtregrewriter`, `prologepilog`,
`machine-scheduler`) emits **LLVM IR**, not MIR. This was probed directly:

```
$ llc -O=2 -stop-after=greedy -o - case.ll | head -2
--- |
  ; ModuleID = 'case.ll'
```

`-print-before=<pass>` / `-print-after=<pass>` *do* emit machine IR on stderr.
`toolchain_probe.json` records the probe results and
`probe_llc()` only sets `supports_print_mir` after observing
`# Machine code for function` in the output.

### 2.2 Measured result (real data, full run)

Final numbers from the 20-seed run. `measured` is the value used in analysis
(constants excluded); `incl.` is the same peak with hoisted constants counted and
`const vregs` is how many constant registers were removed.

| family | level | target | measured mean +- sd (20 seeds) | incl. (seed 1) | const vregs |
|---|---|---|---|---|---|
| arithmetic | low | 4 | 8.0 +- 0.00 | 17 | 11 |
| arithmetic | medium | 12 | 16.0 +- 0.00 | 32 | 17 |
| arithmetic | high | 24 | 28.0 +- 0.00 | 47 | 22 |
| branch | low | 4 | 7.5 +- 0.69 | 11 | 5 |
| branch | medium | 12 | 15.0 +- 0.00 | 27 | 13 |
| branch | high | 24 | 27.0 +- 0.00 | 44 | 18 |

After exclusion the ladder sits at roughly `target_pressure + 3..4` (the extra
values are loop/index temporaries). Without the exclusion the figure would be
about twice the real value, so the ladder would partly measure constant
materialisation rather than live program values.

Pressure is a **controlled variable**: 20 seeds produce almost no variance. Seeds
vary the constants *and* the dependency wiring (each accumulator folds in a
seed-derived partner), so replicates differ in schedule and latency structure
while the live-value count is held fixed - the correct design for a pressure
study. See section 7.

## 3. RQ1/RQ2 — spill measurement

### 3.1 LLVM `-stats` counters ARE available (asserts-enabled build)

The system `llvm` package is a release build without assertions, so
`llc -stats` prints nothing. Rather than accept that limitation, an
asserts-enabled **LLVM 21.1.8** was built locally from the matching release
branch and `config/experiment.json` now points `toolchain.llc` at it:

```
toolchain.llc = /home/asus/llvm-build/bin/llc   # "Optimized build with assertions"
```

`clang` stays the system 21.1.8 (same major version); IR generation is not
affected by assertions, and the major-version check still passes.

Verified capability (`doctor`):

```
[PASS] llc:stats: -stats
[PASS] llc:stats_flag: -stats produces counters
```

**All 240 compile rows now carry real LLVM counters** (240/240
`stats_available=true`, 0 warnings).

#### What llc prints (verbatim, this build)

llc never prints the C++ identifier (`NumSpills`); it prints a description:

```
   3 regalloc              - Number of reloads inserted
  12 regalloc              - Number of rematerialized defs for spilling
   2 regalloc              - Number of spill slots allocated
  14 regalloc              - Number of spilled live ranges
   2 regalloc              - Number of spills inserted
```

`stats_parser` therefore matches **descriptions**, anchored so that
"Number of spilled live ranges" (a *range* count) can never be confused with
"Number of spills inserted" (an *operation* count).

#### Counters available per allocator

**Four allocators are measured**, not two. Greedy and Fast answer RQ2, while
Basic and PBQP are reference points that show whether Greedy is good *for a
greedy allocator* or good in absolute terms.

| Allocator | Selection | Spill counters | Notes |
|---|---|---|---|
| `greedy` | `-regalloc=greedy` | `NumSpills`, `NumReloads`, `NumSpillSlots`, `NumSpilledLiveRanges`, `NumRematerializedDefs`, `NumInterferencesEvicted` | the LLVM default; VirtRegMap/InlineSpiller |
| `fast` | `-regalloc=fast` | `NumStores`, `NumLoads`, `NumCoalesced` | single linear scan; **different counter semantics** |
| `basic` | `-regalloc=basic` | same names as Greedy | trivial allocator; VirtRegMap/InlineSpiller, so **directly comparable to Greedy** |
| `pbqp` | `-regalloc=pbqp` | same names as Greedy | PBQP solver; VirtRegMap/InlineSpiller, **directly comparable to Greedy** |

Because Basic and PBQP share Greedy's spilling machinery, their `*_num_spills`
counters are in the **same units** as Greedy's ? an unusual and useful property:
four allocators can be compared with one consistent spill metric on three of
them, and Fast stands apart with its own (documented) semantics.

#### Code-quality counters (allocator-independent)

| LLVM statistic | Column | Meaning |
|---|---|---|
| `Number of bytes used for stack in all functions` | `frame_size_bytes` | total stack frame bytes ? the physical cost of spilling |
| `Number of machine instrs printed` | `machine_instrs` | dynamic instruction-count proxy |
| `Total size of SHF_ALLOC text sections` | (already had `text_section_bytes` via `llvm-size`) | machine code size |

`frame_size_bytes` is the most intuitive quality metric available: it is the
actual memory a function needs at run time. Observed (seed 1):

| case | greedy | fast | basic | pbqp |
|---|---|---|---|---|
| arithmetic_low | 48 B | **200 B** | 48 B | 48 B |
| arithmetic_high | 224 B | **448 B** | 176 B | 176 B |

Fast needs **2.0?4.2? more stack** than the others at the same input, which is
the direct physical consequence of evicting per instruction.

#### Zero vs unknown ? the subtle part

`llc` **omits a Statistic line entirely when its value is 0**. A low-pressure
Greedy run prints no spill counters at all, yet it genuinely spilled nothing.
Recording that as "unknown" loses real information; recording every absence as 0
would be fabrication.

The resolution is a *witness* rule, implemented and unit-tested
(`stats_parser.infer_zeros_from_absence`):

| Condition | Result |
|---|---|
| Witness counters present (e.g. `Number of registers assigned`, `Number of interval joins performed`) **and** no spill counter printed | the allocator provably ran and never spilled -> **verified 0**, flagged `zero_inference_applied = true` |
| Any spill counter printed with a non-zero value, siblings missing | allocator did spill; missing siblings stay **unknown**, never 0 |
| No witness counters present | absence cannot be read as zero -> **unknown** |

Only **10 of 240** rows needed this inference (all `*_low` Greedy, i.e. the cases
that do not spill at all). Every inferred row carries
`zero_inference_applied`, `zero_inference_reason` and
`zero_inference_witnesses` so a reader can audit it.

#### Measured native counters (mean over 20 seeds)

| family | level | alloc | spills | reloads | slots | ranges | remat | evicted | stores | loads |
|---|---|---|---|---|---|---|---|---|---|---|
| arithmetic | low | greedy | 0.0 | 0.0 | 0.0 | 1.6 | 1.6 | 3.3 | ? | ? |
| arithmetic | medium | greedy | 3.9 | 3.1 | 3.5 | 28.1 | 24.7 | 17.6 | ? | ? |
| arithmetic | high | greedy | **43.3** | 37.1 | 25.6 | 78.4 | 48.7 | 82.0 | ? | ? |
| arithmetic | low | fast | ? | ? | ? | ? | ? | ? | 28.6 | 28.6 |
| arithmetic | medium | fast | ? | ? | ? | ? | ? | ? | 53.0 | 61.8 |
| arithmetic | high | fast | ? | ? | ? | ? | ? | ? | 88.5 | 121.0 |
| branch | low | greedy | 0.0 | 0.0 | 0.0 | 0.9 | 0.9 | 1.9 | ? | ? |
| branch | medium | greedy | 10.2 | 9.2 | 5.5 | 20.9 | 19.6 | 28.4 | ? | ? |
| branch | high | greedy | **64.8** | 54.5 | 26.1 | 59.6 | 35.5 | 76.8 | ? | ? |
| branch | low | fast | ? | ? | ? | ? | ? | ? | 34.9 | 41.6 |
| branch | medium | fast | ? | ? | ? | ? | ? | ? | 76.5 | 92.5 |
| branch | high | fast | ? | ? | ? | ? | ? | ? | 138.3 | 189.8 |

A dash means the counter does not exist for that allocator ? it is **not** zero.
`NumSpills` for Fast and `NumStores` for Greedy are structurally absent, which is
precisely why the two columns must never share one axis.

### 3.1b Cross-validation: is the MIR proxy a valid substitute?

Now that both measurements exist on the same builds, the proxy can be checked
instead of assumed (`validate_results.spill_metric_cross_validation`, Greedy rows
only ? Fast has no `NumSpills`):

| level | native spills | MIR stores | mean signed diff | max abs diff | exact matches |
|---|---|---|---|---|---|
| low | 0.00 | 0.00 | +0.00 | 0.00 | **10 / 10** |
| medium | 7.03 | 7.83 | +0.80 | 4.00 | 22 / 40 |
| high | 54.02 | 65.50 | **+11.47** | 43.00 | 12 / 40 |

Overall Pearson r = **0.983** (n = 90).

This is the empirical answer to "can we use the MIR proxy?":

* at low pressure it is **exact** (the proxy and the native counter agree in all
  10 cases), so the previous run's zero-spill conclusions remain valid;
* at medium pressure it over-estimates by 0.8 on average;
* at high pressure it over-estimates by 11.5 on average (up to 43), because
  folding, rematerialisation and slot coalescing mean one spilled operand does
  not map to one store instruction.

**Conclusion for the report:** use the native counters where they exist. Quote
the MIR proxy only as a cross-check, and state the +11.5 bias at high pressure
explicitly if it is used for anything.

### 3.2 The spill signal that *is* valid: post-RA MIR stack traffic

`llc -print-after=<allocator>` dumps MIR **after register allocation but before
Prologue/Epilogue Insertion**. In that window every spilling decision is the
allocator's, and LLVM annotates each access:

```
MOV64mr %stack.14, 1, $noreg, 0, $noreg, %528:gr64 :: (store (s64) into %stack.14)
$rax = MOV64rm %stack.1, 1, $noreg, 0, $noreg :: (load (s64) from %stack.1)
```

`src/compile_cases.py:analyze_post_ra_spills()` counts:

| Export column | Definition |
|---|---|
| `mir_spill_stores` | instructions with `%stack.N` and `(store ...)` |
| `mir_spill_loads` | instructions with `%stack.N` and `(load ...)` |
| `mir_spill_slots` | distinct `%stack.N` indices |
| `mir_spill_verified` | `true` only if MIR parsed **and** no `PUSH64`/`POP64`/`frame-setup` is present |
| `mir_spill_source` | `post-RA MIR (pre-PEI)` |

The prologue check matters: if PEI had already run, `%rsp` traffic would mix
callee-saved register saves and local-array accesses with allocator spills, and
the count would be meaningless. The check makes attribution *verifiable* rather
than assumed.

This is **not** the same quantity as `NumSpills` / `NumStores`. `NumSpills`
counts register operands the InlineSpiller rewrote; a single spill can produce a
store plus several reloads, and folding can remove the store entirely. Treat
`mir_spill_stores/loads/slots` as **allocator-generated stack traffic**, and say
so in any write-up.

### 3.3 Why Greedy and Fast must not share one "Spill Count" axis

| Allocator | Native counters | Emitting pass | Semantics |
|---|---|---|---|
| Greedy | `NumSpills`, `NumReloads`, `NumFoldableSpills` | `InlineSpiller` | operands rewritten into spill code / reloads inserted |
| Greedy | `NumSpillSlots` | `VirtRegMap` | stack slots assigned to spilled vregs |
| Fast | `NumStores`, `NumLoads`, `NumFolded` | `RegAllocFast` | evictions to a fixed slot / restores / folded operands |

`src/stats_parser.py` encodes this as `comparable_group`
(`greedy_inline_spiller`, `virtregmap`, `fast_regalloc`) and
`is_cross_comparable()` returns `False` across groups. The exporter hard-codes
`cross_allocator_spill_comparable = false` on **every** row, and
`validate_results.check_compile_rows()` fails the run if any row claims
otherwise.

The MIR-derived counts *are* structurally comparable (both are "instructions that
touch an allocator-created frame slot before PEI"), which is why they are the
numbers used for the RQ2 comparison. That comparability is a property of the
measurement, and it is documented here rather than assumed silently.

### 3.4 Measured spill traffic (real data, median over 3 seeds)

| family | level | allocator | stores | loads | slots | `.text` bytes | `.o` bytes |
|---|---|---|---|---|---|---|---|
| arithmetic | low | greedy | 0 | 0 | 0 | 360 | 1296 |
| arithmetic | low | fast | 29 | 29 | 18 | 669 | 1608 |
| arithmetic | medium | greedy | 4 | 5 | 4 | 983 | 1920 |
| arithmetic | medium | fast | 53 | 63 | 34 | 1425 | 2368 |
| arithmetic | high | greedy | 39 | 49 | 24 | 2083 | 3024 |
| arithmetic | high | fast | 84 | 114 | 49 | 2428 | 3368 |
| branch | low | greedy | 0 | 0 | 0 | 415 | 1344 |
| branch | low | fast | 34 | 41 | 16 | 762 | 1640 |
| branch | medium | greedy | 12 | 10 | 6 | 1047 | 1976 |
| branch | medium | fast | 74 | 90 | 31 | 1614 | 2552 |
| branch | high | greedy | 86 | 80 | 27 | 2307 | 3240 |
| branch | high | fast | 138 | 209 | 47 | 3125 | 4056 |

Two things B should check independently:

1. Greedy spills **zero** at low/medium pressure for `arithmetic_low` — the
   17 live vregs fit in 15 general-purpose registers because LLVM's greedy
   allocator also uses callee-saved registers and rematerialises constants.
2. Fast's store/load counts rise with pressure in both families, and its slot
   count always exceeds greedy's at the same pressure. This is the expected
   "Fast churns through registers one instruction at a time" behaviour.

---

## 4. Code size: two different numbers

| Column | Definition | Tool |
|---|---|---|
| `object_file_bytes` | size of the whole `.o` file: machine code **plus** ELF headers, symbols, relocations, `.eh_frame`, debug sections | file size |
| `text_section_bytes` | sum of `.text` and `.text*` section sizes only | `llvm-size -A` (falls back to GNU `size`) |

`llvm-size` is required for the second column. If it is absent the field is left
empty and `doctor` reports a warning — it is never faked. `object_file_bytes` is
dominated by metadata for small functions, so **`text_section_bytes` is the
number to use for code-quality comparisons**.

---

## 5. Compile cost

`llc_wall_ms` is the wall-clock duration of **one whole `llc` process**
(`src/toolchain.py:run()` measures around `subprocess.run`), repeated
`codegen.llc_timing_trials` times (five in the main experiment). All samples are kept in
`llc_wall_ms_samples` and the median in `llc_wall_ms_median`; the first sample is
also in `llc_wall_ms` for contract compatibility.

It includes process start-up, IR parsing, verification, all codegen passes and
object writing. It is **not** register-allocation pass time.

### 5.1 Fixed process cost is measured and exported

`llc_wall_ms` contains an irreducible per-invocation cost (process creation, ELF
loading, static initialisation, target registration). It was measured directly by
running `llc -O=0` on a two-instruction module 15 times
(`tc.measure_llc_baseline`):

| | ms |
|---|---|
| median | ~11 |
| min | ~9.5 |
| max | ~16 |

Those numbers are exported as:

| Column / key | Meaning |
|---|---|
| `llc_process_baseline_ms` | median fixed cost, repeated on every compile row |
| `llc_wall_net_ms` | `median(llc_wall_ms_samples) ? baseline`; **NULL** if negative |
| `environment.json ? llc_process_baseline` | full sample list plus the command used |

A negative net value is reported as NULL rather than clamped to zero, because it
means the measurement was dominated by start-up noise. With ~11 ms fixed cost and
20?30 ms totals, roughly 40?55 % of the raw number is overhead ? which is exactly
why differences below a few ms must not be interpreted.

### 5.2 RA pass time IS exported (`ra_pass_ms`)

Process overhead swamps the whole-process number, so the allocator itself is
timed separately with `llc --time-passes`, which prints a per-pass wall-clock
table:

```
---User Time---   --System Time--   --User+System--   ---Wall Time---  --- Name ---
 0.0004 (  6.5%)   0.0017 ( 42.2%)   0.0021 ( 20.9%)   0.0021 ( 21.0%)  Greedy Register Allocator
```

`stats_parser.parse_time_passes()` extracts the right-most (wall) column for the
row named `Greedy Register Allocator` / `Fast Register Allocator`.

| Column | Meaning |
|---|---|
| `ra_pass_ms` | median of the five allocator-pass wall times per main-run build |
| `ra_pass_ms_samples` | the five raw readings for that build in measurement order |
| `ra_percent_of_total` | exported maximum of the per-reading pass shares |
| `llc_total_timepasses_ms` | exported maximum of the whole timing-table totals |

The configuration sets the main-run repeat count to five. Each allocator,
workload and pressure group is summarized by the median of its 20 build medians.
For the archived main run, the per-build medians were recomputed offline from
the saved samples. Pass shares and whole-process timings are separate measures.

1. The timing output has **0.1 ms** resolution. A displayed `0.0 ms` represents
   a reading below that resolution, and is retained in the group summary.
2. If requested readings are incomplete, the build median is unavailable and
   any successful samples are kept. A pass missing from a timing table yields
   `None`.

### 5.3 Measured result (20 seeds)

| Workload | Pressure | Greedy (ms) | Fast (ms) | Basic (ms) | PBQP (ms) |
|---|---|---|---|---|---|
| Arithmetic | low | 0.2 | 0.1 | 0.1 | 0.4 |
| Arithmetic | medium | 1.2 | 0.1 | 0.4 | 1.5 |
| Arithmetic | high | 2.1 | 0.1 | 0.4 | 1.8 |
| Branch | low | 0.1 | <0.1 | 0.1 | 0.2 |
| Branch | medium | 0.7 | 0.1 | 0.2 | 0.75 |
| Branch | high | 2.2 | 0.1 | 0.5 | 1.8 |

In the low-pressure groups, 29 build medians are below 0.1 ms (22 Fast and seven
Basic). The validation report computes ratios from group medians whenever both
are at or above the reporting resolution. A group median at the resolution
supports only a coarse ratio.

Earlier whole-process pilot measurements (median of 3 llc runs × 3 seeds):

| family | level | greedy ms | fast ms |
|---|---|---|---|
| arithmetic | low | 20.42 | 22.90 |
| arithmetic | medium | 21.38 | 24.12 |
| arithmetic | high | 26.55 | 26.34 |
| branch | low | 20.48 | 29.20 |
| branch | medium | 24.56 | 26.50 |
| branch | high | 27.66 | 31.64 |

Fast is slower to compile in 5 of 6 cells, which matches its design: it is
linear in instructions and does much more memory traffic per instruction.

---

## 6. Runtime measurement

* Clock: `CLOCK_MONOTONIC_RAW` when available (confirmed by the harness's own
  `"clock"` field in every calibration line), else `CLOCK_MONOTONIC`.
* The harness is a **separate translation unit** from the kernel and LTO is never
  enabled, so the kernel cannot be inlined into the loop or deleted.
* The harness calibrates `calls` per sample in two rounds so a sample lasts
  ≈ `target_sample_ns` (80 ms); the calibrated value is printed in every run's
  raw log. Process start-up and warm-up are outside every sample.
* Each trial is a **separate process invocation**, and greedy/fast order is
  randomised per trial by `bench_runner.interleaved_order()`; `order_index`
  records the realised sequence so drift can be audited.
* Correctness: one dedicated untimed call produces `checksum` for every sample.
  An earlier version XOR-accumulated per-call results and reported `0`
  whenever the number of calls was even — a real bug that the reference-check
  caught. The current value is compared against a **reference binary** built from
  the same object (harness compiled with `-DCS323_EMIT_REF`), so a mismatch means
  the two allocator builds disagree with each other *and* with the reference.

Every runtime row of the recorded run is `valid=true` with
`checksum_matches_reference=true`, and both allocators produce identical
checksums in every case.

### 6.1 Separating effect from noise

A ratio like `fast/greedy = 1.004` is meaningless on its own. `run_summary.json`
therefore contains `runtime_statistics`, produced by
`bench_runner.bootstrap_ci()` and `bench_runner.paired_ratio_test()`:

* per (case, allocator): median `ns_per_call` with a **95 % percentile bootstrap
  interval** (2000 resamples, fixed seed ? reproducible);
* per case: the **paired fast/greedy ratio** with its own bootstrap interval and
  an explicit `includes_one` flag.

| Field | Interpretation |
|---|---|
| `includes_one: true` | the 95 % interval covers 1.0 ? **no detectable difference**; report it as such |
| `includes_one: false` | the difference is outside the interval at this sample size |

`run_summary.json ? runtime_statistics.cases_indistinguishable_from_noise`
lists the cases that must not be described as a speed-up or slow-down.

### 6.2 Measured runtime (20 seeds, 10 trials each, 95 % bootstrap)

| family | level | fast/greedy (median) | pooled 95 % CI | seeds separable | verdict |
|---|---|---|---|---|---|
| arithmetic | low | 1.000 | [0.934, 1.057] | 3 / 20 | noise |
| arithmetic | medium | 1.017 | [0.967, 1.090] | 2 / 20 | noise |
| arithmetic | high | 1.021 | [0.948, 1.076] | 6 / 20 | noise |
| branch | low | **2.513** | [2.360, 2.696] | **20 / 20** | real |
| branch | medium | **1.558** | [1.474, 1.720] | **20 / 20** | real |
| branch | high | **1.197** | [1.100, 1.276] | **17 / 20** | real |

Fast is measurably slower only on the branch family. Its disadvantage is largest
on `branch/low`, where greedy needs **zero** spills while fast emits ~35 stores
and ~42 loads, and shrinks as pressure rises because greedy starts spilling too.

On arithmetic the ratio is statistically indistinguishable from 1.0 at every
level, even though fast spills more (28.6 -> 88.5 stores vs 0 -> 44.1). The
plausible explanation is that the long dependency chain is latency-bound, so the
extra stack traffic fills otherwise idle issue slots. **That is a hypothesis, not
a result** - confirm it against
`data/raw/runs/<id>/cases/arithmetic_*/fast/*_post_ra.mir` before putting a causal
claim in the report.

---

## 6.3 RQ3 ? spill traffic vs runtime (auto-computed)

`validate_results.spill_runtime_association()` correlates each group's verified
MIR stack traffic (stores + loads) with its median `ns_per_call`. It is computed
**within one allocator**, because pooling greedy and fast would confound the
allocator with the spill count.

| allocator | n groups | Pearson r | reading |
|---|---|---|---|
| greedy | 120 | 0.893 | strong positive |
| fast | 120 | 0.948 | strong positive |

More allocator-generated stack traffic accompanies slower execution, and the
association is stronger for Fast, which matches its per-instruction eviction
design being on the critical path.

This is an **association, not a mechanism**. Two things must not be claimed from
it without the MIR walkthrough:

1. that the stack traffic *causes* the slowdown - a case with more live values is
   also intrinsically more work;
2. that the arithmetic 1.0? ratio means spilling is free - both allocators move
   along nearly the same latency-bound curve there, so the *difference* is
   swamped even though the absolute level correlates.

---

## 7. Reproducibility guarantees

* Same `.ll` for both allocators: one `clang -O2 -S -emit-llvm` per case, SHA-256
  recorded in `manifest.csv` and compared per-case across allocators by
  `validate_results.check_compile_rows()`. All 18 cases share one hash.
* Fixed flags: `-O2 -S -emit-llvm -fno-vectorize -fno-slp-vectorize
  -fno-unroll-loops` for IR generation; `llc -O=2 -regalloc=<a> -filetype=obj`
  for code generation. No `-mcpu`/`-mattr` override is passed, so the target is
  llc's default for the host triple; the triple and CPU string are recorded in
  every compile row and in `environment.json`.
* Deterministic generator: `sha256(f"{family}:{seed}:{j}")` derives every
  constant *and* each accumulator's dependency target, so `source_sha256`
  identifies the exact source.
* **Seeds vary structure, not just numbers.** Each accumulator folds in a
  seed-derived partner (`dep` in `generator._derived`), so the dependency graph
  and therefore the latency chain differ between seeds while the number of
  simultaneously live values stays fixed. This is what makes 20 seeds genuine
  replicates for the runtime comparison instead of 20 copies of one kernel.
* No LTO anywhere; kernel and harness are always separate objects.
* Tool versions, absolute paths, OS, kernel, CPU model and the full config
  snapshot are in `environment.json`; the git commit is recorded when available.

---

## 8. Known limitations / risks

Status of every risk raised in the first review. "Resolved" means the risk is
addressed **in code and in the exported data**; "open" means it is a genuine
property of this machine or method that a reader must keep in mind.

### 8.1 Resolved in this revision

| # | Risk (was) | Resolution |
|---|---|---|
| 1 | Sample size too small (3 seeds) | **20 seeds** per family/level -> 120 cases, 240 build configurations, 2400 runtime trials. `config/experiment.json -> matrix.seeds` |
| 1b | LLVM native spill counters unavailable | **Resolved for real:** asserts-enabled LLVM 21.1.8 built locally; `toolchain.llc` points at it. **240/240 rows** now carry native `NumSpills`/`NumReloads`/`NumStores`/`NumLoads`. ?3.1 |
| 1c | MIR proxy was used unvalidated | Both measurements now exist, so the proxy is **cross-validated**: exact at low pressure (10/10), +0.80 at medium, **+11.47 at high**, overall r = 0.983. ?3.1b |
| 2 | `llc_wall_ms` contained process start-up cost | Fixed cost measured on a 2-instruction module (15 samples) and exported as `llc_process_baseline_ms`; `llc_wall_net_ms` is the baseline-subtracted median (NULL if negative). ?5.1 |
| 3 | "1.00?1.05? is noise" was a hand-wave | 95 % bootstrap CIs for every median, plus a **paired fast/greedy ratio test** with an `includes_one` flag. `run_summary.json ? runtime_statistics`. ?6.1 |
| 4 | Target CPU not pinned | `-mtriple=x86_64-pc-linux-gnu -mcpu=x86-64` applied to **every** llc invocation (`cc.target_flags`), and `--target=` for clang IR generation. Host CPU removed as a free variable. |
| 5 | Constants hoisted into registers inflated pressure | `MOV64ri`/`MOV32ri`-only vregs are detected and excluded from liveness (`pressure_check.constant_materialised_vregs`), re-applied after each use-merge. Both figures exported. ?2 |
| 6 | MIR defs prefixed by `renamable`/`undef`/`killed` were missed | `_REG_DEF_RE` now accepts all MIR def modifiers. This was a **real bug**: defs were invisible, so vregs looked permanently live and pressure was overstated (47 vs the correct 28). |
| 7 | LLVM `-stats` unavailable ? no path forward | `scripts/install_assert_llvm.sh` builds an assert-enabled LLVM from the matching release branch, verifies `-stats` works, and documents the two config keys to set. **No project code change needed.** ?3.1. The reason is also exported per run (`environment.json ? llvm_stats_capability`, including the verbatim probe output) so nobody has to re-run doctor to confirm it. |
| 8 | Whole-process compile time could not resolve the allocator | `llc --time-passes` provides the samples for `ra_pass_ms`. Section 5.3 reports the median of the 20 build medians per group. |

### 8.1b Optional extras that were added

| # | Addition | Value for the report |
|---|---|---|
| 9 | **Two extra allocators** (`basic`, `pbqp`) | In high-pressure Branch, Basic and Greedy have median pass times of 0.5 and 2.2 ms, respectively. Their relative costs depend on the code-quality metric. |
| 10 | **`frame_size_bytes`** (PEI statistic) | The physical cost of spilling, in bytes. Fast needs 1.9?4.1? the stack of everyone else at the same pressure. |
| 11 | **`machine_instrs`** | Instruction-count proxy, independent of counter semantics. |
| 12 | **`chart_data.json`** | Plot-ready aggregates with `n`/`sd`/CI so charts cannot hide uncertainty. |

### 8.2 Still open ? inherent to the method or the machine

| # | Limitation | Impact / mitigation |
|---|---|---|
| A | ~~LLVM statistics unavailable~~ | **Closed.** Asserts build is configured; 240/240 rows have native counters and validation reports 0 warnings. |
| B | The MIR proxy counts stack traffic, not spill events | Now **quantified** instead of assumed: +0.00 at low, +0.80 at medium, +11.47 at high pressure (r = 0.983). Native counters are the primary metric; the proxy is a documented cross-check. ?3.1b |
| C | `measured_pressure` is a vreg-liveness peak, not weighted by register width | x86 aliasing is merged via `_CLASS_FAMILY`; a per-class breakdown remains in `detail.live_peak_by_class` for anyone who needs the finer view. |
| D | Runtime is single-machine and not frequency-locked | Bootstrap CIs make noise explicit, and `cases_indistinguishable_from_noise` names the cases where no effect can be claimed. 1.00?1.05? ratios are expected to land there. |
| E | Peak pressure is dominated by the pressure of the *whole function*, so low-pressure cases still show some spills under Fast | Fast evicts per instruction rather than globally; this is a property of the allocator being studied, not a measurement error. |
| F | `branch` family has data-dependent control flow | Register pressure therefore varies with the input distribution. Inputs are fixed per case (same seed for both allocators), so the comparison is valid, but the absolute pressure is input-dependent. |

### 8.3 Remaining honest caveats for the write-up

1. **`arithmetic/high` runtime differences are within noise.** Do not claim a
   speed difference; check `cases_indistinguishable_from_noise` first.
2. **`branch/low` 2.5? gap is inside MIR-based explanation range**, but the
   causal claim ("spill traffic on the dependency chain") is still a hypothesis
   until someone walks `fast/*_post_ra.mir` for that case.
3. **Cross-allocator spill counts are a proxy comparison.** It is legitimate
   because both sides measure the same thing (pre-PEI `%stack.N` accesses), but
   it is not the LLVM statistics comparison B may want.
4. **Compile time is a whole-process measurement.** Use `llc_wall_net_ms` and
   treat sub-millisecond differences as noise.

## 9. Sources consulted

Local evidence takes precedence; these links were used to confirm the meaning of
flags and counters, and they are the citations B should re-check.

| Topic | Source |
|---|---|
| `llc` flags (`-regalloc`, `-stats`, `-time-passes`, `-filetype`) | https://llvm.org/docs/CommandGuide/llc.html |
| Code generator overview, register allocation passes | https://llvm.org/docs/CodeGenerator.html |
| MIR format, `-stop-before` / `-stop-after` | https://llvm.org/docs/MIRLangRef.html |
| Clang → LLVM IR | https://llvm.org/docs/GettingStarted.html |
| LLVM source | https://github.com/llvm/llvm-project |
| Greedy allocator | https://github.com/llvm/llvm-project/blob/main/llvm/lib/CodeGen/RegAllocGreedy.cpp |
| Fast allocator (`NumStores`/`NumLoads`/`NumFolded`) | https://github.com/llvm/llvm-project/blob/main/llvm/lib/CodeGen/RegAllocFast.cpp |
| InlineSpiller (`NumSpills`/`NumReloads`/`NumFoldableSpills`) | https://github.com/llvm/llvm-project/blob/main/llvm/lib/CodeGen/InlineSpiller.cpp |
| VirtRegMap (`NumSpillSlots`) | https://github.com/llvm/llvm-project/blob/main/llvm/lib/CodeGen/VirtRegMap.cpp |
| Greedy design background | https://blog.llvm.org/2011/09/greedy-register-allocation-in-llvm-30.html |
| A Detailed Analysis of LLVM's Register Allocators (SCCC 2012) | https://www.computer.org/csdl/proceedings-article/sccc/2012/2937a190/12OmNwvVrGq |

`-stats` being asserts-only is visible in `llc --help-hidden` output captured on
this machine (`--stats  - Enable statistics output from program (available with
Asserts)`), which is stronger evidence than any external page.

---

## 10. Additions in the four-allocator revision

### 10.1 Two extra allocators (`basic`, `pbqp`)

`basic` and `pbqp` are now measured alongside `greedy`/`fast`. Both run through
the same VirtRegMap + InlineSpiller machinery as Greedy, so their `NumSpills`,
`NumReloads` and `NumSpillSlots` are in **identical units** - a rare property that
lets three allocators be compared on one spill axis.

| family | level | greedy | fast\* | basic | pbqp |
|---|---|---|---|---|---|
| arithmetic | high | 43.3 | 88.5 | 40.2 | **37.6** |
| branch | high | 64.8 | 138.3 | 47.2 | **37.0** |

\Note: Fast's number is `NumStores`, not `NumSpills` - shown for context only.

Section 5.3 reports the four allocator-pass medians. In high-pressure Branch,
Basic has a shorter pass time than Greedy and fewer native spill events.
The report also evaluates static MIR stores and text size, which capture
different aspects of the generated code.

### 10.2 `frame_size_bytes` and `machine_instrs`

Two allocator-independent code-quality counters, extracted from PEI and AsmPrinter
statistics. `frame_size_bytes` is the most defensible cross-allocator metric in the
whole export because it does not depend on any allocator-specific counter
semantics: it is simply how much stack the function needs.

| case | greedy | fast | basic | pbqp |
|---|---|---|---|---|
| arithmetic_low | 48 B | **185 B** | 48 B | 48 B |
| arithmetic_high | 230 B | **436 B** | 171 B | 172 B |

Fast needs 1.9-4.1x the stack of the others at the same pressure.

### 10.3 Cycle counter (`cycles_per_call`)

`rdtsc` is used as a second clock alongside `CLOCK_MONOTONIC_RAW`. On this machine
the TSC is invariant: measured at 2.880 GHz with **0.00 % drift** across five
200 ms samples, so cycle counts are directly comparable between allocators.

This is **not** a hardware performance counter. It measures elapsed cycles, not
instructions retired, cache misses or branch misses. Those still require `perf`
with `perf_event_paranoid <= 1` (or root), which is not available here
(`perf` is not installed and the sysctl is 2). The exported columns are
`cycles`, `cycles_per_call`, plus median and 95 % CI in
`run_summary.json -> runtime_statistics.per_group`.

### 10.4 Register-file ablation (`--mode ablation`)

A separate experiment, **never merged into the main matrix** because the target
triple differs. The same IR is code-generated for x86-64 (16 GPRs) and i386
(8 GPRs); everything else is held constant.

| level | x86_64 spills | i386 spills | ratio | x86_64 frame | i386 frame |
|---|---|---|---|---|---|
| low | 0.0 | **19.2** | baseline is 0 | 48 B | 54 B |
| medium | 4.6 | **64.6** | **14.1x** | 78 B | 141 B |
| high | 43.0 | **130.8** | **3.0x** | 230 B | 262 B |

This is a **causal** demonstration of "smaller register file -> more spilling",
not a correlation: the only variable is the number of general-purpose registers.

**Known confounder:** moving to i386 also changes the ABI, calling convention and
pointer width. The conclusion must therefore be stated as "reducing the register
file and the surrounding 32-bit target increases spilling", not as an isolated
register-count effect.

### 10.5 `chart_data.json`

Pre-aggregated plot-ready series, regenerated on every `full` run: 24 compile
series x 10 metrics plus 480 runtime series, each carrying `n`, `mean`, `median`,
`sd`, `min`, `max` and (for runtime) a 95 % bootstrap CI. The `ra_pass_ms`
series summarizes per-build medians. Its group `median` is the pass-time
estimate used in the report. The file states the
plotting rules itself so a chart cannot silently average across incomparable
metrics.

### 10.6 What `perf` would add (not available here)

| Would provide | Why it is blocked |
|---|---|
| instructions retired, IPC | `perf` not installed (needs `sudo apt-get install linux-tools-generic`) |
| cache / branch misses | `perf_event_paranoid = 2` blocks unprivileged PMU access |

Without those, the explanation for "Fast spills 2x more but runs equally fast on
`arithmetic`" remains a **hypothesis** (latency-bound dependency chain) rather
than a measured result. `cycles_per_call` narrows the gap but cannot distinguish
"fewer instructions" from "better ILP".
