# Data Contracts

Stable interfaces over `data/exports/`. Read this together with
[docs/metrics_and_limitations.md](../docs/metrics_and_limitations.md) — that file
defines what each number *means*, this file defines its type and location.

**Contract version: 3.** Columns marked *contract* are the agreed minimum;
columns marked *extension* are additive and may grow in later runs. Never rely on
column order.

---

## 0. Conventions

### Missing values

An empty CSV field means **unknown / not measured**. It never means zero.

| Situation | Representation |
|---|---|
| LLVM stats unavailable | empty `greedy_num_spills`, …, empty `fast_num_loads` |
| MIR not obtainable | empty `measured_pressure`, `pressure_method = none` |
| Tool absent (`llvm-size`) | empty `text_section_bytes` |
| Timed out / crashed trial | `valid = false`, `status = failed`, `error_log_path` set |

`0` in a counter column always means "measured and genuinely zero" (e.g.
`mir_spill_stores = 0` for greedy at low pressure is a real, verified zero).

### Booleans

Serialized as the strings `True` / `False` (Python `csv` convention). Parse with a
case-insensitive comparison, not with `== "true"`.

### Paths

All paths are **relative to the run's raw directory**
(`data/raw/runs/<run_id>/`), so they stay valid when the export tree is copied.
The absolute raw directory is recorded in `data/exports/latest/RAW_RUN_DIR.txt`.

### `run_id`

`<mode>_<UTC-ish timestamp>`, e.g. `full_20261123T175725`. Every row of every CSV
carries it, so files from different runs can be concatenated safely.

### `case_id`

`<family>_<level>_s<seed>`, e.g. `arithmetic_high_s2`. Unique inside a run.

---

## 1. `manifest.csv` — one row per case

| Column | Type | Unit | Source | Notes |
|---|---|---|---|---|
| `case_id` *contract* | string | – | generator | `<family>_<level>_s<seed>` |
| `family` *contract* | enum | – | config | `arithmetic` \| `branch` |
| `target_pressure` *contract* | int | accumulator count | config | **generator parameter**, not a measurement |
| `seed` *contract* | int | – | config | 1 … 20 |
| `source_path` *contract* | path | – | generated | `.c` file under `cases/<case_id>/` |
| `ir_path` *contract* | path | – | `clang -S -emit-llvm` | the single `.ll` all four allocators consume |
| `ir_sha256` *contract* | hex string | – | `sha256sum` | identical across allocators; verified |
| `pressure_verified` *contract* | bool | – | MIR analysis | `true` only for `pressure_method = mir_liveness` |
| `measured_pressure` *contract* | int or empty | live virtual registers | MIR dataflow | empty when not verified |
| `pressure_method` *contract* | enum | – | – | `mir_liveness` \| `vreg_count` \| `none` |
| `pressure_evidence_path` *contract* | path | – | llc | pre-RA MIR the number came from |
| `level` *extension* | enum | – | config | `low` \| `medium` \| `high` |
| `source_sha256` *extension* | hex string | – | generator | identifies the exact C text |
| `params_json` *extension* | JSON string | – | generator | full generator parameters |
| `pressure_confidence` *extension* | enum | – | – | `dataflow` \| `weak` \| `none` |
| `pressure_units` *extension* | string | – | – | human-readable unit of `measured_pressure` |

**Rows:** 120 in a full run (2 families × 3 levels × 20 seeds).

---

## 2. `compile_results.csv` — one row per (case, allocator)

