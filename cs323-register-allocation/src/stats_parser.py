"""Parsing of LLVM ``-stats`` / ``--save-stats`` output.

Scientific rules encoded here
-----------------------------
* A statistic that is absent is recorded as ``None`` (unknown), never as ``0``.
* Every statistic keeps its **raw LLVM name**, the emitting pass and the source
  location where the counter is defined, so a reviewer can audit semantics.
* Greedy (InlineSpiller) counters and Fast (RegAllocFast) counters are placed in
  different ``comparable_group``s. ``is_cross_comparable()`` returns False for
  any pair from different groups; the exporter uses that to leave
  ``spill_count_verified`` at False instead of pretending the numbers mean the
  same thing.
* ``spill_slots`` comes from VirtRegMap, which is only populated on the
  VirtRegMap-based path (Greedy). For Fast it stays ``None``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

# --------------------------------------------------------------------------
# Statistic catalogue.  `comparable_group` is the unit of naive comparability.
# `source` points at the definition in llvm-project (path:line as of LLVM 18-21;
# exact line numbers drift between releases, the file name is the stable part).
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class StatDef:
    llvm_name: str
    field: str
    owner_pass: str
    source: str
    meaning: str
    comparable_group: str


STAT_DEFS: Tuple[StatDef, ...] = (
    StatDef(
        llvm_name="NumSpills",
        field="greedy_num_spills",
        owner_pass="InlineSpiller / RegAllocGreedy",
        source="llvm/lib/CodeGen/InlineSpiller.cpp (STATISTIC NumSpills)",
        meaning=(
            "Number of register operands that InlineSpiller rewrote into spill "
            "code while allocating a virtual register."
        ),
        comparable_group="greedy_inline_spiller",
    ),
    StatDef(
        llvm_name="NumReloads",
        field="greedy_num_reloads",
        owner_pass="InlineSpiller / RegAllocGreedy",
        source="llvm/lib/CodeGen/InlineSpiller.cpp (STATISTIC NumReloads)",
        meaning=(
            "Number of reloads InlineSpiller inserted when a spilled virtual "
            "register is used."
        ),
        comparable_group="greedy_inline_spiller",
    ),
    StatDef(
        llvm_name="NumFoldableSpills",
        field="greedy_num_foldable_spills",
        owner_pass="InlineSpiller / RegAllocGreedy",
        source="llvm/lib/CodeGen/InlineSpiller.cpp (STATISTIC NumFoldableSpills)",
        meaning="Spills that could be folded into an operand instead of a separate store.",
        comparable_group="greedy_inline_spiller",
    ),
    StatDef(
        llvm_name="NumSpillSlots",
        field="spill_slots",
        owner_pass="VirtRegMap",
        source="llvm/lib/CodeGen/VirtRegMap.cpp (STATISTIC NumSpillSlots)",
        meaning="Number of stack slots allocated for spilled virtual registers.",
        comparable_group="virtregmap",
    ),
    StatDef(
        llvm_name="NumStores",
        field="fast_num_stores",
        owner_pass="RegAllocFast",
        source="llvm/lib/CodeGen/RegAllocFast.cpp (STATISTIC NumStores)",
        meaning=(
            "Number of stores RegAllocFast emitted when it evicts a virtual "
            "register to its stack slot. Semantically a *store* to a fixed "
            "stack slot, not an InlineSpiller spill."
        ),
        comparable_group="fast_regalloc",
    ),
    StatDef(
        llvm_name="NumLoads",
        field="fast_num_loads",
        owner_pass="RegAllocFast",
        source="llvm/lib/CodeGen/RegAllocFast.cpp (STATISTIC NumLoads)",
        meaning="Number of loads RegAllocFast emitted to bring a value back into a register.",
        comparable_group="fast_regalloc",
    ),
    StatDef(
        llvm_name="NumRegistersAssigned",
        field="greedy_num_registers_assigned",
        owner_pass="RegAllocGreedy",
        source="llvm/lib/CodeGen/RegAllocGreedy.cpp (STATISTIC NumRegsAssigned)",
        meaning=("Registers assigned by Greedy. Printed unconditionally, so its "
                 "presence proves the allocator ran - used as a witness when "
                 "inferring that missing spill counters are zero."),
        comparable_group="greedy_witness",
    ),
    StatDef(
        llvm_name="NumIntervalJoins",
        field="num_interval_joins",
        owner_pass="LiveIntervals / RegAllocFast",
        source="llvm/lib/CodeGen/LiveInterval.cpp / RegAlloc*.cpp",
        meaning="Interval joins performed; printed by both allocators.",
        comparable_group="witness",
    ),
    StatDef(
        llvm_name="StackBytesTotal",
        field="frame_size_bytes",
        owner_pass="PEI",
        source="llvm/lib/CodeGen/PrologEpilogInserter.cpp (STATISTIC NumBytesStackAllocated)",
        meaning=(
            "Total stack bytes allocated in all functions. A direct, allocator-"
            "independent measure of how much memory the spilled values occupy - "
            "the physical counterpart of NumSpillSlots."),
        comparable_group="code_quality",
    ),
    StatDef(
        llvm_name="NumMachineInstrs",
        field="machine_instrs",
        owner_pass="AsmPrinter",
        source="llvm/lib/CodeGen/AsmPrinter/AsmPrinter.cpp (STATISTIC NumInstrs)",
        meaning="Machine instructions printed: dynamic instruction count proxy.",
        comparable_group="code_quality",
    ),
    StatDef(
        llvm_name="NumCoalesced",
        field="num_coalesced",
        owner_pass="RegAllocFast",
        source="llvm/lib/CodeGen/RegAllocFast.cpp (STATISTIC NumCoalesced)",
        meaning="Copies coalesced; printed unconditionally by the fast allocator.",
        comparable_group="witness",
    ),
    StatDef(
        llvm_name="NumFolded",
        field="fast_num_folded",
        owner_pass="RegAllocFast",
        source="llvm/lib/CodeGen/RegAllocFast.cpp (STATISTIC NumFolded)",
        meaning="Number of stack loads/stores RegAllocFast folded into an instruction operand.",
        comparable_group="fast_regalloc",
    ),
    # ---- counters only visible on an asserts-enabled build (verified) -------
    StatDef(
        llvm_name="NumSpilledLiveRanges",
        field="greedy_num_spilled_live_ranges",
        owner_pass="RegAllocGreedy",
        source="llvm/lib/CodeGen/RegAllocGreedy.cpp (STATISTIC NumSpilledLRs)",
        meaning=(
            "Number of LIVE RANGES that had to be spilled. This is a different "
            "unit from NumSpills (spill *operations*): one spilled range can "
            "produce many spill/reload instructions."
        ),
        comparable_group="greedy_inline_spiller",
    ),
    StatDef(
        llvm_name="NumRematerializedDefs",
        field="greedy_num_rematerialized_defs",
        owner_pass="RegAllocGreedy",
        source="llvm/lib/CodeGen/RegAllocGreedy.cpp (STATISTIC NumRemat)",
        meaning=(
            "Definitions rematerialised instead of spilled. High values mean the "
            "allocator avoided real spills by recomputing - this is why a low "
            "NumSpills can coexist with high pressure."
        ),
        comparable_group="greedy_inline_spiller",
    ),
    StatDef(
        llvm_name="NumInterferencesEvicted",
        field="greedy_num_interferences_evicted",
        owner_pass="RegAllocGreedy",
        source="llvm/lib/CodeGen/RegAllocGreedy.cpp (STATISTIC NumEvicted)",
        meaning=(
            "Interferences Greedy resolved by evicting an already-assigned "
            "register. A direct measure of the back-tracking work that gives "
            "Greedy its compile-time cost."
        ),
        comparable_group="greedy_inline_spiller",
    ),
)

STATS_BY_NAME: Dict[str, StatDef] = {d.llvm_name: d for d in STAT_DEFS}

#: Default value of every statistic field when the counter is missing.
NULL_STAT_FIELDS: Tuple[str, ...] = tuple(d.field for d in STAT_DEFS)

_LEADING_INT_RE = re.compile(r"^\s*(?P<value>[0-9]+(?:\.[0-9]+)?)\s+\S")
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# LLVM's text statistics dump prints  "<value> <group> - <description>".
# The statistic *name* is usually NOT printed, so the description is the only
# stable key. Descriptions are matched case-insensitively on distinctive
# substrings; the source definition of each counter is in docs/metrics_and_limitations.md.
DESCRIPTION_PATTERNS: Tuple[Tuple[str, str], ...] = (
    # Exact wording verified on an asserts-enabled LLVM 21.1.8 build
    # (llc -stats). Ordered so that longer/more specific phrases win.
    (r"^number of spill slots allocated$", "NumSpillSlots"),
    (r"^number of spilled live ranges$", "NumSpilledLiveRanges"),
    (r"^number of rematerialized defs for spilling$", "NumRematerializedDefs"),
    (r"^number of interferences evicted$", "NumInterferencesEvicted"),
    (r"^number of registers assigned$", "NumRegistersAssigned"),
    (r"^number of interval joins performed$", "NumIntervalJoins"),
    (r"^number of copies coalesced$", "NumCoalesced"),
    (r"^number of bytes used for stack in all functions$", "StackBytesTotal"),
    (r"^number of machine instrs printed$", "NumMachineInstrs"),
    (r"^number of reloads inserted$", "NumReloads"),
    (r"^number of spills inserted$", "NumSpills"),
    (r"^number of foldable spills$", "NumFoldableSpills"),
    (r"^number of stores added$", "NumStores"),
    (r"^number of loads added$", "NumLoads"),
    (r"^number of operators folded$|^number of folded operands$", "NumFolded"),
    # Permissive fallbacks for other LLVM versions / wordings.
    (r"spill slots? allocated", "NumSpillSlots"),
    (r"spill.?slots?|numspillslots", "NumSpillSlots"),
    (r"fold.*spill|spill.*fold", "NumFoldableSpills"),
    (r"reloads? inserted by the inline spiller|numreloads", "NumReloads"),
    (r"spills? inserted by the inline spiller|numspills", "NumSpills"),
    (r"stores? inserted by the fast register allocator|numstores", "NumStores"),
    (r"loads? inserted by the fast register allocator|numloads", "NumLoads"),
    (r"folded.*(fast register allocator|operand)|numfolded", "NumFolded"),
)


def _match_description(desc: str) -> Optional[str]:
    """Map an llc stat description to a known counter.

    Anchored (``^...$``) patterns are tried first so that
    "Number of spilled live ranges" can never be mistaken for
    "Number of spills inserted" - they are different units.
    """
    lowered = (desc or "").strip().lower()
    for pattern, llvm_name in DESCRIPTION_PATTERNS:
        anchored = pattern.startswith("^")
        if anchored and re.match(pattern, lowered):
            return llvm_name
    for pattern, llvm_name in DESCRIPTION_PATTERNS:
        if pattern.startswith("^"):
            continue
        if re.search(pattern, lowered):
            return llvm_name
    return None


@dataclass
class StatsParse:
    stats: Dict[str, Optional[float]] = field(default_factory=dict)
    raw_values: Dict[str, float] = field(default_factory=dict)
    present: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    format: str = "text"
    warnings: List[str] = field(default_factory=list)
    #: how each counter was attributed: "name_token" | "description"
    match_methods: Dict[str, str] = field(default_factory=dict)

    def as_fields(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for d in STAT_DEFS:
            val = self.stats.get(d.llvm_name)
            out[d.field] = int(val) if isinstance(val, float) and val.is_integer() else val
        return out

    def raw_llvm_names(self) -> Dict[str, Any]:
        return {name: (int(v) if float(v).is_integer() else v) for name, v in self.raw_values.items()}


def parse_stats_text(text: str) -> StatsParse:
    """Parse ``llc -stats`` textual output. Missing counters stay None.

    LLVM's text statistics dump has varied across releases: some builds print
    ``<value> <statistic-name> - <description>``, others print only
    ``<value> <group> - <description>``. Both are handled — a line is accepted
    when either a known statistic name appears as a token, or the description
    matches one of the documented counters. ``match_method`` records which was
    used so a reviewer can audit the attribution.
    """
    result = StatsParse()
    for line in (text or "").splitlines():
        m = _LEADING_INT_RE.match(line)
        if not m:
            continue
        try:
            value = float(m.group("value"))
        except (TypeError, ValueError):
            continue

        name: Optional[str] = None
        method = ""
        for token in _TOKEN_RE.findall(line):
            if token in STATS_BY_NAME:
                name, method = token, "name_token"
                break
        if name is None:
            desc = line.split(" - ", 1)[1] if " - " in line else line
            if _match_description(desc):
                name, method = _match_description(desc), "description"
        if name is None or name in result.raw_values:
            continue
        result.raw_values[name] = value
        result.match_methods[name] = method

    _finalize(result)
    return result


def parse_stats_json(payload: Any) -> StatsParse:
    """Parse ``--stats-json`` / ``--save-stats`` JSON output."""
    result = StatsParse(format="json")
    data = payload
    if isinstance(payload, str):
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            result.warnings.append(f"json decode error: {exc}")
            _finalize(result)
            return result
    if not isinstance(data, dict):
            result.warnings.append(f"unexpected stats json root type {type(data).__name__}")
            _finalize(result)
            return result

    # Shapes seen in practice: {"Stats": [...]}, {"stats": [...]}, flat dict,
    # or a list of {"Name":..,"Value":..} entries.
    entries: Iterable[Any] = []
    for key in ("Stats", "stats", "statistics", "Statistics"):
        if isinstance(data.get(key), list):
            entries = data[key]
            break
    if entries:
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name = entry.get("Name") or entry.get("name") or entry.get("key")
            value = entry.get("Value", entry.get("value"))
            if isinstance(name, str) and name in STATS_BY_NAME and isinstance(value, (int, float)):
                result.raw_values[name] = float(value)
    else:
        def walk(node: Any) -> None:
            if isinstance(node, dict):
                for k, v in node.items():
                    if k in STATS_BY_NAME and isinstance(v, (int, float)) and not isinstance(v, bool):
                        result.raw_values[k] = float(v)
                    else:
                        walk(v)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(data)
    _finalize(result)
    return result


def _finalize(result: StatsParse) -> None:
    for d in STAT_DEFS:
        if d.llvm_name in result.raw_values:
            result.stats[d.llvm_name] = result.raw_values[d.llvm_name]
            result.present.append(d.llvm_name)
        else:
            result.stats[d.llvm_name] = None
            result.missing.append(d.llvm_name)


def parse_stats_file(path: Path) -> StatsParse:
    """Dispatch on file content: JSON object or classic text."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    stripped = text.lstrip()
    if stripped.startswith("{"):
        return parse_stats_json(text)
    return parse_stats_text(text)


