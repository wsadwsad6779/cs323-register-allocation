# How to Run

Everything is executed from the project directory:

```bash
cd cs323-register-allocation
```

On Windows, open a WSL2 shell first (`wsl -d Ubuntu`) and use the `/mnt/c/...`
path. `run.py` detects WSL and records it in `environment.json`.

---

## 1. Install the toolchain (once)

```bash
clang --version     # need 21.x
llc --version       # need the SAME major version
llvm-size --version # optional but recommended
python3 --version   # 3.9+
```

If anything is missing:

```bash
sudo apt-get update
sudo apt-get install -y clang llvm llvm-dev lld
```

`python3 run.py --mode doctor` will detect the host OS and print the matching
instructions, then stop — it never installs anything itself.

> Requires `sudo`; that is a system-level action and must be confirmed by you,
> not performed silently by the tooling.

---

## 2. Verify the environment

```bash
python3 run.py --mode doctor
```

What it does:

1. Locates `clang`, `llc`, `llvm-size` on `PATH`, in `extra_search_dirs`, and
   among versioned names (`clang-21` … `clang-13`).
2. Records raw `--version` output and checks the **major versions match**.
3. Probes `llc` for: selectable allocators, `-filetype=obj`, `-stats`,
   `--save-stats`, `--time-passes`, and which mechanism produces machine IR.
4. Runs a complete C → IR → llc(greedy, fast) → link → execute cycle on
   `examples/minimal_kernel.c`.
5. Compiles the generated kernels with `-Wall -Wextra -pedantic` and under
   `-fsanitize=undefined,unsigned-integer-overflow`.

Outputs: `data/raw/doctor/<stamp>/doctor.json`, `environment.json`, and the
example artifacts. Exit code is `0` on PASS.

Expected failures are reported with an explicit severity (`WARN` vs `FAIL`):

| Check | Meaning when WARN/FAIL |
|---|---|
| `llc:stats` | LLVM build has statistics disabled — normal for release builds |
| `tool:size` | `text_section_bytes` will be empty |
| `llc:mir_pre_ra` | no machine IR obtainable — pressure stays unverified |

---

## 3. Smoke test

```bash
python3 run.py --mode smoke
```

* 2 cases (`arithmetic_low_s1`, `arithmetic_high_s1`), 1 family, seed 1.
* **All four allocators** (greedy, fast, basic, pbqp) - the same allocator set as
  the full run; only the case count is reduced.
* Full C → IR → llc → obj/asm/MIR → link → run → CSV path.
* 3 runtime trials per (case, allocator), `n = 512`.
* Verifies stats/MIR availability and prints the resulting evidence level.

Produces 2 cases / 8 compile rows / 24 runtime rows.
Takes about 15 seconds. Exit code `0` means every check passed.

---

## 4. Full experiment

```bash
python3 run.py --mode full
```

* 2 families × 3 pressure levels × **20 seeds** = **120 cases**.
* **4 allocators** (greedy, fast, basic, pbqp) → **480 build configurations**.
* 10 runtime trials each → **4800 runtime samples**.
* `n = 4096`, target sample length 80 ms, 50 warm-up calls.

Takes about **56 minutes** on the reference machine (20 cores). Exit code:

| Code | Meaning |
|---|---|
| `0` | all cases built, all trials valid, validation clean |
| `2` | partial success — see `failures` and failed checks in the summary |

A non-zero exit code never means "pretend it worked": the summary records which
case and which check failed, and the failing logs are preserved.

---

## 5. Unit tests

```bash
python3 -m unittest discover -s tests -v
# or
python3 run.py --mode unit
```

**110 tests** covering generation determinism + UB guards, stats parsing
(text / JSON / real asserts-build formats), comparability rules, zero-vs-unknown
inference, `--time-passes` parsing, MIR parsing and liveness-based pressure
analysis, four-allocator column mapping, bootstrap statistics, CSV contracts, the
cross-check validator, and the ablation configuration.

---

## 6. Re-validate an export directory

```bash
python3 run.py --mode validate --validate-dir data/exports/latest
```

Re-runs every consistency check and prints the JSON report. Useful after copying
an export tree, or to check a run produced by someone else.

---

## 6.5 Publishing the raw evidence (release archive)

`data/raw/` is git-ignored (about 132 MB of `.c`/`.ll`/MIR/`.s`/`.o`/logs), but a
reader who wants to verify an individual spill instruction needs exactly those
files. `scripts/package_raw_evidence.sh` produces a single archive that can be
attached to a GitHub Release:

```bash
bash scripts/package_raw_evidence.sh --list                    # available runs
bash scripts/package_raw_evidence.sh full_20261123T175725      # package one
bash scripts/package_raw_evidence.sh                           # newest full run
```

Output:

```
data/exports/releases/<run_id>_raw_evidence.zip          ~28 MB for a full run
data/exports/releases/<run_id>_raw_evidence.zip.sha256
```

Archive layout:

```
<run_id>/MANIFEST.txt          per-file SHA-256 and byte size
<run_id>/MANIFEST.sha256       usable with `sha256sum -c`
<run_id>/raw/                  the full data/raw/runs/<run_id>/ tree
<run_id>/exports/              the 9 export files for this run
```

The script verifies the archive's CRCs after writing and prints a ready-to-run
`gh release create` command. It **does not require `zip`/`unzip`** — it uses
Python's standard library, so no system packages need installing.

Publish it (either way is acceptable):

```bash
gh release create v1.0 \
  data/exports/releases/full_20261123T175725_raw_evidence.zip \
  data/exports/releases/full_20261123T175725_raw_evidence.zip.sha256 \
  --notes 'Raw MIR / assembly / LLVM stats evidence for full_20261123T175725'
```

or upload the same two files from the repository's Releases page, then reference
the download URL in README and the report.

---

## 7. Where the outputs are

```
data/exports/latest/                 <- convenient copy of the newest run
data/exports/runs/<run_id>/          <- immutable per-run exports
    manifest.csv
    compile_results.csv
    runtime_results.csv
data/raw/runs/<run_id>/              <- full evidence
    environment.json
    toolchain_probe.json
    run_summary.json
    validation_report.json
    cases/<case_id>/
        <case_id>.c                  generated source
        <case_id>.ll                 the shared IR
        ir.sha256
        clang_ir.log
        greedy/  greedy.o  greedy.s  greedy_pre_ra.mir  greedy_post_ra.mir  bench
        fast/    fast.o    fast.s    fast_pre_ra.mir    fast_post_ra.mir    bench
        runtime/greedy/trial00_raw.txt ...
```

Use `data/exports/runs/<run_id>/` rather than `latest/` when you need a stable
reference — `latest/` is replaced by the next run.

**Each `runs/<run_id>/` directory is a complete, self-contained snapshot**: the
three CSVs plus `environment.json`, `toolchain_probe.json`, `run_summary.json`,
`validation_report.json`, `chart_data.json` and `RAW_RUN_DIR.txt`. `latest/` is a
byte-identical mirror of the newest snapshot, so an archived run can always be
verified against what was published. (`finalize_run_export()` in `run.py`
enforces this; a regression test guards it.)

---

## 8. Configuration

Edit `config/experiment.json`:

| Key | Meaning |
|---|---|
| `matrix.families` | `["arithmetic", "branch"]` |
| `matrix.level_pressure` | generator parameter per level (`{low: 4, medium: 12, high: 24}`) |
| `matrix.seeds` | `[1..20]` - 120 cases, 480 builds, 4800 trials |
| `runtime.trials` | measured trials per (case, allocator) |
| `target.pin_target` | pin `-mtriple`/`-mcpu` on every llc call |
| `codegen.llc_timing_trials` | 5 repeated llc runs per build |
| `codegen.measure_process_baseline` | measure and subtract fixed llc start-up cost |
| `runtime.input_size` | `n` passed to the kernel |
| `runtime.target_sample_ns` | minimum duration of one timed sample (80 ms) |
| `runtime.max_calls` | ceiling for the harness's call-count calibration |
| `ir_generation.clang_opt` | `-O2` |
| `ir_generation.extra_flags` | vectoriser/unroller suppression, so the kernel is not rewritten |
| `codegen.llc_opt` | `-O=2` |
| `codegen.llc_timing_trials` | repeated `llc` runs per build |
| `toolchain.clang` / `llc` / `llvm_size` | explicit absolute paths, overriding `PATH` |
| `toolchain.extra_search_dirs` | additional directories to scan |

Changing the matrix or the generator changes `source_sha256` and `ir_sha256`;
runs stay comparable only within one generator version.

---

## 9. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `FATAL: clang and/or llc not found` | not installed or not on `PATH` | install (§1) or set `toolchain.clang` / `toolchain.llc` in the config |
| `FATAL: clang/llc major version mismatch` | mixed installs (e.g. `clang-19` + `llc-21`) | install a matching pair, or point both config keys at the matching binaries |
| `llc:stats` FAIL | release build without assertions | expected; `-stats` needs `-DLLVM_ENABLE_ASSERTIONS=ON`. Spill evidence comes from MIR instead |
| `text_section_bytes` empty | no `llvm-size` and no GNU `size` | `sudo apt-get install -y llvm` |
| `pressure_verified = false` everywhere | no machine IR obtainable | check `llc:mir_pre_ra` in `doctor.json`; the probe records which pass names were tried |
| `runtime:* invalid rows` | a trial crashed, timed out, or produced a wrong checksum | open the trial's `error_log_path`; a checksum mismatch means the two allocators genuinely disagree |
| `RESULT: PARTIAL SUCCESS` (exit 2) | some case failed | read `run_summary.json` → `failures` and `validation.failed_checks` |
| Very slow full run | large `input_size` or `target_sample_ns` | lower them in `config/experiment.json`; the CLI still covers the whole matrix |