| Column | Type | Unit | Source | Notes |
|---|---|---|---|---|
| `run_id` *contract* | string | – | runner | |
| `case_id` *contract* | string | – | manifest | |
| `allocator` *contract* | enum | – | config | `greedy` \| `fast` \| `basic` \| `pbqp` |
| `trial` *contract* | int | – | runner | always `0`: one build per (case, allocator) |
| `clang_version` *contract* | string | – | `clang --version` | first line |
| `llc_version` *contract* | string | – | `llc --version` | first line |
| `target_triple` *contract* | string | – | config | `x86_64-pc-linux-gnu` |
| `target_cpu` *contract* | string | – | config | `x86-64` |
| `ir_sha256` *contract* | hex string | – | sha256 | must equal the manifest value |
| `llc_wall_ms` *contract* | float | ms | wall clock | **whole llc process**, first sample |
| `object_file_bytes` *contract* | int or empty | bytes | `stat` | whole `.o` incl. metadata |
| `text_section_bytes` *contract* | int or empty | bytes | `llvm-size -A` | `.text*` only — use this for code size |
| `stats_available` *contract* | bool | – | probe | `true` when the asserts build produced counters |
| `stats_source` *contract* | string | – | probe | flag used, or the reason it is unavailable |
| `greedy_num_spills` *contract* | int or empty | events | LLVM `NumSpills` | greedy rows only |
| `greedy_num_reloads` *contract* | int or empty | events | LLVM `NumReloads` | greedy rows only |
| `fast_num_stores` *contract* | int or empty | events | LLVM `NumStores` | **not comparable** to `greedy_num_spills` |
| `fast_num_loads` *contract* | int or empty | events | LLVM `NumLoads` | fast rows only |
| `spill_slots` *contract* | int or empty | slots | LLVM `NumSpillSlots` | VirtRegMap path (greedy) |
| `spill_count_verified` *contract* | bool | – | – | `true` only if every native counter for that allocator was present, or proved zero by the witness rule |
| `status` *contract* | enum | – | runner | `ok` \| `failed` |
| `error_log_path` *contract* | path | – | runner | llc/link log when `status = failed` |
| `family`, `level` *extension* | enum | – | manifest | |
| `ir_generated_from_source_sha256` *extension* | hex string | – | sha256 | provenance of the `.ll` |
| `llc_wall_ms_samples` *extension* | JSON array | ms | wall clock | all repeated timings, e.g. `[18.6,19.1,18.9]` |
| `llc_wall_ms_median` *extension* | float | ms | computed | median of the samples |
| `greedy_num_foldable_spills` *extension* | int or empty | events | LLVM `NumFoldableSpills` | |
| `greedy_num_spilled_live_ranges` *extension* | int or empty | ranges | LLVM `NumSpilledLRs` | **different unit** from `greedy_num_spills` |
| `greedy_num_rematerialized_defs` *extension* | int or empty | defs | LLVM `NumRemat` | avoided spills |
| `greedy_num_interferences_evicted` *extension* | int or empty | evictions | `RegAllocGreedy` | back-tracking work = compile cost |
| `greedy_num_registers_assigned` *extension* | int or empty | regs | `RegAllocGreedy` | witness counter (always printed) |
| `num_interval_joins`, `num_coalesced` *extension* | int or empty | events | allocator | witness counters |
| `zero_inference_applied` *extension* | bool | – | derived | true only for rows whose zero was proved by the witness rule |
| `zero_inference_reason` *extension* | string | – | derived | the witness argument, stated |
| `zero_inference_witnesses` *extension* | string | – | derived | which counters proved it |
| `fast_num_folded` *extension* | int or empty | events | LLVM `NumFolded` | |
| `spill_metric_group` *extension* | string | – | derived | which counter family the row used |
| `cross_allocator_spill_comparable` *extension* | bool | – | fixed | **always `false`**; the runner fails validation if any row says `true` |
| `mir_path` *extension* | path | – | llc | pre-RA MIR |
| `mir_post_ra_path` *extension* | path | – | llc | post-RA, pre-PEI MIR |
| `mir_pass` *extension* | string | – | probe | pass name used for the dump |
| `stats_raw_path` *extension* | path | – | llc | raw stats output, when it exists |
| `obj_path`, `asm_path`, `exe_path` *extension* | path | – | build | artifacts for inspection |
| `mir_spill_stores` *extension* | int or empty | instructions | post-RA MIR | allocator-generated stores to `%stack.N` |
| `mir_spill_loads` *extension* | int or empty | instructions | post-RA MIR | allocator-generated loads from `%stack.N` |
| `mir_spill_slots` *extension* | int or empty | slots | post-RA MIR | distinct `%stack.N` indices |
| `mir_spill_verified` *extension* | bool | – | analysis | `true` if MIR parsed **and** no prologue markers present |
| `mir_spill_source` *extension* | string | – | analysis | e.g. `post-RA MIR (pre-PEI)` |
| `spill_count_verified_source` *extension* | enum | – | derived | `llvm_stats` \| `mir_post_ra` \| `none` |
| `frame_size_bytes` *extension* | int or empty | bytes | PEI statistic | total stack frame size |
| `machine_instrs` *extension* | int or empty | instructions | AsmPrinter statistic | static count of printed machine instructions |
| `basic_num_spills`, `basic_num_reloads`, `basic_num_spill_slots` *extension* | int or empty | events / slots | LLVM | basic rows only |
| `pbqp_num_spills`, `pbqp_num_reloads`, `pbqp_num_spill_slots` *extension* | int or empty | events / slots | LLVM | pbqp rows only |
| `fast_num_coalesced`, `fast_num_interval_joins` *extension* | int or empty | events | LLVM | fast rows only |
| `llc_process_baseline_ms` *extension* | float | ms | measured | fixed llc start-up median, repeated per row |
| `llc_wall_net_ms` *extension* | float or empty | ms | derived | `median(llc_wall_ms_samples) − baseline`; NULL if negative |
| `ra_pass_ms` *extension* | float or empty | ms | `llc --time-passes` | median of the per-build allocator-pass samples |
| `ra_pass_ms_samples` *extension* | JSON array | ms | `llc --time-passes` | raw readings in measurement order |
| `ra_percent_of_total` *extension* | float | % | `llc --time-passes` | maximum pass share among the readings |
| `llc_total_timepasses_ms` *extension* | float | ms | `llc --time-passes` | maximum whole-table total |

