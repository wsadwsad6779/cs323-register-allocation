# How to Run

All commands are executed from the project directory:

```bash
cd cs323-register-allocation
```

On Windows, use a WSL2 shell (`wsl -d Ubuntu`) and the `/mnt/c/...` path;
`run.py` detects WSL and records it in `environment.json`.

---

## 1. Toolchain

```bash
clang --version      # 21.x
llc --version        # same major version as clang
llvm-size --version  # recommended: used for text_section_bytes
python3 --version    # 3.9+
```

If anything is missing:

```bash
sudo apt-get update
sudo apt-get install -y clang llvm llvm-dev lld
```

`run.py --mode doctor` detects the host OS, prints the matching instructions and
stops; it never installs anything itself.

`llc -stats` works only in a build configured with `LLVM_ENABLE_ASSERTIONS=ON`.
Distribution packages are release builds and silently print no statistics.
`config/experiment.json` therefore points `toolchain.llc` at a locally built
asserts-enabled binary (`/home/asus/llvm-build/bin/llc` in the recorded run).
To reproduce that build on another machine:

```bash
bash scripts/install_assert_llvm.sh --check   # report current state
bash scripts/install_assert_llvm.sh           # build and install (~30 min)
```

The script reads the installed llc major version, builds only
`llc`/`clang`/`llvm-size` from the matching release branch, verifies `-stats`
actually produces counters, and then prints the two config keys to set. No source
change is required — `src/stats_parser.py` already handles both the text and JSON
stats formats. Without an asserts build, the native spill columns stay empty and
the post-RA MIR proxy in `mir_spill_*` remains available.

---

## 2. Verify the environment

```bash
python3 run.py --mode doctor
```

It locates `clang`, `llc` and `llvm-size` (on `PATH`, in
`toolchain.extra_search_dirs`, and under versioned names), records the raw
`--version` output, checks that the major versions match, probes `llc` for
`-filetype=obj`, `-stats`, `--save-stats`, `--time-passes` and the mechanism that
yields machine IR, then runs a full C → IR → llc → link → execute cycle on
`examples/minimal_kernel.c`, compiling the generated kernels with
`-Wall -Wextra -pedantic` and under `-fsanitize=undefined`.

Outputs `data/raw/doctor/<stamp>/doctor.json`, `environment.json` and the example
artifacts. Exit code `0` means PASS.

| Check | Meaning when WARN/FAIL |
|---|---|
| `llc:stats` | the LLVM build has statistics disabled (normal for release builds) |
| `tool:size` | `text_section_bytes` will be empty |
| `llc:mir_pre_ra` | no machine IR obtainable; pressure stays unverified |

---

## 3. Smoke test

```bash
python3 run.py --mode smoke
```

Two cases (`arithmetic_low_s1`, `arithmetic_high_s1`), all four allocators, three
runtime trials each, `n = 512`. Runs the complete
C → IR → llc → obj/asm/MIR → link → run → CSV path, about 15 seconds.
Produces 2 cases / 8 compile rows / 24 runtime rows. Exit code `0` means every
check passed.

---

## 4. Full experiment

```bash
python3 run.py --mode full
```

2 families × 3 pressure levels × 20 seeds = 120 cases, 4 allocators = 480 build
configurations, 10 runtime trials each = 4800 samples. `n = 4096`, target sample
length 80 ms, 50 warm-up calls. About 56 minutes on the reference machine.

| Exit code | Meaning |
|---|---|
| `0` | every case built, every trial valid, validation clean |
| `2` | partial success — see `failures` and failed checks in `run_summary.json` |

A non-zero exit code never means "pretend it worked": the summary records which
case and which check failed and keeps the failing logs.

---

## 5. Unit tests

```bash
python3 -m unittest discover -s tests -v
# or
python3 run.py --mode unit
```

Covers generator determinism and UB guards, stats parsing (text / JSON / real
asserts-build formats), counter comparability rules, zero-versus-unknown
inference, `--time-passes` parsing, MIR parsing and liveness-based pressure
analysis, four-allocator column mapping, bootstrap statistics, CSV contracts, the
cross-check validator and the ablation configuration.

---

## 6. Re-validate an export directory

```bash
python3 run.py --mode validate --validate-dir data/exports/latest
```

Re-runs every consistency check and prints the JSON report. Useful after copying
an export tree or for checking a run produced elsewhere.

---

## 7. Register-file ablation

```bash
python3 run.py --mode ablation
```

An additive experiment: the same IR is code-generated for a 64-bit target
(`x86_64-pc-linux-gnu`, `x86-64`, 16 GPRs) and a 32-bit target
(`i386-pc-linux-gnu`, `i686`, 8 GPRs) with the greedy allocator, 5 seeds and 3
pressure levels, 30 rows, about 5 minutes.

Output: `data/exports/ablation/ablation_results.csv` and
`ablation_summary.json`. **Never joined with the main matrix** — the triples
differ. The 32-bit target also changes ABI, calling convention and pointer width,
so the conclusion is "a smaller register file in a 32-bit target spills more",
not an isolated register-count effect. The ablation export contains no runtime
rows.

---

## 8. Raw evidence archive

`data/raw/` is git-ignored (about 132 MB of `.c`, `.ll`, MIR, `.s`, `.o` and
logs), but verifying an individual spill instruction needs exactly those files.
`scripts/package_raw_evidence.sh` produces a single archive with a per-file
SHA-256 manifest:

```bash
bash scripts/package_raw_evidence.sh --list                 # available runs
bash scripts/package_raw_evidence.sh full_20261123T175725   # package one
bash scripts/package_raw_evidence.sh                        # newest full run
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
<run_id>/exports/              the export files for this run
```

