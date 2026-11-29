"""Machine-level pressure evidence from pre-register-allocation MIR.

Verification levels (recorded verbatim in the export):

``none``
    No MIR could be exported. ``measured_pressure`` stays NULL.
``vreg_count``
    Only the number of distinct virtual register definitions in the function was
    counted. This is a *lower bound on name count*, not a peak. Used only as a
    sanity signal; ``pressure_verified`` stays FALSE.
``mir_liveness``
    A standard backward dataflow live-variable analysis was run on the MIR CFG
    (block-level live-in/live-out), then each block was walked using its
    live-out set to obtain the maximum number of simultaneously live virtual
    registers of the dominant register class. Units: **live virtual registers at
    a program point**, per register class. ``pressure_verified`` is TRUE only
    for this level, and ``pressure_method`` records the algorithm.

Important: vreg count != peak pressure, and C source variables are never used as
pressure evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

LEVEL_NONE = "none"
LEVEL_VREG_COUNT = "vreg_count"
LEVEL_LIVENESS = "mir_liveness"

# MIR prefixes a def with modifiers such as "renamable", "undef", "killed",
# "dead", "early-clobber", or "implicit-def". They must not hide the def, or the
# vreg looks permanently live and pressure is overestimated.
_DEF_MODIFIERS = (r"(?:(?:renamable|undef|killed|dead|early-clobber|internal|"
                  r"implicit-def|implicit)\s+)*")
_REG_DEF_RE = re.compile(
    rf"^\s*{_DEF_MODIFIERS}(?P<reg>[%$][-\w.]+):(?P<cls>[A-Za-z0-9_]+)\s*=")
_REG_ANY_RE = re.compile(r"([%$][-\w.]+):([A-Za-z0-9_]+)")
# Real MIR layout -- two variants must both work:
#   * module form (stop-after/stop-before): "name:  f" + "body: |" + "  bb.0:"
#   * function form (-print-before/after):  "# Machine code for function f:"
#     followed by "bb.0:\t..." flush-left and instructions prefixed with "NNB\t"
# Block header in either layout, optionally with a byte offset and an
# "(%ir-block.N)" annotation:  "  bb.0.entry:"  /  "0B\tbb.0 (%ir-block.2):"
_BLOCK_RE = re.compile(
    r"^\s*(?:\d+B\s+)?(?P<name>bb\.[^\s(]+)\s*(?:\([^)]*\))?\s*:\s*$"
)
_SUCC_RE = re.compile(r"^\s*successors:\s*(?P<list>.+)$")
_NAME_RE = re.compile(r"^name:\s+(?P<name>[-\w.$]+)\s*$")
_FUNC_HDR_RE = re.compile(r"^#\s+Machine code for function\s+(?P<name>[-\w.$]+)\s*:")
_FUNC_END_RE = re.compile(r"^#\s+End machine code for function")
_BODY_RE = re.compile(r"^body:\s*\|?\s*$")
_INSTR_START = re.compile(r"^\s{2,}(?P<op>[A-Za-z_][A-Za-z0-9_.]*)\b")
# "11888B\t  $rax = COPY ..." -- byte-offset column of the function form.
_INSTR_ADDR_RE = re.compile(r"^\d+B\s+")

SKIP_OPS = {"bb.", "successors:", "liveins:", "frame-setup", "frame-destroy"}


@dataclass
class MirFunction:
    name: str
    blocks: Dict[str, List[str]] = field(default_factory=dict)
    block_order: List[str] = field(default_factory=list)
    successors: Dict[str, List[str]] = field(default_factory=dict)


def parse_mir(text: str) -> List[MirFunction]:
    """Extract machine functions and their instruction text per basic block."""
    funcs: List[MirFunction] = []
    state = {"cur": None, "block": None, "in_body": False}

    def close() -> None:
        cur = state["cur"]
        if cur is not None and cur.blocks:
            funcs.append(cur)
        state["cur"] = None
        state["block"] = None

    for raw in text.splitlines():
        line = raw.rstrip()

        m_hdr = _FUNC_HDR_RE.match(line)
        if m_hdr:
            close()
            state["cur"] = MirFunction(name=m_hdr.group("name"))
            state["in_body"] = True
            continue
        if _FUNC_END_RE.match(line):
            close()
            state["in_body"] = False
            continue

        m_name = _NAME_RE.match(line)
        if m_name:
            close()
            state["cur"] = MirFunction(name=m_name.group("name"))
            state["in_body"] = False
            continue

        cur = state["cur"]
        if cur is None:
            continue
        if not state["in_body"]:
            if _BODY_RE.match(line):
                state["in_body"] = True
            continue

        stripped = line.strip()
        m_block = _BLOCK_RE.match(line)
        if m_block and not stripped.startswith(("liveins", "successors")):
            name = m_block.group("name")
            state["block"] = name
            cur.block_order.append(name)
            cur.blocks[name] = []
            continue
        block = state["block"]
        if block is None:
            continue

        succ = _SUCC_RE.match(line)
        if succ:
            cur.successors[block] = [
                s.strip().split("(")[0].lstrip("%")
                for s in succ.group("list").split(",") if s.strip()
            ]
            continue
        cur.blocks[block].append(_INSTR_ADDR_RE.sub("", line))

    close()
    return funcs


#: x86 register classes that alias the same physical registers -> one pressure set.
_CLASS_FAMILY = {
    "gr8": "GR", "gr16": "GR", "gr32": "GR", "gr64": "GR",
    "gr8_nop": "GR", "gr16_nop": "GR", "gr32_nop": "GR", "gr64_nop": "GR",
    "gr8_nosp": "GR", "gr16_nosp": "GR", "gr32_nosp": "GR", "gr64_nosp": "GR",
    "gr32_with_sub_8bit": "GR", "gr64_with_sub_8bit": "GR",
}


def canonical_reg(reg: str) -> str:
    """Strip a sub-register suffix: ``%446.sub_32bit`` and ``%446`` are one vreg."""
    base = reg.split(".", 1)[0]
    return base


def class_family(cls: str) -> str:
    return _CLASS_FAMILY.get(cls, cls)


def _vregs_in(line: str) -> Set[Tuple[str, str]]:
    """Virtual registers referenced on a line, as (canonical reg, class family)."""
    out: Set[Tuple[str, str]] = set()
    for m in _REG_ANY_RE.finditer(line):
        reg, cls = m.group(1), m.group(2)
        if reg.startswith("%"):
            out.add((canonical_reg(reg), class_family(cls)))
    return out


def _is_instruction(line: str) -> bool:
    """True for a real MIR instruction line.

    Accepts both opcode-first lines (``CMP64rr %1, %2``) and register-def lines
    (``%446:gr64 = ADD64rr ...``), which are the ones that actually define values.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith((";", "#", "//")):
        return False
    head = stripped.split()[0]
    if head.startswith(("liveins", "successors", "predecessors", "frame-setup")):
        return False
    if head in SKIP_OPS or head.startswith("bb."):
        return False
    if stripped.startswith(("Frame Objects:", "Frame", "callSites")):
        return False
    return bool(re.match(r"^(?:[A-Za-z_][A-Za-z0-9_.]*|[%][-\w.]+(?::[A-Za-z0-9_]+)?)", stripped))