**Rows:** 480 in a full run (120 cases × 4 allocators).

### Which spill number may be plotted against which

| Comparison | Allowed | Why |
|---|---|---|
| `mir_spill_stores` / `mir_spill_loads`, same case, greedy vs fast vs basic | **yes** | all count allocator-generated pre-PEI stack accesses |
| `mir_spill_slots`, same case, greedy vs fast vs basic | **yes** | all count distinct allocator-created slots |
| `greedy_num_spills` vs `basic_num_spills` vs `pbqp_num_spills` | **yes** | same VirtRegMap/InlineSpiller counters |
| `greedy_num_spills` vs `fast_num_stores` | **no** | different emitting passes, different events |
| `spill_slots` vs `fast_num_stores` | **no** | VirtRegMap slots vs `RegAllocFast` evictions |
| PBQP, any MIR column | **no** | no post-RA MIR was captured for PBQP in this run |

### Allocator counter columns

| Allocator | Spill columns | Comparable with |
|---|---|---|
| `greedy` | `greedy_num_spills`, `greedy_num_reloads`, `spill_slots`, `greedy_num_spilled_live_ranges`, `greedy_num_rematerialized_defs`, `greedy_num_interferences_evicted` | basic, pbqp |
| `basic` | `basic_num_spills`, `basic_num_reloads`, `basic_num_spill_slots` | greedy, pbqp |
| `pbqp` | `pbqp_num_spills`, `pbqp_num_reloads`, `pbqp_num_spill_slots` | greedy, basic |
| `fast` | `fast_num_stores`, `fast_num_loads`, `fast_num_coalesced` | **itself only** |

Greedy, Basic and PBQP all run through VirtRegMap + InlineSpiller, so their
counters share units. Fast evicts per instruction; its `NumStores` is a different
event and must never share an axis without a label.

### Code-quality columns (allocator independent)

| Column | Unit | Source | Meaning |
|---|---|---|---|
| `frame_size_bytes` | bytes | PEI statistic | total stack frame size — physical cost of spilling |
| `machine_instrs` | instructions | AsmPrinter statistic | **static** count of printed machine instructions |
| `text_section_bytes` | bytes | `llvm-size` | machine code size |

These three are the safest metrics to compare across allocators because none of
them depends on allocator-specific counter semantics.

---

## 3. `runtime_results.csv` — one row per trial

| Column | Type | Unit | Source | Notes |
|---|---|---|---|---|
| `run_id` *contract* | string | – | runner | |
| `case_id` *contract* | string | – | manifest | |
| `allocator` *contract* | enum | – | config | `greedy` \| `fast` \| `basic` \| `pbqp` |
| `trial` *contract* | int | – | runner | 0 … trials-1 |
| `order_index` *contract* | int | – | runner | realised execution order within the case; lets you audit drift |
| `input_seed` *contract* | int | – | config | seed for the harness's xorshift input generator |
| `input_size` *contract* | int | elements | config | `n` passed to the kernel |
| `calls` *contract* | int or empty | calls | harness | calibrated calls per sample |
| `elapsed_ns` *contract* | int or empty | ns | `CLOCK_MONOTONIC_RAW` | timed batch only |
| `ns_per_call` *contract* | float or empty | ns | derived | `elapsed_ns / calls` |
| `checksum` *contract* | uint64 or empty | – | harness | one untimed reference call's result |
| `valid` *contract* | bool | – | runner | `true` only if the run succeeded **and** the checksum matched the reference |
| `status` *contract* | enum | – | runner | `ok` \| `failed` \| `checksum_mismatch` \| `invalid_sample` |
| `error_log_path` *contract* | path | – | runner | stderr of the failing trial |
| `family`, `level` *extension* | enum | – | manifest | |
| `input_seed_label` *extension* | string | – | runner | `kernel_seed_<n>`, to avoid confusion with the generator seed |
| `ns_per_call_median` *extension* | float or empty | ns | computed | median over the trials of this (case, allocator), repeated per row |
| `reference_checksum` *extension* | uint64 or empty | – | reference binary | expected value |
| `checksum_matches_reference` *extension* | bool | – | runner | `false` on any disagreement |
| `timeout_flag` *extension* | bool | – | runner | `true` if the trial was killed by the timeout |
| `raw_stdout_path` *extension* | path | – | harness | full harness JSON output |
| `cycles`, `cycles_per_call` *extension* | int / float or empty | cycles | `rdtsc` | invariant TSC on the reference machine |