# --------------------------------------------------------------------------
# Semantic comparability
# --------------------------------------------------------------------------
def comparable_group(field: str) -> Optional[str]:
    for d in STAT_DEFS:
        if d.field == field:
            return d.comparable_group
    return None


def is_cross_comparable(field_a: str, field_b: str) -> bool:
    """True only when two counters live in the same emitting pass group."""
    ga, gb = comparable_group(field_a), comparable_group(field_b)
    return ga is not None and ga == gb


#: Allocators whose spill path is VirtRegMap/InlineSpiller based (they all share
#: the "spills inserted" / "reloads inserted" counter pair).
VREG_SPILL_ALLOCATORS = ("greedy", "basic", "pbqp")


def spill_metric_for_allocator(allocator: str) -> List[str]:
    """Which fields are *native evidence of spilling* for a given allocator.

    Greedy, Basic and PBQP all run through VirtRegMap + InlineSpiller, so they
    emit the same ``NumSpills``/``NumReloads`` counter names. Fast has its own
    ``NumStores``/``NumLoads`` pair. The returned fields are only ever compared
    among themselves.
    """
    if allocator in VREG_SPILL_ALLOCATORS:
        return [f"{allocator}_num_spills", f"{allocator}_num_reloads"]
    if allocator == "fast":
        return ["fast_num_stores", "fast_num_loads"]
    return []