def _use_def(line: str) -> Tuple[Set[Tuple[str, str]], Set[Tuple[str, str]]]:
    """Approximate MIR use/def sets (defs are targets, uses are everything else)."""
    m = _REG_DEF_RE.match(line)
    allregs = _vregs_in(line)
    defs: Set[Tuple[str, str]] = set()
    if m:
        defs.add((canonical_reg(m.group("reg")), class_family(m.group("cls"))))
    uses = {r for r in allregs if r not in defs}
    return uses, defs


#: Instructions that materialise an immediate constant into a register.
_IMMEDIATE_DEF_RE = re.compile(r"(MOV64ri|MOV32ri|MOV64ri32|MOV32ri64)")


def constant_materialised_vregs(func: MirFunction) -> Set[Tuple[str, str]]:
    """Virtual registers whose *only* definition is immediate materialisation.

    LLVM hoists loop-invariant constants into registers, which raises measured
    pressure for reasons unrelated to the program's live-variable structure. Those
    vregs are identifiable in MIR: defined by ``MOV64ri``/``MOV32ri``. A vreg that
    is *also* defined elsewhere is a real value and is excluded from this set.
    """
    only_imm: Dict[Tuple[str, str], bool] = {}
    for lines in func.blocks.values():
        for line in lines:
            if not _is_instruction(line):
                continue
            m = _REG_DEF_RE.match(line)
            if not m:
                continue
            reg = (canonical_reg(m.group("reg")), class_family(m.group("cls")))
            is_imm = bool(_IMMEDIATE_DEF_RE.search(line))
            prev = only_imm.get(reg)
            only_imm[reg] = is_imm if prev is None else (prev and is_imm)
    return {reg for reg, imm_only in only_imm.items() if imm_only}