Always re-run `--mode doctor` after changing the toolchain; it is the only place
that proves the flags used by the experiment actually work on this machine.

---

## 10. Optional: enable real LLVM spill statistics

The installed LLVM is a release build, so `llc -stats` produces nothing and every
`NumSpills`-style column is empty by design. To get native counters:

```bash
bash scripts/install_assert_llvm.sh --check   # report current state
bash scripts/install_assert_llvm.sh           # build + install (~20-40 min)
```

Then set in `config/experiment.json`:

```json
"toolchain": {
  "clang": "/opt/llvm-asserts/bin/clang",
  "llc": "/opt/llvm-asserts/bin/llc"
}
```

and re-run `doctor` (llc:stats becomes PASS) then `full`. **No code changes are
needed** ? `src/stats_parser.py` already parses both the text and JSON stats
formats and has unit tests for both.

This is a system-level build, so run it yourself. The script asks for
confirmation, refuses to overwrite the system LLVM, and verifies `-stats`
actually works before telling you it succeeded.

---

## 11. Things that need a human

| Item | Why | Where |
|---|---|---|
| Install LLVM/clang (done) | needs `sudo` | ?1 |
| Build assert-enabled LLVM (optional) | compiles ~10 GB, needs ~30 min | ?10 |
| Review `mir_spill_stores/loads` semantics | scientific judgement for the report | `docs/metrics_and_limitations.md` ?3 |
| Decide what to report when CI includes 1.0 | interpretation | `run_summary.json ? runtime_statistics` |
| Confirm the two runtime hypotheses (arithmetic latency-bound, branch/low spill-bound) | needs MIR walkthrough | `data/raw/runs/<id>/cases/*/{greedy,fast}/*_post_ra.mir` |


---

## 12. Register-file ablation (`--mode ablation`)

An **additive** experiment that answers a causal question the main matrix cannot:
*if only the register file shrinks, does spilling increase?*

```bash
python3 run.py --mode ablation
```

Design (`config/experiment.json -> ablation`):

| Variant | Triple | CPU | GPRs |
|---|---|---|---|
| `x86_64` | `x86_64-pc-linux-gnu` | `x86-64` | 16 |
| `i386` | `i386-pc-linux-gnu` | `i686` | 8 |

Same IR for both variants (verified by `ir_sha256`), same allocator (`greedy`),
5 seeds, 3 pressure levels ? 30 rows. Takes about 5 minutes.

Output: `data/exports/ablation/ablation_results.csv` plus
`ablation_summary.json`. **Never joined with the main matrix** ? the triples
differ, so the numbers are not on the same scale.

**Known confounder:** the 32-bit target also changes ABI, calling convention and
pointer width. State the conclusion as "a smaller register file in a 32-bit
target spills more", not as an isolated register-count effect.

---

## 13. Cycle counting (`cycles_per_call`)

The harness uses `rdtsc` as a second clock next to `CLOCK_MONOTONIC_RAW`, so
`runtime_results.csv` carries `cycles` and `cycles_per_call`.

On this machine the TSC is invariant (2.880 GHz, 0.00 % drift over 200 ms
samples), so cycle counts are comparable across allocators. Verify with any
calibration line: `"tsc_available": true, "tsc_ghz": 2.880`.

This is **not** a performance counter. For instructions retired, IPC, cache or
branch misses you need `perf`:

```bash
sudo apt-get install -y linux-tools-generic
sudo sysctl -w kernel.perf_event_paranoid=1     # or run perf under sudo
perf stat -e cycles,instructions,cache-misses ./bench 1 4096 50 100 1 80000000 200000
```

Both of those are system-level changes, so they are left to you.

---

## 14. Known numbers, and where to verify them

| Claim | Verify with |
|---|---|
| 120 cases / 480 builds / 4800 trials | `run_summary.json -> counts` |
| 480/480 rows have native LLVM counters | `compile_results.csv -> stats_available` |
| pressure ladder is 8 / 16 / 28 (arithmetic) | `manifest.csv -> measured_pressure` |
| Greedy RA time is 2?22x Fast | `validation_report.json -> allocator_cost` |
| native spills vs MIR proxy: +0.00 / +0.80 / +11.47 | `validation_report.json -> spill_metric_cross_validation` |
| fast is slower only on `branch` | `run_summary.json -> runtime_statistics.cases_indistinguishable_from_noise` |
| 8 GPRs spill 3?14x more than 16 | `data/exports/ablation/ablation_results.csv` |