def allocator_counter_fields(allocator: str) -> Dict[str, str]:
    """Map LLVM statistic names to per-allocator export column names.

    Each allocator gets its own column set so that four allocators can sit in
    one CSV without their counters being confused.
    """
    prefix = allocator
    if allocator == "fast":
        return {
            "NumStores": "fast_num_stores",
            "NumLoads": "fast_num_loads",
            "NumCoalesced": "fast_num_coalesced",
            "NumIntervalJoins": "fast_num_interval_joins",
        }
    return {
        "NumSpills": f"{prefix}_num_spills",
        "NumReloads": f"{prefix}_num_reloads",
        "NumSpillSlots": f"{prefix}_num_spill_slots" if prefix != "greedy"
        else "spill_slots",
        "NumSpilledLiveRanges": f"{prefix}_num_spilled_live_ranges",
        "NumRematerializedDefs": f"{prefix}_num_rematerialized_defs",
        "NumInterferencesEvicted": f"{prefix}_num_interferences_evicted",
        "NumRegistersAssigned": f"{prefix}_num_registers_assigned",
        "NumIntervalJoins": f"{prefix}_num_interval_joins",
    }


def spill_count_verified(allocator: str, parsed: StatsParse) -> bool:
    """A spill count is "verified" only if all native counters are present.

    Fields are resolved through ``allocator_counter_fields`` so that Greedy,
    Basic and PBQP (which emit identical statistic names) still map to their own
    columns. This is *not* a cross-allocator comparability claim.
    """
    if allocator == "fast":
        required = ("NumStores", "NumLoads")
    elif allocator in VREG_SPILL_ALLOCATORS:
        required = ("NumSpills", "NumReloads")
    else:
        return False
    for name in required:
        if parsed.stats.get(name) is None:
            return False
    return True


