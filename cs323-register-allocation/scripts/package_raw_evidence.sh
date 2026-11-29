#!/usr/bin/env bash
# Package one run's raw evidence into a single archive for external publication.
#
# WHY
#   `data/raw/` is git-ignored because it is large (tens to hundreds of MB: every
#   kernel's .c, the shared .ll, pre- and post-RA MIR, .s, .o, benchmark binaries
#   and every runtime trial log). Publishing it in the repository would be wrong,
#   but a reader who wants to verify a specific spill instruction needs exactly
#   those files. The compromise is a per-run zip attached to a GitHub Release.
#
# WHAT GOES IN
#   * the whole `data/raw/runs/<run_id>/` tree (cases, allocators, MIR, asm, logs,
#     runtime trials), and
#   * the matching `data/exports/runs/<run_id>/` snapshot (CSVs + metadata), so a
#     download is self-contained.
#
# A MANIFEST.txt inside the archive lists every included path with its SHA-256 and
# byte size, so a reader can verify the download before trusting it.
#
# USAGE
#   bash scripts/package_raw_evidence.sh                       # newest full run
#   bash scripts/package_raw_evidence.sh full_20261123T175725  # a specific run
#   bash scripts/package_raw_evidence.sh --list                # show candidates
#
# OUTPUT
#   data/exports/releases/<run_id>_raw_evidence.zip
#   data/exports/releases/<run_id>_raw_evidence.zip.sha256
#
# Then attach the .zip to a GitHub Release and link it from README / the report.

set -euo pipefail

GRN=$'\033[32m'; YEL=$'\033[33m'; RED=$'\033[31m'; NC=$'\033[0m'
say()  { printf '%s\n' "$*"; }
ok()   { printf '%s%s%s\n' "$GRN" "$*" "$NC"; }
warn() { printf '%s%s%s\n' "$YEL" "$*" "$NC"; }
die()  { printf '%s%s%s\n' "$RED" "$*" "$NC" >&2; exit 1; }

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RAW_ROOT="$ROOT/data/raw/runs"
EXP_ROOT="$ROOT/data/exports/runs"
OUT_DIR="$ROOT/data/exports/releases"

command -v python3 >/dev/null 2>&1 || die "python3 not found"
# NOTE: `zip`/`unzip` are deliberately not required. This machine does not have
# them, and the project already requires Python, so archiving is done with
# Python's zipfile module (see scripts/_zip_helper.py).

list_runs() {
  if [[ ! -d "$RAW_ROOT" ]]; then
    die "no raw runs at $RAW_ROOT (run 'python3 run.py --mode full' first)"
  fi
  find "$RAW_ROOT" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort
}

if [[ "${1:-}" == "--list" ]]; then
  say "Runs with raw evidence:"
  list_runs | sed 's/^/  /'
  exit 0
fi

RUN_ID="${1:-}"
if [[ -z "$RUN_ID" ]]; then
  # Prefer the newest `full_*` run; fall back to the newest of any kind.
  RUN_ID=$(list_runs | grep '^full_' | sort | tail -1 || true)
  if [[ -z "$RUN_ID" ]]; then
    RUN_ID=$(list_runs | sort | tail -1 || true)
  fi
  [[ -n "$RUN_ID" ]] || die "no runs found; use --list to inspect"
  say "No run id given, using newest full run: $RUN_ID"
fi

RAW_DIR="$RAW_ROOT/$RUN_ID"
EXP_DIR="$EXP_ROOT/$RUN_ID"

[[ -d "$RAW_DIR" ]] || die "raw evidence directory not found: $RAW_DIR
Available runs:
$(list_runs | sed 's/^/  /')"

if [[ ! -d "$EXP_DIR" ]]; then
  warn "warning: no export snapshot at $EXP_DIR"
  warn "         the archive will contain raw evidence only."
fi

mkdir -p "$OUT_DIR"
ZIP="$OUT_DIR/${RUN_ID}_raw_evidence.zip"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

say ""
say "Packaging run: $RUN_ID"
say "  raw    : $RAW_DIR"
say "  exports: ${EXP_DIR:-<missing>}"
say ""