def liveness_peak_pressure(func: MirFunction,
                           exclude: Optional[Set[Tuple[str, str]]] = None
                           ) -> Dict[str, object]:
    """Backward live-variable dataflow over the MIR CFG.

    Returns peak simultaneously-live virtual registers per register class and
    the program point (block + instruction index) where the peak occurs.
    """
    block_use: Dict[str, Set[Tuple[str, str]]] = {}
    block_def: Dict[str, Set[Tuple[str, str]]] = {}
    for bname, lines in func.blocks.items():
        uses: Set[Tuple[str, str]] = set()
        defs: Set[Tuple[str, str]] = set()
        for line in lines:
            if not _is_instruction(line):
                continue
            u, d = _use_def(line)
            uses |= (u - defs)
            defs |= d
        block_use[bname] = uses
        block_def[bname] = defs

    live_in: Dict[str, Set[Tuple[str, str]]] = {b: set() for b in func.blocks}
    live_out: Dict[str, Set[Tuple[str, str]]] = {b: set() for b in func.blocks}

    changed = True
    iterations = 0
    while changed and iterations < 500:
        changed = False
        iterations += 1
        # Reverse block order usually converges faster.
        for bname in reversed(func.block_order):
            succs = func.successors.get(bname, [])
            out: Set[Tuple[str, str]] = set()
            for s in succs:
                out |= live_in.get(s, set())
            new_in = block_use[bname] | (out - block_def[bname])
            if new_in != live_in[bname] or out != live_out[bname]:
                live_in[bname] = new_in
                live_out[bname] = out
                changed = True

    peak_by_class: Dict[str, int] = {}
    peak_site: Dict[str, Tuple[str, int]] = {}
    # Excluded vregs are removed from the live sets themselves, not merely from
    # the counter, so they cannot keep a slot in the peak measurement.
    live_in = ({b: (s - exclude) for b, s in live_in.items()}
               if exclude else live_in)
    live_out = ({b: (s - exclude) for b, s in live_out.items()}
                if exclude else live_out)
    for bname in func.block_order:
        live = set(live_out[bname])
        lines = func.blocks[bname]
        for idx in range(len(lines) - 1, -1, -1):
            line = lines[idx]
            if not _is_instruction(line):
                continue
            uses, defs = _use_def(line)
            live = (live - defs) | uses
            # Re-apply the exclusion: `uses` can reintroduce an excluded vreg
            # after its defining instruction has been passed.
            if exclude:
                live -= exclude
            counts: Dict[str, int] = {}
            for _reg, cls in live:
                counts[cls] = counts.get(cls, 0) + 1
            for cls, cnt in counts.items():
                if cnt > peak_by_class.get(cls, 0):
                    peak_by_class[cls] = cnt
                    peak_site[cls] = (bname, idx)

    if not peak_by_class:
        return {
            "available": False,
            "peak_by_class": {},
            "peak_registers": None,
            "dominant_class": None,
            "peak_site": None,
            "iterations": iterations,
            "blocks": len(func.blocks),
        }

    dominant = max(peak_by_class, key=lambda c: peak_by_class[c])
    return {
        "available": True,
        "peak_by_class": peak_by_class,
        "peak_registers": peak_by_class[dominant],
        "dominant_class": dominant,
        "peak_site": list(peak_site[dominant]),
        "iterations": iterations,
        "blocks": len(func.blocks),
    }