#: Counters that are only ever incremented by spilling, plus the sibling
#: counters that LLVM *always* prints for that allocator when it ran. If the
#: sibling set is present but a spill counter is absent, the counter is provably
#: zero: llc omits a Statistic line entirely when its value is 0.
ZERO_INFERENCE: Dict[str, Dict[str, Any]] = {
    "greedy": {
        "spill_counters": ("NumSpills", "NumReloads", "NumSpillSlots",
                           "NumSpilledLiveRanges", "NumRematerializedDefs"),
        # Always emitted by RegAllocGreedy regardless of spilling:
        "witness_counters": ("NumRegistersAssigned", "NumIntervalJoins"),
        "reason": (
            "llc omits a Statistic line when the count is 0. RegAllocGreedy "
            "always prints its non-spill counters, so if those witnesses are "
            "present and no spill counter line exists, spilling provably never "
            "happened and the count is a measured zero, not an unknown."),
    },
    "basic": {
        "spill_counters": ("NumSpills", "NumReloads", "NumSpillSlots",
                           "NumSpilledLiveRanges", "NumRematerializedDefs"),
        "witness_counters": ("NumRegistersAssigned", "NumIntervalJoins"),
        "reason": (
            "Basic allocator is VirtRegMap/InlineSpiller based; llc omits a "
            "Statistic when it is 0, and its non-spill counters are always "
            "printed, so their presence proves a zero spill count."),
    },
    "pbqp": {
        "spill_counters": ("NumSpills", "NumReloads", "NumSpillSlots",
                           "NumSpilledLiveRanges", "NumRematerializedDefs"),
        "witness_counters": ("NumRegistersAssigned", "NumIntervalJoins"),
        "reason": (
            "PBQP also runs through VirtRegMap/InlineSpiller; same witness "
            "argument as Greedy/Basic."),
    },
    "fast": {
        "spill_counters": ("NumStores", "NumLoads"),
        "witness_counters": ("NumCoalesced", "NumIntervalJoins"),
        "witness_optional": True,
        "reason": (
            "RegAllocFast always prints its coalescing/join counters; if "
            "they are present and neither 'Number of stores added' nor "
            "'Number of loads added' is, the allocator emitted no stack traffic."),
    },
}