# ---- assemble the archive tree -------------------------------------------
mkdir -p "$STAGE/$RUN_ID"
cp -a "$RAW_DIR/." "$STAGE/$RUN_ID/raw/"
if [[ -d "$EXP_DIR" ]]; then
  cp -a "$EXP_DIR/." "$STAGE/$RUN_ID/exports/"
fi

# ---- MANIFEST.txt with per-file digests ----------------------------------
MANIFEST="$STAGE/$RUN_ID/MANIFEST.txt"
{
  echo "CS323 register-allocation experiment - raw evidence archive"
  echo "run_id        : $RUN_ID"
  echo "packaged_at   : $(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  echo "host          : $(uname -srm)"
  echo "packaged_by   : scripts/package_raw_evidence.sh"
  echo ""
  echo "Layout"
  echo "  raw/      full data/raw/runs/$RUN_ID tree:"
  echo "            cases/<case_id>/<case_id>.c        generated kernel"
  echo "            cases/<case_id>/<case_id>.ll       shared LLVM IR (all allocators)"
  echo "            cases/<case_id>/<alloc>/*.o|*.s    object and assembly"
  echo "            cases/<case_id>/<alloc>/*_pre_ra.mir    MIR before RA"
  echo "            cases/<case_id>/<alloc>/*_post_ra.mir   MIR after RA, before PEI"
  echo "                                                    (source of spill evidence)"
  echo "            cases/<case_id>/<alloc>/stats_*.txt      raw llc -stats output"
  echo "            cases/<case_id>/runtime/<alloc>/trialNN_raw.txt"
  echo "  exports/  the immutable export snapshot for this run (CSVs + metadata)"
  echo ""
  echo "Verify the download against these digests:"
  echo "  sha256sum -c MANIFEST.sha256      # if present next to this file"
  echo ""
  echo "sha256                                                           bytes  path"
  ( cd "$STAGE" && find "$RUN_ID" -type f ! -name 'MANIFEST.txt' ! -name 'MANIFEST.sha256' \
      -printf '%P\n' | sort | while read -r f; do
        printf '%s  %12s  %s\n' "$(sha256sum "$RUN_ID/$f" | cut -d' ' -f1)" \
               "$(stat -c%s "$RUN_ID/$f")" "$f"
      done )
} > "$MANIFEST"

# A digest file that `sha256sum -c` understands.
( cd "$STAGE/$RUN_ID" && find . -type f ! -name 'MANIFEST.sha256' \
    -printf '%P\n' | sort | while read -r f; do
      sha256sum "$f"
    done ) > "$STAGE/$RUN_ID/MANIFEST.sha256"

# ---- zip ----------------------------------------------------------------
say "Compressing (this is the slow part for a full run)..."
rm -f "$ZIP"
python3 "$ROOT/scripts/_zip_helper.py" create "$ZIP" "$STAGE" "$RUN_ID" \
  || die "archiving failed"

# ---- verify the archive is readable and complete -------------------------
python3 "$ROOT/scripts/_zip_helper.py" verify "$ZIP" \
  || die "archive failed its own integrity test"

file_count=$(python3 "$ROOT/scripts/_zip_helper.py" count "$ZIP")
ZIP_SHA=$(sha256sum "$ZIP" | cut -d' ' -f1)
printf '%s  %s\n' "$ZIP_SHA" "$(basename "$ZIP")" > "$ZIP.sha256"

size_h=$(du -h "$ZIP" | cut -f1)
say ""
ok "Archive ready"
say "  file   : $ZIP"
say "  size   : $size_h   ($file_count files)"
say "  sha256 : $ZIP_SHA"
say "  digest : $ZIP.sha256"
say ""
say "Contents include a MANIFEST.txt with per-file SHA-256 and sizes, plus a"
say "MANIFEST.sha256 that works with 'sha256sum -c'."
say ""
say "Publish it (choose one):"
say "  gh release create v1.0 \"$ZIP\" \"$ZIP.sha256\" --notes 'Raw evidence for $RUN_ID'"
say "  # or upload it by hand on the repository's Releases page"
say ""
say "Then link the release asset from README.md / the report, e.g."
say "  https://github.com/<owner>/<repo>/releases/download/v1.0/$(basename "$ZIP")"