def analyze_mir_file(path, prefer_function: str = "kernel") -> Dict[str, object]:
    """Full pressure evidence record for one MIR file."""
    from pathlib import Path

    p = Path(path)
    if not p.exists():
        return {
            "pressure_verified": False,
            "measured_pressure": None,
            "pressure_method": LEVEL_NONE,
            "pressure_confidence": "none",
            "pressure_units": None,
            "pressure_evidence_path": None,
            "detail": {},
            "notes": ["MIR file missing"],
        }
    text = p.read_text(encoding="utf-8", errors="replace")
    funcs = parse_mir(text)
    if not funcs:
        return {
            "pressure_verified": False,
            "measured_pressure": None,
            "pressure_method": LEVEL_NONE,
            "pressure_confidence": "none",
            "pressure_units": None,
            "pressure_evidence_path": str(p),
            "detail": {},
            "notes": ["no machine function found in MIR"],
        }
    func = next((f for f in funcs if f.name == prefer_function), funcs[0])

    all_vregs: Set[str] = set()
    class_count: Dict[str, int] = {}
    for lines in func.blocks.values():
        for line in lines:
            for reg, cls in _vregs_in(line):
                all_vregs.add(reg)
                class_count[cls] = class_count.get(cls, 0) + 1

    constants = constant_materialised_vregs(func)
    liveness = liveness_peak_pressure(func, exclude=constants)
    liveness_incl = liveness_peak_pressure(func)
    if liveness.get("available"):
        peak = liveness["peak_registers"]
        return {
            "pressure_verified": True,
            "measured_pressure": peak,
            "pressure_method": LEVEL_LIVENESS,
            "pressure_confidence": "dataflow",
            "pressure_units": (
                "simultaneously live virtual registers (dominant class), "
                "excluding immediate-constant materialisation"),
            "pressure_evidence_path": str(p),
            "detail": {
                "function": func.name,
                "vreg_count": len(all_vregs),
                "vreg_class_references": class_count,
                "live_peak_by_class": liveness["peak_by_class"],
                "dominant_class": liveness["dominant_class"],
                "peak_site": liveness["peak_site"],
                "dataflow_iterations": liveness["iterations"],
                "blocks": liveness["blocks"],
                "excluded_constant_vregs": len(constants),
                "pressure_including_constants": liveness_incl.get("peak_registers"),
                "algorithm": (
                    "backward live-variable dataflow on MIR CFG (block uses/defs, "
                    "live_out = union of successors' live_in, live_in = use | "
                    "(live_out - def)), then reverse walk per block tracking the live "
                    "set to find the maximum simultaneously-live virtual registers "
                    "per register class. Virtual registers whose only definition is "
                    "MOV64ri/MOV32ri (hoisted immediate constants) are excluded so "
                    "the number reflects program values, not constant materialisation."
                ),
            },
            "notes": [],
        }

    return {
        "pressure_verified": False,
        "measured_pressure": None,
        "pressure_method": LEVEL_VREG_COUNT,
        "pressure_confidence": "weak",
        "pressure_units": "distinct virtual registers (NOT peak pressure)",
        "pressure_evidence_path": str(p),
        "detail": {
            "function": func.name,
            "vreg_count": len(all_vregs),
            "vreg_class_references": class_count,
            "reason": "liveness analysis could not extract any live virtual register",
        },
        "notes": [
            "vreg count is not peak pressure; excluding from verified analysis",
        ],
    }