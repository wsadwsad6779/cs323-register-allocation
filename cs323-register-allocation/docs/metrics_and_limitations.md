# Metrics, Provenance and Limitations

Every number in `data/exports/` is traceable to a tool invocation and a parsing
rule stated here. Read this before quoting a value or drawing a chart.

Recorded run: `full_20261123T175725`, WSL2 Ubuntu 26.04.1 (kernel
6.18.58.1-microsoft-standard-WSL2), Intel Core Ultra 7 255HX, x86_64.

| Tool | Path | Build |
|---|---|---|
| clang | `/usr/bin/clang` | Ubuntu clang 21.1.8, release |
| llc | `/home/asus/llvm-build/bin/llc` | LLVM 21.1.8, optimized with assertions |
| llvm-size | `/usr/bin/llvm-size` | LLVM 21.1.8 |
| python3 | `/usr/bin/python3` | 3.14.4 |

The two LLVM tools are deliberately different builds. `clang` only produces IR, so
assertions add nothing; `llc -stats` exists **only** with assertions enabled, and
every native spill counter depends on it. Both are 21.1.8, so the major-version
check in `doctor` passes. The authoritative record is the run itself:
`data/exports/latest/environment.json → tools.llc.version` must contain
`"Optimized build with assertions."` and `toolchain_probe.json →
supports_stats_flag` must be `true`; if this page disagrees with those files, the
JSON is right.

---

## 1. Three metric families — never mix them

| Family | Source | Unit | Not to be read as |
|---|---|---|---|
| Machine-level pressure | backward liveness over pre-RA MIR | simultaneously live virtual registers | number of C variables; spill count |
| Spill traffic | LLVM `-stats` counters, and post-RA MIR `%stack.N` accesses | events / instructions | runtime cycle count; the other allocator's counter |
| Wall clock | monotonic clock around a process or a timed batch | ms (compile), ns/call (run) | RA pass time (`llc_wall_ms` is whole-process) |

Column-level types and units are in [contracts/schema.md](../contracts/schema.md).

---

## 2. RQ1 — register pressure

`target_pressure` (`level_pressure = {low: 4, medium: 12, high: 24}`) is a
**generator parameter**: the number of accumulator values the kernel keeps live
across the loop back edge. It is exported as `target_pressure` and never placed in
`measured_pressure`.

`src/pressure_check.py` computes the measured value:

1. **MIR extraction** with `llc -print-before=<pass>`.
2. **Parse** the machine function `kernel`: basic blocks, instructions,
   `successors:` edges and virtual-register operands (`%N:class`).
3. **Canonicalise**: `%446.sub_32bit` and `%446` are one vreg; x86 classes
   `gr8/gr16/gr32/gr64` (and the `_nosp`/`_nop`/`_with_sub_8bit` variants) share
   one physical file and are merged into one pressure set.
4. **Backward live-variable dataflow** over the MIR CFG:
   `live_out[b] = ∪ live_in[succ]`, `live_in[b] = use[b] ∪ (live_out[b] − def[b])`,
   iterated to a fixed point (≤ 500 rounds).
5. **Constant exclusion.** LLVM hoists loop-invariant immediates into registers
   with `MOV64ri`/`MOV32ri`. A vreg counts as a constant only if *every*
   definition is immediate materialisation; such vregs are removed from the live
   sets and re-removed after each use-merge. Without this the ladder would measure
   constant materialisation and roughly double. Both values are kept:
   `measured_pressure` (excluded) and `detail.pressure_including_constants`.
6. **Per-block reverse walk** from `live_out`, tracking the maximum number of live
   vregs per register class.

`measured_pressure` is the peak of the dominant class with constants excluded;
`pressure_method = mir_liveness`, `pressure_verified = true` only for this method.
Weaker levels exist but never claim verification: `vreg_count` (distinct vreg
names, a lower bound, `pressure_verified = false`) and `none` (no MIR obtained,
`measured_pressure` empty).

### 2.1 `-stop-before` does not produce MIR on this toolchain

On LLVM 21.1.8 the stop-* IR pass names shadow the machine pass names:
`llc -stop-before=greedy` (and `regallocfast`, `virtregrewriter`,
`prologepilog`, `machine-scheduler`) emits **LLVM IR**:

```
$ llc -O=2 -stop-after=greedy -o - case.ll | head -2
--- |
  ; ModuleID = 'case.ll'
```

`-print-before=<pass>` / `-print-after=<pass>` do emit machine IR on stderr.
`toolchain_probe.json` records the probe, and `probe_llc()` only sets
`supports_print_mir` after observing `# Machine code for function` in the output.

### 2.2 Measured pressure ladder (20 seeds)

| family | level | target | measured mean ± sd | incl. constants (seed 1) | constant vregs |
|---|---|---|---|---|---|
| arithmetic | low | 4 | 8.0 ± 0.00 | 17 | 11 |
| arithmetic | medium | 12 | 16.0 ± 0.00 | 32 | 17 |
| arithmetic | high | 24 | 28.0 ± 0.00 | 47 | 22 |
| branch | low | 4 | 7.55 ± 0.69 | 11 | 5 |
| branch | medium | 12 | 15.0 ± 0.00 | 27 | 13 |
| branch | high | 24 | 27.0 ± 0.00 | 44 | 18 |

The ladder sits at roughly `target_pressure + 3..4`; the extra values are
loop/index temporaries. Pressure is a **controlled variable**: 20 seeds vary the
constants *and* the dependency wiring (each accumulator folds in a seed-derived
partner), so replicates differ in schedule and latency while the live-value count
stays fixed.

---

## 3. Spill measurement

### 3.1 Native LLVM counters

`llc` prints a description, never the C++ identifier:

```
   3 regalloc              - Number of reloads inserted
  12 regalloc              - Number of rematerialized defs for spilling
   2 regalloc              - Number of spill slots allocated
  14 regalloc              - Number of spilled live ranges
   2 regalloc              - Number of spills inserted
```

`stats_parser` therefore matches descriptions, anchored so that "Number of
spilled live ranges" (a range count) can never be confused with "Number of spills
inserted" (an operation count).

| Allocator | Selection | Counters | Comparable with |
|---|---|---|---|
| `greedy` | `-regalloc=greedy` | `NumSpills`, `NumReloads`, `NumSpillSlots`, `NumSpilledLRs`, `NumRemat`, `NumInterferencesEvicted` | basic, pbqp |
| `basic` | `-regalloc=basic` | same names as greedy | greedy, pbqp |
| `pbqp` | `-regalloc=pbqp` | same names as greedy | greedy, basic |
| `fast` | `-regalloc=fast` | `NumStores`, `NumLoads`, `NumCoalesced` | **itself only** |

Greedy, Basic and PBQP all run through VirtRegMap + InlineSpiller, so their
counters share units. Fast evicts per instruction; its `NumStores` is a different
event and must never share a spill axis with the other three.

#### Zero versus unknown

`llc` omits a `Statistic` line entirely when the value is 0. A low-pressure Greedy
run prints no spill counters at all, yet it genuinely spilled nothing. The rule
implemented in `stats_parser.infer_zeros_from_absence`:

| Condition | Result |
|---|---|
| Witness counters present (`Number of registers assigned`, `Number of interval joins performed`) **and** no spill counter printed | allocator provably ran and never spilled → **verified 0**, flagged `zero_inference_applied = true` |
| Any spill counter non-zero but siblings missing | allocator did spill; missing siblings stay **unknown** |
| No witness counters | absence cannot be read as zero → **unknown** |

120 of 480 rows use this inference (greedy/basic/pbqp at low pressure), each with
`zero_inference_reason` and `zero_inference_witnesses` for audit.

#### Measured native counters (mean over 20 seeds)