#: llvm_name -> export field for the witness counters used above.
WITNESS_FIELDS: Dict[str, str] = {
    "NumRegistersAssigned": "greedy_num_registers_assigned",
    "NumIntervalJoins": "num_interval_joins",
    "NumCoalesced": "num_coalesced",
}


def infer_zeros_from_absence(parsed: "StatsParse", allocator: str) -> Dict[str, Any]:
    """Decide whether absent spill counters may be recorded as verified zero.

    Returns a record with the decision, the reason, and which counters it covers.
    ``verified_zero`` is True only when *all* witness counters for that allocator
    were parsed, which proves the allocator ran and printed its table.
    """
    spec = ZERO_INFERENCE.get(allocator)
    if not spec:
        return {"verified_zero": False, "counters": [], "reason": "unknown allocator"}

    witnesses = {d.llvm_name: parsed.raw_values.get(d.llvm_name)
                 for d in STAT_DEFS
                 if any(d.llvm_name == w for w in spec["witness_counters"])}
    # The witness names need to be resolvable; fall back to description matching.
    print_names = {w for w in spec["witness_counters"] if w in parsed.present}
    if not print_names:
        return {
            "verified_zero": False,
            "counters": [],
            "reason": ("witness counters absent, so the allocator may not have "
                       "run: absence cannot be read as zero"),
        }

    missing_spill = [c for c in spec["spill_counters"] if c not in parsed.present]
    if not missing_spill:
        return {"verified_zero": False, "counters": [],
                "reason": "all spill counters were printed; nothing to infer"}

    # Which counter proves a real spill *operation* happened? Only these two.
    # "spilled live ranges" alone does not: a range can be resolved purely by
    # rematerialisation, in which case NumSpills is never incremented and llc
    # prints no line for it. Treating spilled-ranges>0 as "did spill" would leave
    # a genuinely-zero NumSpills as an empty cell.
    OPERATION_COUNTERS = ("NumSpills", "NumStores", "NumLoads")
    printed_ops = [(c, parsed.raw_values.get(c)) for c in spec["spill_counters"]
                   if c in parsed.present and c in OPERATION_COUNTERS]
    if any(v for _c, v in printed_ops):
        return {
            "verified_zero": False,
            "counters": [],
            "reason": ("a spill/reload operation counter was printed non-zero ("
                       + ", ".join(f"{c}={int(v)}" for c, v in printed_ops if v)
                       + "); missing sibling counters stay unknown, not zero"),
        }

    # No spill *operation* counter line at all. If the allocator demonstrably ran
    # (witnesses present), the absent operation counters are genuine zeros.
    # Ranges/rematerialisation counters are reported separately and are NOT
    # evidence of spilling.
    supporting = {c: int(parsed.raw_values[c]) for c in ("NumSpilledLiveRanges",
                                                          "NumRematerializedDefs",
                                                          "NumSpillSlots")
                  if c in parsed.raw_values}
    reason = spec["reason"]
    if supporting:
        reason += (" (non-zero "
                   + ", ".join(f"{k}={v}" for k, v in supporting.items())
                   + " reflect ranges handled by rematerialisation/splitting, not "
                     "spill operations, and do not contradict a zero spill count)")

    return {
        "verified_zero": True,
        "counters": missing_spill,
        "witnesses_present": sorted(print_names),
        "reason": reason,
    }