**Rows:** 4800 in a full run (120 cases × 4 allocators × 10 trials).

### Using the runtime data

1. Filter `valid == True`. Never aggregate invalid rows.
2. Group by `(case_id, allocator)` and take the **median** of `ns_per_call`;
   `ns_per_call_median` is precomputed per row but do not average that column —
   it repeats, so a mean over rows double counts.
3. Compare allocators **within** a `case_id` only. Cross-case absolute times
   differ by construction (different work per iteration).
4. Report the spread (`min`, `max` of the valid rows) next to the median; the
   machine was not frequency-locked.

---

## 3.1 `run_summary.json` → `runtime_statistics`

| Key | Contents |
|---|---|
| `method` | percentile bootstrap description (2000 resamples, fixed seed) |
| `per_group` | `"<case>/<allocator>"` → `{n, median_ns_per_call, ci95_low, ci95_high, min, max}` |
| `fast_vs_greedy` | `case_id` → `{fast_over_greedy_ratio, ci95_low, ci95_high, includes_one, n_pairs, interpretation}` |
| `cases_with_separable_difference` | cases where the 95 % interval excludes 1.0 |
| `cases_indistinguishable_from_noise` | cases where the interval contains 1.0 → **must not be reported as an effect** |
| `caution` | the reporting rule, stated in the data itself |

Use `cases_indistinguishable_from_noise` before writing any "X is faster"
sentence. A ratio whose interval contains 1.0 is not evidence of anything, and
there is no family-wise correction — report seed counts, not global significance.

## 4. `environment.json`

| Key | Contents |
|---|---|
| `timestamp_utc` | ISO-8601 UTC |
| `os` | platform string, kernel, `is_wsl`, Python version and executable |
| `cpu` | architecture, model name, logical CPU count |
| `tools` | per tool: absolute path, `--version` text, parsed version, major, availability, probe error |
| `target` | triple, cpu, features as configured |
| `optimization_flags` | exact clang/llc flags used, plus `"lto": "disabled"` |
| `config_snapshot` | the entire `experiment.json` used for the run |
| `git_commit` | repository HEAD, or `null` when unavailable |
| `llc_process_baseline` | `{available, median_ms, min_ms, max_ms, samples[], command, meaning}` — measured fixed llc cost |
| `llc_caps` | probed llc capabilities (also copied into `run_summary.json`) |

## 5. `run_summary.json`

| Key | Contents |
|---|---|
| `counts` | cases, manifest/compile/runtime rows, `compile_ok`, `runtime_valid`, `pressure_verified_cases`, `stats_available_rows`, `spill_count_verified_rows` |
| `evidence_levels` | explicit statement of what is and is not verified, per metric family |
| `checksums` | `"<case>/<allocator>"` → `[checksum]` |
| `failures` | one record per failing case/allocator with the log path |
| `missing_statistics` | rows whose LLVM counters were unavailable, with the reason |
| `files` | absolute paths to every export of this run |
| `validation` | `ok`, `error_count`, `warning_count`, `failed_checks` |
| `spill_metric_cross_validation` | native counters vs MIR proxy by level: means, signed/abs differences, exact-match counts, r |
| `allocator_cost` | `per_group`, `greedy_over_fast_ratio`, `pressure_growth` — compile cost from `ra_pass_ms` |
| `spill_runtime_association` | `per_allocator.{greedy,fast}.{n_groups,pearson_r,interpretation}` — association, not causation |
| `partial_success` | `true` when any failure or validation error occurred |

## 6. `validation_report.json`

| Key | Contents |
|---|---|
| `ok` | no error-severity check failed |
| `checks[]` | `name`, `ok`, `severity` (`error`\|`warning`\|`info`), `detail` |
| `allocator_cost` | RA-pass group medians, counts below 0.1 ms, allocator ratios and pressure growth |
| `spill_metric_cross_validation` | native counters vs MIR proxy by level |
| `spill_runtime_association` | Pearson r of spill traffic vs runtime, per allocator |