| family | level | alloc | spills | reloads | slots | ranges | remat | evicted | stores | loads |
|---|---|---|---|---|---|---|---|---|---|---|
| arithmetic | low | greedy | 0.0 | 0.0 | 0.0 | 1.6 | 1.6 | 3.3 | – | – |
| arithmetic | medium | greedy | 3.9 | 3.1 | 3.5 | 28.1 | 24.7 | 17.6 | – | – |
| arithmetic | high | greedy | **43.3** | 37.1 | 25.6 | 78.4 | 48.7 | 82.0 | – | – |
| arithmetic | low | fast | – | – | – | – | – | – | 28.6 | 28.6 |
| arithmetic | medium | fast | – | – | – | – | – | – | 53.0 | 61.8 |
| arithmetic | high | fast | – | – | – | – | – | – | 88.5 | 121.0 |
| branch | low | greedy | 0.0 | 0.0 | 0.0 | 0.9 | 0.9 | 1.9 | – | – |
| branch | medium | greedy | 10.2 | 9.2 | 5.5 | 20.9 | 19.6 | 28.4 | – | – |
| branch | high | greedy | **64.8** | 54.5 | 26.1 | 59.6 | 35.5 | 76.8 | – | – |
| branch | low | fast | – | – | – | – | – | – | 34.9 | 41.6 |
| branch | medium | fast | – | – | – | – | – | – | 76.5 | 92.5 |
| branch | high | fast | – | – | – | – | – | – | 138.3 | 189.8 |

A dash means the counter does not exist for that allocator; it is **not** zero.

### 3.2 Post-RA MIR stack traffic (cross-allocator comparable)

`llc -print-after=<allocator>` dumps MIR **after register allocation and before
Prologue/Epilogue Insertion**. In that window every spilling decision belongs to
the allocator, and each access is annotated:

```
MOV64mr %stack.14, 1, $noreg, 0, $noreg, %528:gr64 :: (store (s64) into %stack.14)
$rax = MOV64rm %stack.1, 1, $noreg, 0, $noreg :: (load (s64) from %stack.1)
```

| Column | Definition |
|---|---|
| `mir_spill_stores` | instructions with `%stack.N` and `(store ...)` |
| `mir_spill_loads` | instructions with `%stack.N` and `(load ...)` |
| `mir_spill_slots` | distinct `%stack.N` indices |
| `mir_spill_verified` | `true` only if MIR was parsed **and** no `PUSH64`/`POP64`/`frame-setup` marker is present |
| `mir_spill_source` | `post-RA MIR (pre-PEI)` |

The prologue check matters: after PEI, `%rsp` traffic would mix callee-saved saves
and local-array accesses with allocator spills. PBQP has no post-RA MIR in this
export, so its 120 rows carry `mir_spill_verified = false` and empty
`mir_spill_*`; greedy, fast and basic all have 120 verified rows.

This is **not** `NumSpills` / `NumStores`: one spilled operand can produce a store
plus several reloads, and folding can remove the store. Treat it as
**allocator-generated stack traffic**.

### 3.3 Cross-validation of the MIR proxy

Greedy rows only (Fast has no `NumSpills`):

| level | native spills | MIR stores | mean signed diff | max abs diff | exact matches |
|---|---|---|---|---|---|
| low | 0.00 | 0.00 | +0.00 | 0.00 | **40 / 40** |
| medium | 7.03 | 7.83 | +0.80 | 4.00 | 22 / 40 |
| high | 54.02 | 65.50 | **+11.47** | 43.00 | 12 / 40 |

Pearson r = **0.986** (n = 120). The proxy is exact at low pressure and
over-estimates at high pressure, because folding, rematerialisation and slot
coalescing break the one-spill-one-store correspondence. **Use the native
counters as the primary metric and the proxy only as a cross-check**, stating the
high-pressure bias whenever it is quoted.

### 3.4 Code-quality counters (allocator independent)

| Column | Source | Meaning |
|---|---|---|
| `frame_size_bytes` | PEI statistic | total stack frame bytes — the physical cost of spilling |
| `machine_instrs` | AsmPrinter statistic | **static** count of emitted machine instructions (not retired instructions) |
| `text_section_bytes` | `llvm-size -A` | `.text`/`.text*` size; the code-size metric to use |
| `object_file_bytes` | file size | whole `.o` including ELF headers, symbols and relocations; dominated by metadata for small functions |

---

## 4. Compile cost

