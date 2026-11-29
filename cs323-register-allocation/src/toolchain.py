"""Shared toolchain discovery, probing and process helpers.

Everything here is *evidence based*: a capability is reported as available only
after it was actually exercised successfully on this machine.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "config" / "experiment.json"
DATA_DIR = PROJECT_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
EXPORT_DIR = DATA_DIR / "exports"

# Versioned binary names we are willing to fall back to, newest first.
VERSIONED_FALLBACKS = {
    "clang": [f"clang-{v}" for v in range(22, 12, -1)],
    "llc": [f"llc-{v}" for v in range(22, 12, -1)],
    "llvm-size": [f"llvm-size-{v}" for v in range(22, 12, -1)],
    "clang++": [f"clang++-{v}" for v in range(22, 12, -1)],
}


@dataclass
class ProcResult:
    argv: List[str]
    returncode: int
    stdout: str
    stderr: str
    wall_ms: float
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    def as_dict(self) -> Dict[str, Any]:
        return {
            "argv": self.argv,
            "returncode": self.returncode,
            "wall_ms": round(self.wall_ms, 3),
            "timed_out": self.timed_out,
        }


def run(
    argv: Sequence[str],
    cwd: Optional[Path] = None,
    timeout: float = 120.0,
    stdin_text: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
) -> ProcResult:
    """Run a command, never raise on non-zero exit, measure wall clock."""
    argv = [str(a) for a in argv]
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    start = time.perf_counter()
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            input=stdin_text,
            env=full_env,
        )
        wall_ms = (time.perf_counter() - start) * 1000.0
        return ProcResult(argv, proc.returncode, proc.stdout, proc.stderr, wall_ms)
    except FileNotFoundError as exc:
        wall_ms = (time.perf_counter() - start) * 1000.0
        return ProcResult(argv, 127, "", f"FileNotFoundError: {exc}", wall_ms)
    except subprocess.TimeoutExpired as exc:
        wall_ms = (time.perf_counter() - start) * 1000.0
        out = exc.stdout or ""
        err = (exc.stderr or "") + f"\n[timeout after {timeout}s]"
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        return ProcResult(argv, -1, out, err, wall_ms, timed_out=True)


def find_tool(
    name: str,
    extra_dirs: Sequence[str] = (),
    explicit: Optional[str] = None,
) -> Optional[str]:
    """Locate a tool: explicit override -> PATH -> extra dirs -> versioned names."""
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_file():
            return str(p)
        found = shutil.which(explicit)
        if found:
            return found
        return None

    found = shutil.which(name)
    if found:
        return found

    for d in extra_dirs:
        candidate = Path(d).expanduser() / name
        if candidate.is_file():
            return str(candidate)
        if candidate.with_suffix(".exe").is_file():
            return str(candidate.with_suffix(".exe"))

    for alt in VERSIONED_FALLBACKS.get(name, []):
        found = shutil.which(alt)
        if found:
            return found
        for d in extra_dirs:
            candidate = Path(d).expanduser() / alt
            if candidate.is_file():
                return str(candidate)

    return None


VERSION_RE = re.compile(r"version\s+(\d+)\.(\d+)\.(\d+)", re.IGNORECASE)
SIMPLE_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def parse_version(text: str) -> Optional[Tuple[int, int, int]]:
    m = VERSION_RE.search(text or "")
    if not m:
        m = SIMPLE_VERSION_RE.search(text or "")
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


@dataclass
class ToolInfo:
    name: str
    path: Optional[str] = None
    version_text: str = ""
    version: Optional[Tuple[int, int, int]] = None
    probe_error: str = ""

    @property
    def major(self) -> Optional[int]:
        return self.version[0] if self.version else None

    @property
    def available(self) -> bool:
        return self.path is not None

    @property
    def assertions_enabled(self) -> Optional[bool]:
        """Whether this build has LLVM assertions on.

        This is not cosmetic: `llc -stats` exists ONLY in an asserts-enabled
        build, and a release build silently produces no statistics at all (it
        still exits 0). Exposing it as a parsed boolean means a reader never has
        to grep the version text to know whether the spill counters can be
        trusted.

        Returns None when the version text does not say, so "unknown" stays
        distinguishable from "off".
        """
        text = (self.version_text or "").lower()
        if "with assertions" in text or "assertions enabled" in text:
            return True
        # A distro-packaged clang prints "Ubuntu clang version ..." / "Debian
        # clang version ..." and never enables LLVM assertions. This is a
        # documented heuristic, not a guess: distro clang packages are release
        # builds by policy.
        if "ubuntu clang version" in text or "debian clang version" in text:
            return False
        if "release build" in text or "optimized build" in text:
            # llc prints "Optimized build." for release and
            # "Optimized build with assertions." for asserts builds, so reaching
            # here after the check above means assertions are off.
            return False
        return None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "version_text": self.version_text.strip(),
            "version": ".".join(map(str, self.version)) if self.version else None,
            "major": self.major,
            "available": self.available,
            "assertions_enabled": self.assertions_enabled,
            "probe_error": self.probe_error,
        }


def inspect_tool(name: str, extra_dirs: Sequence[str] = (), explicit: Optional[str] = None) -> ToolInfo:
    path = find_tool(name, extra_dirs, explicit)
    info = ToolInfo(name=name, path=path)
    if not path:
        info.probe_error = "not found on PATH, extra_search_dirs, or versioned fallbacks"
        return info
    res = run([path, "--version"], timeout=60)
    if not res.ok:
        info.probe_error = (res.stderr or res.stdout).strip()[:500]
        return info
    info.version_text = res.stdout or res.stderr
    info.version = parse_version(info.version_text)
    if info.version is None:
        info.probe_error = "could not parse version from --version output"
    return info


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    p = Path(path) if path else CONFIG_PATH
    with open(p, "r", encoding="utf-8") as fh:
        return json.load(fh)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, indent=2, sort_keys=False, ensure_ascii=False)
        fh.write("\n")


def read_json(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def utc_stamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def run_stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%S", time.localtime())


def is_wsl() -> bool:
    try:
        with open("/proc/version", "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read().lower()
        return "microsoft" in text or "wsl" in text
    except OSError:
        return False


def cpu_model() -> str:
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


LLC_BASELINE_MINIMAL_IR = """\
define i64 @cs323_baseline(i64 %a) {
  %b = add i64 %a, 1
  ret i64 %b
}
"""


def measure_llc_baseline(llc: str, workdir: Path, samples: int = 15) -> Dict[str, Any]:
    """Measure the fixed cost of starting an ``llc`` process.

    A toolchain has an irreducible per-invocation cost (process creation, ELF
    loading, static initialisation, target registration). That cost is part of
    ``llc_wall_ms`` but has nothing to do with the input, so it is measured
    separately on a two-instruction module and exported alongside the timings.
    Subtracting it is left to the analyst; this function only provides evidence.

    Returns median/min/max in milliseconds, or ``available: False`` with a
    reason -- never a fabricated number.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    ir = workdir / "_llc_baseline.ll"
    ir.write_text(LLC_BASELINE_MINIMAL_IR, encoding="utf-8")
    times: List[float] = []
    for _ in range(max(3, samples)):
        res = run([llc, "-O=0", "-filetype=obj", "-o",
                   str(workdir / "_llc_baseline.o"), str(ir)], timeout=120)
        if not res.ok:
            return {"available": False, "median_ms": None, "min_ms": None,
                    "max_ms": None, "samples": [],
                    "error": (res.stderr or res.stdout).strip()[:300]}
        times.append(round(res.wall_ms, 4))
    ordered = sorted(times)
    mid = len(ordered) // 2
    median = (ordered[mid] if len(ordered) % 2
              else 0.5 * (ordered[mid - 1] + ordered[mid]))
    return {
        "available": True,
        "median_ms": round(median, 4),
        "min_ms": ordered[0],
        "max_ms": ordered[-1],
        "samples": times,
        "command": f"{llc} -O=0 -filetype=obj <2-instruction .ll>",
        "meaning": "fixed llc process start-up cost, independent of the input module",
        "error": "",
    }