Check names worth watching:

| Check | Meaning |
|---|---|
| `ir:single_sha256_per_case` | each case has exactly one IR hash |
| `compile:same_ir_for_both_allocators` | every allocator was built from the same `.ll` |
| `runtime:checksum_agrees_across_allocators` | all allocators produce identical results |
| `runtime:checksum_matches_reference` | results match a third, independently built binary |
| `pressure:increases_with_target` | measured peak rises with `target_pressure` |
| `compile:spill_not_cross_comparable` | no row claims cross-allocator spill comparability |
| `stats:missing_is_null_not_zero` | no fabricated zeros |
| `compile:mir_spill_evidence` | post-RA MIR evidence present where claimed |

---

## 7. `chart_data.json`

Pre-aggregated plot-ready series, regenerated every run:

| Key | Contents |
|---|---|
| `compile_series["family/level/allocator"]` | `{metric: {n, mean, median, sd, min, max}}` for `ra_pass_ms`, `spill_count`, `reload_count`, `spill_slots`, `spilled_live_ranges`, `text_section_bytes`, `object_file_bytes`, `llc_wall_net_ms`, `frame_size_bytes`, `machine_instrs` |
| `runtime_series["case/allocator"]` | `{n, mean, median, sd, min, max, ci95_low, ci95_high, family, level}` |
| `notes` | the plotting rules, stated in the file itself |

`ra_pass_ms_samples` retains the five original readings and `ra_pass_ms` is their
median; use the `median` of the build medians for group comparisons. Every point
carries `n` and a spread measure — a chart must not present a mean without one.
`spill_count` uses the allocator's native counter, so Fast's entry is `NumStores`,
which the `notes` field flags.

---

## 8. Reading the exports from Python

```python
import csv, statistics
from collections import defaultdict

BASE = "data/exports/runs/full_20261123T175725"

def load(name):
    with open(f"{BASE}/{name}", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))

runtime = [r for r in load("runtime_results.csv") if r["valid"] == "True"]

groups = defaultdict(list)
for r in runtime:
    groups[(r["case_id"], r["allocator"])].append(float(r["ns_per_call"]))

for (case, alloc), values in sorted(groups.items()):
    print(case, alloc, statistics.median(values), len(values))
```

Working from a copy of `data/exports/runs/<run_id>/` is preferred over `latest/`
so an earlier result is never silently replaced by a newer run.

---

## 9. Stability

| Change | Version impact |
|---|---|
| Adding an *extension* column | none — append only |
| Renaming or removing a *contract* column | bump the contract version, notify data consumers |
| Changing a unit or a definition | bump the contract version **and** update `docs/metrics_and_limitations.md` |
| Changing the generator | new `source_sha256` / `ir_sha256`; runs stay comparable only within one version |

The current recorded run uses contract version 3. The contract version tracks the
exported columns; `config/experiment.json` → `schema_version` is a separate key
that versions the configuration file.

---

## 10. Ablation export

`data/exports/ablation/ablation_results.csv` is a **separate experiment**, never
merged into the main matrix because the target triple differs.

| Column | Type | Meaning |
|---|---|---|
| `run_id`, `case_id`, `family`, `level`, `seed`, `target_pressure` | | same semantics as the main matrix |
| `variant` | enum | `x86_64` (16 GPRs) or `i386` (8 GPRs) |
| `target_triple`, `target_cpu` | string | the actual codegen target for this row |
| `register_file_note` | string | human-readable explanation of the variant |
| `allocator` | enum | which allocator produced this row (`greedy`) |
| `greedy_num_spills`, `greedy_num_reloads`, `spill_slots` | int or empty | native counters |
| `frame_size_bytes`, `machine_instrs` | int or empty | code-quality counters |
| `text_section_bytes`, `object_file_bytes` | int or empty | size metrics |
| `ra_pass_ms` | float or empty | allocator pass time |
| `stats_available` | bool | whether the native counters came from LLVM |
| `ir_sha256` | hex | **identical across variants for a case** — proves one IR |
| `status`, `error` | enum / string | `ok` or the failure reason |

**Do not** join this file with `compile_results.csv`: the triples differ, so the
numbers are not on the same scale. The 32-bit target also changes ABI, calling
convention and pointer width, so the conclusion is limited to "a smaller register
file spills more". The ablation export contains no runtime rows.