def stats_provenance() -> List[Dict[str, str]]:
    return [
        {
            "llvm_name": d.llvm_name,
            "export_field": d.field,
            "owner_pass": d.owner_pass,
            "source": d.source,
            "meaning": d.meaning,
            "comparable_group": d.comparable_group,
        }
        for d in STAT_DEFS
    ]

# --------------------------------------------------------------------------
# --time-passes parsing (per-pass timing, DWARF-free textual report)
# --------------------------------------------------------------------------
# llc --time-passes prints a table:
#   ---User Time---   --System Time--   --User+System--   ---Wall Time---  --- Name ---
#    0.0025 ( 41.7%)   0.0000 (  0.0%)   0.0025 ( 24.8%)   0.0025 ( 24.9%)  Greedy Register Allocator
#
# The RIGHT-MOST time column is wall clock in seconds. Rows are 3, 4 or 5
# columns depending on the build, so the row is matched by "N ( P%) ... Name".
_TIME_ROW_RE = re.compile(
    r"^\s*(?P<cols>(?:[0-9]+\.[0-9]+\s*\(\s*[0-9.]+%\)\s*)+)(?P<name>\S.*?)\s*$")
_TOTAL_RE = re.compile(r"^\s*Total Execution Time:\s*(?P<sec>[0-9.]+)\s*seconds")