The script verifies the archive CRCs after writing and prints a ready-to-run
`gh release create` command. It needs no `zip`/`unzip` (Python standard library
only).

---

## 9. Output locations

```
data/exports/latest/                 mirror of the newest run
data/exports/runs/<run_id>/          immutable per-run export
    manifest.csv
    compile_results.csv
    runtime_results.csv
    chart_data.json
    run_summary.json
    validation_report.json
    environment.json
    toolchain_probe.json
    RAW_RUN_DIR.txt
data/raw/runs/<run_id>/              full evidence
    cases/<case_id>/
        <case_id>.c                  generated source
        <case_id>.ll                 the shared IR
        ir.sha256
        clang_ir.log
        greedy/  basic/  pbqp/  fast/
            <alloc>.o  <alloc>.s
            <alloc>_pre_ra.mir
            <alloc>_post_ra.mir
            stats_<alloc>.txt
            time_passes_<alloc>_*.txt
            llc_<alloc>.log
            bench
    runtime/<alloc>/trialNN_raw.txt
    runtime/reference/
```

Prefer `runs/<run_id>/` over `latest/` when you need a stable reference:
`latest/` is replaced by the next run, while a snapshot directory is a complete,
self-contained record (`finalize_run_export()` in `run.py` enforces the copy).

---

## 10. Configuration

Edit `config/experiment.json`:

| Key | Meaning |
|---|---|
| `matrix.families` | `["arithmetic", "branch"]` |
| `matrix.level_pressure` | generator parameter per level (`{low: 4, medium: 12, high: 24}`) |
| `matrix.seeds` | `[1..20]` → 120 cases, 480 builds, 4800 trials |
| `matrix.allocators` | `["greedy", "fast", "basic", "pbqp"]` |
| `runtime.trials` | measured trials per (case, allocator) |
| `runtime.input_size` | `n` passed to the kernel (`4096`) |
| `runtime.target_sample_ns` | minimum duration of one timed sample (80 ms) |
| `runtime.max_calls` | ceiling for the harness's call-count calibration |
| `codegen.llc_timing_trials` | 5 repeated `llc` runs per build |
| `codegen.measure_process_baseline` | measure and subtract the fixed llc start-up cost |
| `ir_generation.clang_opt` | `-O2` |
| `ir_generation.extra_flags` | vectoriser/unroller suppression |
| `codegen.llc_opt` | `-O=2` |
| `target.pin_target` | pin `-mtriple`/`-mcpu` on every llc call |
| `toolchain.clang` / `llc` / `llvm_size` | explicit absolute paths, overriding `PATH` |
| `toolchain.extra_search_dirs` | additional directories to scan |

Changing the matrix or the generator changes `source_sha256` and `ir_sha256`;
runs stay comparable only within one generator version.

---

## 11. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `FATAL: clang and/or llc not found` | not installed or not on `PATH` | install (§1) or set `toolchain.clang` / `toolchain.llc` |
| `FATAL: clang/llc major version mismatch` | mixed installs (e.g. `clang-19` + `llc-21`) | install a matching pair or point both keys at matching binaries |
| `llc:stats` FAIL | release build without assertions | expected; build with `-DLLVM_ENABLE_ASSERTIONS=ON` or accept empty native columns |
| `text_section_bytes` empty | no `llvm-size` and no GNU `size` | `sudo apt-get install -y llvm` |
| `pressure_verified = false` everywhere | no machine IR obtainable | check `llc:mir_pre_ra` in `doctor.json`; it records which pass names were tried |
| `runtime:* invalid rows` | a trial crashed, timed out or produced a wrong checksum | open the trial's `error_log_path` |
| `RESULT: PARTIAL SUCCESS` (exit 2) | some case failed | read `run_summary.json` → `failures` and `validation.failed_checks` |
| full run too slow | large `input_size` or `target_sample_ns` | lower them in `config/experiment.json` |

Always re-run `--mode doctor` after changing the toolchain: it is the only place
that proves the flags used by the experiment work on this machine.

---

## 12. Cycle counting (`cycles_per_call`)

The harness uses `rdtsc` as a second clock next to `CLOCK_MONOTONIC_RAW`, so
`runtime_results.csv` carries `cycles` and `cycles_per_call`. On the reference
machine the TSC is invariant (2.880 GHz, 0.00 % drift over 200 ms samples), so
cycle counts are comparable across allocators; check any calibration line for
`"tsc_available": true, "tsc_ghz": 2.880`.

This is not a performance counter. For instructions retired, IPC, cache or branch
misses use `perf`:

```bash
sudo apt-get install -y linux-tools-generic
sudo sysctl -w kernel.perf_event_paranoid=1
perf stat -e cycles,instructions,cache-misses ./bench 1 4096 50 100 1 80000000 200000
```

Both are system-level changes and are left to the operator.

---

## 13. Where the recorded numbers come from

| Claim | Verify with |
|---|---|
| 120 cases / 480 builds / 4800 trials | `run_summary.json → counts` |
| 480/480 rows have native LLVM counters | `compile_results.csv → stats_available` |
| pressure ladder 8 / 16 / 28 (arithmetic) | `manifest.csv → measured_pressure` |
| greedy RA time is 2–22× fast | `validation_report.json → allocator_cost` |
| native spills vs MIR proxy: +0.00 / +0.80 / +11.47 | `validation_report.json → spill_metric_cross_validation` |
| fast is slower only on `branch` | `run_summary.json → runtime_statistics.cases_indistinguishable_from_noise` |
| 8 GPRs spill 3–14× more than 16 | `data/exports/ablation/ablation_results.csv` |