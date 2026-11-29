#!/usr/bin/env bash
# Install an assert-enabled LLVM toolchain so that `llc -stats` works.
#
# WHY THIS IS NEEDED
#   LLVM's `-stats` flag is compiled out of release builds; `llc --help-hidden`
#   reports "available with Asserts" and the Ubuntu `llvm` package ships without
#   assertions. Without it, NumSpills / NumReloads / NumStores / NumLoads /
#   NumSpillSlots can never be populated, so `stats_available` and
#   `spill_count_verified` stay false in every export.
#
# WHAT THIS SCRIPT DOES
#   Downloads the LLVM release branch matching the installed major version,
#   rebuilds only llc/clang/llvm-size with assertions on, and installs to
#   /opt/llvm-asserts. It does not replace the system LLVM.
#
# COST
#   ~20-40 min on 20 cores, ~10-15 GB disk. This is a system-level action, so
#   you must run it yourself.
#
# USAGE
#   bash scripts/install_assert_llvm.sh --check    # report current state only
#   bash scripts/install_assert_llvm.sh            # build + install
#
# AFTERWARDS
#   Set in config/experiment.json:
#     "toolchain": { "clang": "/opt/llvm-asserts/bin/clang",
#                    "llc":   "/opt/llvm-asserts/bin/llc" }
#   then: python3 run.py --mode doctor   -> llc:stats becomes PASS
#         python3 run.py --mode full     -> counters populate automatically
#
# NO PROJECT CODE CHANGES ARE NEEDED: src/stats_parser.py already parses both the
# text and JSON stats formats and is unit-tested against both.

set -euo pipefail

RED=$'\033[31m'; GRN=$'\033[32m'; YEL=$'\033[33m'; NC=$'\033[0m'
say()  { printf '%s\n' "$*"; }
ok()   { printf '%s%s%s\n' "$GRN" "$*" "$NC"; }
warn() { printf '%s%s%s\n' "$YEL" "$*" "$NC"; }
die()  { printf '%s%s%s\n' "$RED" "$*" "$NC" >&2; exit 1; }

PREFIX="${PREFIX:-/opt/llvm-asserts}"
BUILD_DIR="${BUILD_DIR:-/tmp/llvm-asserts-build}"
JOBS="${JOBS:-$(nproc 2>/dev/null || echo 4)}"

probe_stats() {
  local llc_bin="$1" tmp
  tmp=$(mktemp -d)
  cat > "$tmp/t.ll" <<'IR'
define i64 @f(ptr %p) {
  %v = load i64, ptr %p, align 8
  ret i64 %v
}
IR
  local out
  out=$("$llc_bin" -O=2 -stats -filetype=obj "$tmp/t.ll" -o "$tmp/t.o" 2>&1 || true)
  rm -rf "$tmp"
  printf '%s' "$out"
}

# ---------------------------------------------------------------------------
# 0. Report-only mode
# ---------------------------------------------------------------------------
if [[ "${1:-}" == "--check" ]]; then
  say "Assert-enabled LLVM status"
  say "-------------------------"
  for tool in llc clang llvm-size; do
    if command -v "$tool" >/dev/null 2>&1; then
      say "  $tool: $(command -v "$tool")"
    else
      say "  $tool: (missing)"
    fi
  done
  if [[ -x "$PREFIX/bin/llc" ]]; then
    ok "  asserts build present at $PREFIX"
  else
    warn "  asserts build NOT installed at $PREFIX"
  fi
  say ""
  say "Does the llc in PATH emit statistics?"
  out=$(probe_stats "$(command -v llc)")
  if [[ -n "$out" ]]; then
    ok "  YES — -stats produced output:"
    printf '%s\n' "$out" | sed -n '1,5p'
  else
    warn "  NO — -stats produced nothing (release build without assertions)"
  fi
  exit 0
fi

# ---------------------------------------------------------------------------
# 1. Preconditions
# ---------------------------------------------------------------------------
command -v llc   >/dev/null 2>&1 || die "llc not found: install llvm first (see docs/how_to_run.md)"
command -v cmake >/dev/null 2>&1 || die "cmake not found: sudo apt-get install -y cmake ninja-build"
command -v git   >/dev/null 2>&1 || die "git not found: sudo apt-get install -y git"
command -v ninja >/dev/null 2>&1 || command -v make >/dev/null 2>&1 \
  || die "need ninja or make: sudo apt-get install -y ninja-build"