def git_commit(root: Path = PROJECT_ROOT) -> Optional[str]:
    res = run(["git", "-C", str(root), "rev-parse", "HEAD"], timeout=30)
    if res.ok and res.stdout.strip():
        return res.stdout.strip()
    return None


def target_with_override(config: Dict[str, Any], override: Optional[Dict[str, Any]]
                         ) -> Dict[str, Any]:
    """Return the target block, optionally replaced by an ablation variant.

    The main matrix always uses ``config["target"]``; the register-file ablation
    passes its own triple/cpu so the two never contaminate each other in the CSV.
    """
    target = dict(config["target"])
    if override:
        for key in ("triple", "cpu", "features"):
            if key in override:
                target[key] = override[key]
        target["pin_target"] = True
    return target


def environment_snapshot(
    tools: Dict[str, ToolInfo],
    config: Dict[str, Any],
    target: Dict[str, Any],
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    rel = run(["uname", "-r"], timeout=30)
    mach = run(["uname", "-m"], timeout=30)
    snap: Dict[str, Any] = {
        "timestamp_utc": utc_stamp(),
        "os": {
            "platform": platform.platform(),
            "system": platform.system(),
            "release": platform.release(),
            "kernel": rel.stdout.strip() if rel.ok else "unknown",
            "is_wsl": is_wsl(),
            "python": sys.version.split()[0],
            "python_executable": sys.executable,
        },
        "cpu": {
            "architecture": mach.stdout.strip() if mach.ok else platform.machine(),
            "model": cpu_model(),
            "logical_cpus": os.cpu_count(),
        },
        "tools": {k: v.as_dict() for k, v in tools.items()},
        "target": target,
        "optimization_flags": {
            "clang_ir": config["ir_generation"]["clang_opt"],
            "clang_extra_flags": config["ir_generation"].get("extra_flags", []),
            "llc": f"-O={config['codegen']['llc_opt']}",
            "lto": "disabled",
        },
        "config_snapshot": config,
        "git_commit": git_commit(),
    }
    if extra:
        snap.update(extra)
    return snap


def flag_probe(exe: str, args: Sequence[str], timeout: float = 60.0, cwd: Optional[Path] = None) -> Dict[str, Any]:
    """Probe a single llc/compiler flag; returns evidence, never raises."""
    res = run([exe, *args], timeout=timeout, cwd=cwd)
    return {
        "argv": res.argv,
        "returncode": res.returncode,
        "ok": res.ok,
        "stderr_head": (res.stderr or "").strip().splitlines()[:6],
        "stdout_head": (res.stdout or "").strip().splitlines()[:6],
    }


def parse_size_text_sections(text: str) -> Optional[int]:
    """Sum sizes of .text / .text.* sections from SysV (-A) output.

    llvm-size -A columns:  <name> <size> <addr>
    GNU size -A columns:   <name> <size> <addr>
    """
    total = 0
    found = False
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith(".text"):
            try:
                total += int(parts[1], 0)
                found = True
            except ValueError:
                continue
    return total if found else None


def parse_size_default_text(text: str) -> Optional[int]:
    """Parse GNU size / llvm-size default table (text column)."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    for idx, line in enumerate(lines):
        if line.split()[:1] and line.split()[0].lower() == "text":
            for data_line in lines[idx + 1:]:
                parts = data_line.split()
                if len(parts) >= 1 and parts[0].isdigit():
                    return int(parts[0])
    return None


def text_section_bytes(size_tool: Optional[str], obj: Path) -> Optional[int]:
    """Best-effort machine-code size. Returns None when no tool/reading works."""
    if size_tool:
        res = run([size_tool, "-A", str(obj)], timeout=60)
        if res.ok:
            val = parse_size_text_sections(res.stdout)
            if val is not None:
                return val
        res = run([size_tool, str(obj)], timeout=60)
        if res.ok:
            return parse_size_default_text(res.stdout)
    if shutil.which("size"):
        res = run(["size", "-A", str(obj)], timeout=60)
        if res.ok:
            val = parse_size_text_sections(res.stdout)
            if val is not None:
                return val
        res = run(["size", str(obj)], timeout=60)
        if res.ok:
            return parse_size_default_text(res.stdout)
    return None