`llc_wall_ms` is the wall-clock duration of **one whole `llc` process**, repeated
`codegen.llc_timing_trials` times (five). All samples are kept in
`llc_wall_ms_samples`, the median in `llc_wall_ms_median`, and the first sample in
`llc_wall_ms` for contract compatibility. It includes process start-up, IR
parsing, verification, all codegen passes and object writing — it is **not** RA
pass time.

### 4.1 Fixed process cost

Measured by running `llc -O=0` on a two-instruction module 15 times:

| | ms |
|---|---|
| median | 14.23 |
| min | 11.30 |
| max | 16.11 |

Exported as `llc_process_baseline_ms` (repeated on every row) and used to compute
`llc_wall_net_ms = median(llc_wall_ms_samples) − baseline`, **NULL** when negative
rather than clamped, because a negative value means start-up noise dominated.
For the 480 builds the raw wall median is 31.5 ms and the net median 17.3 ms, so
roughly half of the raw number is fixed overhead; differences below a few ms are
not interpretable.

### 4.2 `ra_pass_ms`

`llc --time-passes` prints a per-pass wall-clock table:

```
---User Time---   --System Time--   --User+System--   ---Wall Time---  --- Name ---
 0.0004 (  6.5%)   0.0017 ( 42.2%)   0.0021 ( 20.9%)   0.0021 ( 21.0%)  Greedy Register Allocator
```

`stats_parser.parse_time_passes()` takes the right-most (wall) column for
`Greedy Register Allocator` / `Fast Register Allocator` / `Basic Register
Allocator` / `PBQP Register Allocator`.

| Column | Meaning |
|---|---|
| `ra_pass_ms` | median of the five allocator-pass wall times for that build |
| `ra_pass_ms_samples` | the five raw readings in measurement order |
| `ra_percent_of_total` | exported maximum of the per-reading pass shares |
| `llc_total_timepasses_ms` | exported maximum of the whole timing-table totals |

Group comparisons use the median of the 20 build medians. The timer has **0.1 ms**
resolution: a displayed `0.0` is below resolution and must be reported as such,
not as "no work". In the main run 29 build medians are below 0.1 ms (22 Fast,
7 Basic).

### 4.3 Measured RA pass time (group medians, 20 seeds)

| Workload | Pressure | Greedy | Fast | Basic | PBQP |
|---|---|---|---|---|---|
| Arithmetic | low | 0.2 | 0.1 | 0.1 | 0.4 |
| Arithmetic | medium | 1.2 | 0.1 | 0.4 | 1.5 |
| Arithmetic | high | 2.1 | 0.1 | 0.4 | 1.8 |
| Branch | low | 0.1 | <0.1 | 0.1 | 0.2 |
| Branch | medium | 0.7 | 0.1 | 0.2 | 0.75 |
| Branch | high | 2.2 | 0.1 | 0.5 | 1.8 |

Ratios are computed from group medians whenever both are at or above the reporting
resolution; a median at the resolution supports only a coarse ratio.

---

## 5. Runtime measurement