LLVM_MAJOR=$(llc --version | sed -n 's/.*LLVM version \([0-9]\+\).*/\1/p' | head -1)
[[ -n "${LLVM_MAJOR:-}" ]] || die "could not determine LLVM major version from 'llc --version'"
say "Installed LLVM major version: $LLVM_MAJOR"

if [[ -x "$PREFIX/bin/llc" ]]; then
  ok "Asserts build already present at $PREFIX — nothing to do."
  say "Run with --check to verify the counters."
  exit 0
fi

# ---------------------------------------------------------------------------
# 2. Source
# ---------------------------------------------------------------------------
say ""
say "This downloads the LLVM $LLVM_MAJOR source tree and compiles it with"
say "assertions enabled. Expect 20-40 minutes and ~10-15 GB of disk."
say ""
read -r -p "Continue? [y/N] " reply
[[ "$reply" =~ ^[Yy]$ ]] || { say "Aborted."; exit 0; }

mkdir -p "$BUILD_DIR"
cd "$BUILD_DIR"

SRC_DIR="$BUILD_DIR/llvm-project"
if [[ ! -d "$SRC_DIR" ]] || [[ ! -d "$SRC_DIR/llvm" ]]; then
  say "Fetching llvm-project release/${LLVM_MAJOR}.x ..."
  git clone --depth 1 --branch "release/${LLVM_MAJOR}.x" \
    https://github.com/llvm/llvm-project.git "$SRC_DIR" \
    || die "clone failed (no network?). LLVM source is required for an asserts build."
else
  ok "Using existing source tree at $SRC_DIR"
fi

# ---------------------------------------------------------------------------
# 3. Configure: assertions ON, minimal targets
# ---------------------------------------------------------------------------
say "Configuring (LLVM_ENABLE_ASSERTIONS=ON) ..."
cmake -S "$SRC_DIR/llvm" -B "$BUILD_DIR/llvm-build" -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DLLVM_ENABLE_ASSERTIONS=ON \
  -DLLVM_ENABLE_PROJECTS="clang" \
  -DLLVM_TARGETS_TO_BUILD="X86" \
  -DLLVM_INCLUDE_TESTS=OFF \
  -DLLVM_INCLUDE_EXAMPLES=OFF \
  -DLLVM_INCLUDE_BENCHMARKS=OFF \
  -DLLVM_ENABLE_BINDINGS=OFF \
  -DLLVM_PARALLEL_LINK_JOBS=2 \
  -DCMAKE_INSTALL_PREFIX="$PREFIX"

# ---------------------------------------------------------------------------
# 4. Build only what the experiment uses
# ---------------------------------------------------------------------------
say "Building llc, clang and llvm-size with -j$JOBS ..."
cmake --build "$BUILD_DIR/llvm-build" --target llc clang llvm-size -j "$JOBS"

# ---------------------------------------------------------------------------
# 5. Install
# ---------------------------------------------------------------------------
say "Installing to $PREFIX ..."
if [[ -w "$(dirname "$PREFIX")" ]]; then
  cmake --install "$BUILD_DIR/llvm-build"
else
  die "No write access to $(dirname "$PREFIX"). Re-run as:
      sudo PREFIX=$PREFIX bash $0"
fi

# ---------------------------------------------------------------------------
# 6. Verify
# ---------------------------------------------------------------------------
say ""
say "Verifying ..."
"$PREFIX/bin/llc" --version | head -3
out=$(probe_stats "$PREFIX/bin/llc")
if [[ -n "$out" ]]; then
  ok "SUCCESS: -stats now emits counters"
  printf '%s\n' "$out" | sed -n '1,8p'
else
  warn "Built, but -stats still produced no output."
  warn "Confirm assertions took effect:"
  warn "  grep LLVM_ENABLE_ASSERTIONS $BUILD_DIR/llvm-build/CMakeCache.txt"
fi

cat <<EOF

Next steps
----------
1. Point the project at the new binaries (config/experiment.json):
     "toolchain": {
       "clang": "$PREFIX/bin/clang",
       "llc":   "$PREFIX/bin/llc"
     }
2. python3 run.py --mode doctor      # llc:stats becomes PASS
3. python3 run.py --mode full        # NumSpills/NumReloads/NumStores/NumLoads populate

No source changes needed: src/stats_parser.py already handles both stats formats.
EOF