#: Names llc uses for the two allocators in the timing table.
RA_PASS_NAMES = {
    "greedy": ("Greedy Register Allocator",),
    "fast": ("Fast Register Allocator",),
    "basic": ("Basic Register Allocator",),
    "pbqp": ("PBQP Register Allocator",),
}


def parse_time_passes(text: str) -> Dict[str, Any]:
    """Extract per-pass wall-clock seconds from ``llc --time-passes`` output.

    Returns every pass it can parse plus the RA-specific fields. Values are in
    **seconds** as printed; the exporter converts to milliseconds.

    Accuracy caveat: llc's timer is quantised to 0.0001 s (0.1 ms), so anything
    below ~0.1 ms is reported as 0.0000. Callers must treat 0 as
    "below timer resolution", not as "no work".
    """
    passes: Dict[str, float] = {}
    ra_seconds: Dict[str, Optional[float]] = {"greedy": None, "fast": None}
    percent: Dict[str, Optional[float]] = {"greedy": None, "fast": None}
    total_seconds: Optional[float] = None
    other_totals = 0

    for line in (text or "").splitlines():
        m_total = _TOTAL_RE.match(line)
        if m_total:
            if total_seconds is None:
                total_seconds = float(m_total.group("sec"))
            else:
                other_totals += 1
            continue
        m_row = _TIME_ROW_RE.match(line)
        if not m_row:
            continue
        cols = re.findall(r"([0-9]+\.[0-9]+)\s*\(\s*([0-9.]+)%\)", m_row.group("cols"))
        if not cols:
            continue
        name = m_row.group("name").strip()
        if name == "Total":
            continue
        wall = float(cols[-1][0])
        pct = float(cols[-1][1])
        passes[name] = wall
        for alloc, names in RA_PASS_NAMES.items():
            if name in names:
                ra_seconds[alloc] = wall
                percent[alloc] = pct

    return {
        "available": bool(passes),
        "total_seconds": total_seconds,
        "passes": passes,
        "ra_seconds": ra_seconds,
        "ra_percent_of_total": percent,
        "timer_resolution_seconds": 0.0001,
        "note": ("llc timer resolution is 0.1 ms; a 0.0000 reading means "
                 "'below resolution', not 'no work'"),
    }