* Clock: `CLOCK_MONOTONIC_RAW` (confirmed by the harness's own `"clock"` field),
  plus `rdtsc` cycle counts. On the reference machine the TSC is invariant
  (2.880 GHz, 0.00 % drift over 200 ms), so `cycles_per_call` is comparable across
  allocators; this is not a hardware performance counter.
* The harness is a **separate translation unit** from the kernel and LTO is never
  enabled, so the kernel cannot be inlined into the timing loop or deleted.
* Calls per sample are calibrated in two rounds so a sample lasts ≈
  `target_sample_ns` (80 ms); warm-up and process start-up are outside every
  sample.
* Each trial is a **separate process invocation**; allocation order is randomised
  per trial and `order_index` records the realised sequence.
* Correctness: one dedicated untimed call produces `checksum`, compared against a
  **reference binary** built from the same object (`-DCS323_EMIT_REF`). Every row
  of the recorded run is `valid=true` with `checksum_matches_reference=true`, and
  all four allocators agree on all 120 cases.

### 5.1 Separating effect from noise

`run_summary.json → runtime_statistics` is produced by
`bench_runner.bootstrap_ci()` and `bench_runner.paired_ratio_test()`: per
(case, allocator) median `ns_per_call` with a 95 % percentile bootstrap interval
(2000 resamples, fixed seed), and per case the paired fast/greedy ratio with its
own interval and an explicit `includes_one` flag.

| Field | Interpretation |
|---|---|
| `includes_one: true` | the interval covers 1.0 → **no detectable difference** |
| `includes_one: false` | the difference is outside the interval at this sample size |

`cases_indistinguishable_from_noise` lists the cases that must not be described as
a speed-up or slow-down. There is no family-wise multiple-comparison correction;
report counts such as "X of 20 seeds", not a global significance claim.

### 5.2 Measured runtime (20 seeds × 10 trials)

| family | level | fast/greedy median | seeds separable | verdict |
|---|---|---|---|---|
| arithmetic | low | 0.976 | 2 / 20 | noise |
| arithmetic | medium | 0.990 | 1 / 20 | noise |
| arithmetic | high | 1.009 | 4 / 20 | noise |
| branch | low | **2.558** | **20 / 20** | real |
| branch | medium | **1.685** | **20 / 20** | real |
| branch | high | **1.157** | **18 / 20** | real |

Fast is measurably slower only on the branch family. Its disadvantage is largest
at low pressure, where greedy needs zero spills while fast emits ~35 stores and
~42 loads, and shrinks as pressure rises because greedy starts spilling too.

On arithmetic the ratio is indistinguishable from 1.0 at every level even though
fast spills far more. The plausible explanation is that the long dependency chain
is latency-bound, so extra stack traffic fills otherwise idle issue slots. **That
is a hypothesis, not a result** — confirm it against
`data/raw/runs/<id>/cases/arithmetic_*/fast/*_post_ra.mir` before writing a causal
claim.

### 5.3 Spill traffic versus runtime (RQ3)

`validate_results.spill_runtime_association()` correlates each group's verified
MIR stack traffic (stores + loads) with its median `ns_per_call`, computed
**within one allocator** so the allocator effect is not confounded with the spill
count.

| allocator | n groups | Pearson r |
|---|---|---|
| greedy | 120 | 0.729 |
| fast | 120 | 0.885 |

This is an **association, not a mechanism**. Do not claim that stack traffic
*causes* the slowdown (a case with more live values is also intrinsically more
work), and do not read the arithmetic ≈1.0 ratio as "spilling is free" — both
allocators move along nearly the same curve there, so the difference is swamped
even though the absolute level correlates.

---

## 6. Reproducibility

* One `clang -O2 -S -emit-llvm` per case; the SHA-256 is recorded in
  `manifest.csv` and compared per case across allocators by
  `validate_results.check_compile_rows()`. All 120 cases have exactly one hash.
* Flags: `-O2 -S -emit-llvm -fno-vectorize -fno-slp-vectorize -fno-unroll-loops`
  for IR; `llc -O=2 -regalloc=<a> -filetype=obj -mtriple=x86_64-pc-linux-gnu
  -mcpu=x86-64` for codegen. The triple and CPU are pinned, so the host CPU is
  not a free variable.
* Deterministic generator: `sha256(f"{family}:{seed}:{j}")` derives every constant
  and each accumulator's dependency partner, so `source_sha256` identifies the
  exact source and seeds vary structure, not only numbers.
* No LTO anywhere; kernel and harness are always separate objects.
* Tool versions, absolute paths, OS, kernel, CPU model and the full config
  snapshot are in `environment.json`; the git commit is recorded when available.

---

## 7. Limitations

### 7.1 Resolved in this revision

| # | Was | Resolution |
|---|---|---|
| 1 | 3 seeds too small | 20 seeds per family/level → 120 cases, 480 builds, 4800 trials |
| 2 | native spill counters unavailable | asserts-enabled LLVM 21.1.8 built locally; **480/480 rows** carry `stats_available=true` |
| 3 | MIR proxy used unvalidated | cross-validated: +0.00 / +0.80 / +11.47 (r = 0.986), §3.3 |
| 4 | `llc_wall_ms` contained start-up cost | measured baseline (15 samples) exported; `llc_wall_net_ms` is the net median |
| 5 | "1.00–1.05 is noise" was a hand-wave | 95 % bootstrap CIs plus a paired ratio test with `includes_one` |
| 6 | target CPU not pinned | `-mtriple`/`-mcpu` on every llc call and `--target=` for clang |
| 7 | hoisted constants inflated pressure | `MOV64ri`/`MOV32ri`-only vregs excluded; both figures exported |
| 8 | MIR defs with `renamable`/`undef`/`killed` were missed | `_REG_DEF_RE` accepts all modifiers; this was a real bug (pressure 47 vs 28) |
| 9 | whole-process time could not resolve the allocator | `ra_pass_ms` from `llc --time-passes`, 5 samples per build |

### 7.2 Open

| # | Limitation | Mitigation |
|---|---|---|
| A | MIR proxy counts stack traffic, not spill events | quantified; native counters are primary |
| B | `measured_pressure` is a vreg-liveness peak, not weighted by register width | x86 aliasing merged; per-class detail in `detail.live_peak_by_class` |
| C | Runtime is single-machine and not frequency-locked | bootstrap CIs; `cases_indistinguishable_from_noise` |
| D | Fast evicts per instruction, so low-pressure cases still spill | a property of the allocator under study, not a measurement error |
| E | `branch` pressure depends on the input distribution | inputs fixed per case; absolute pressure is input-dependent |
| F | PBQP has no post-RA MIR evidence | PBQP is compared using native counters only |
| G | 32-bit ablation changes ABI and pointer width | stated as a confounder; conclusion limited to "smaller register file" |
| H | Single LLVM version, single x86-64 target, synthetic kernels | results do not generalise to large real programs |

### 7.3 Caveats for the write-up

1. **`arithmetic` runtime differences are within noise** (55 of 120 cases have a CI
   containing 1.0). Do not claim a speed difference.
2. **The `branch/low` 2.5× gap still needs a MIR walkthrough** before the
   "spill traffic on the dependency chain" explanation becomes anything more than a
   hypothesis.
3. **Cross-allocator spill counts are a proxy comparison.** It is legitimate
   because both sides count pre-PEI `%stack.N` accesses, but it is not the native
   `NumSpills` comparison.
4. **Compile cost is resolution-limited.** Use `ra_pass_ms` for allocator
   comparisons and treat sub-0.1 ms differences as unmeasured.

---

## 8. Sources

Local evidence takes precedence; these links were used to confirm the meaning of
flags and counters.

| Topic | Source |
|---|---|
| `llc` flags (`-regalloc`, `-stats`, `-time-passes`, `-filetype`) | https://llvm.org/docs/CommandGuide/llc.html |
| Code generator overview | https://llvm.org/docs/CodeGenerator.html |
| MIR format, `-stop-before` / `-stop-after` | https://llvm.org/docs/MIRLangRef.html |
| Clang → LLVM IR | https://llvm.org/docs/GettingStarted.html |
| LLVM source | https://github.com/llvm/llvm-project |
| Greedy allocator (`RegAllocGreedy.cpp`) | https://github.com/llvm/llvm-project/blob/main/llvm/lib/CodeGen/RegAllocGreedy.cpp |
| Fast allocator (`RegAllocFast.cpp`) | https://github.com/llvm/llvm-project/blob/main/llvm/lib/CodeGen/RegAllocFast.cpp |
| InlineSpiller (`NumSpills`/`NumReloads`/`NumFoldableSpills`) | https://github.com/llvm/llvm-project/blob/main/llvm/lib/CodeGen/InlineSpiller.cpp |
| VirtRegMap (`NumSpillSlots`) | https://github.com/llvm/llvm-project/blob/main/llvm/lib/CodeGen/VirtRegMap.cpp |
| Greedy design background | https://blog.llvm.org/2011/09/greedy-register-allocation-in-llvm-30.html |
| A Detailed Analysis of LLVM's Register Allocators (SCCC 2012) | https://www.computer.org/csdl/proceedings-article/sccc/2012/2937a190/12OmNwvVrGq |

`-stats` being asserts-only is visible in the `llc --help-hidden` output captured
on this machine (`--stats  - Enable statistics output from program (available with
Asserts)`), which is stronger evidence than any external page.