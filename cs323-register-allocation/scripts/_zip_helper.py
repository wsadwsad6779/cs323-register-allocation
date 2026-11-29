"""Zip create / verify / count helper for scripts/package_raw_evidence.sh.

Why this exists
---------------
`zip` and `unzip` are not installed on the reference machine, and adding them
would mean a system-level change. The project already requires Python 3, so the
archive is built with the standard library instead. That also lets the archive be
deterministic: timestamps and permissions are normalised so packaging the same
tree twice yields the same bytes, which makes the published SHA-256 meaningful.

Subcommands
-----------
    create <zip_path> <stage_dir> <root_name>
    verify <zip_path>
    count  <zip_path>

Exit code is 0 on success, non-zero with a message on stderr otherwise.
"""

from __future__ import annotations

import os
import stat
import sys
import zipfile
from pathlib import Path

#: Fixed timestamp so repeated packaging of the same tree is byte-identical.
_EPOCH = (2026, 1, 1, 0, 0, 0)


def _iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        if path.is_file():
            yield path


def create(zip_path: str, stage_dir: str, root_name: str) -> int:
    stage = Path(stage_dir)
    root = stage / root_name
    if not root.is_dir():
        print(f"error: staging root not found: {root}", file=sys.stderr)
        return 1

    out = Path(zip_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()

    total = 0
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED,
                         compresslevel=9) as zf:
        for path in _iter_files(stage):
            arcname = path.relative_to(stage).as_posix()
            info = zipfile.ZipInfo(arcname, date_time=_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            # 0644 for files, and keep directories traversable. Executables lose
            # their bit here on purpose: the archive is data, not a build output,
            # and a stable mode keeps the digest reproducible.
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            with open(path, "rb") as fh:
                zf.writestr(info, fh.read())
            total += 1
    print(f"archived {total} files -> {out}")
    return 0


def verify(zip_path: str) -> int:
    path = Path(zip_path)
    if not path.exists():
        print(f"error: archive not found: {path}", file=sys.stderr)
        return 1
    try:
        with zipfile.ZipFile(path) as zf:
            bad = zf.testzip()
            if bad is not None:
                print(f"error: corrupt member in archive: {bad}", file=sys.stderr)
                return 1
            names = zf.namelist()
    except zipfile.BadZipFile as exc:
        print(f"error: not a valid zip archive: {exc}", file=sys.stderr)
        return 1
    if not names:
        print("error: archive is empty", file=sys.stderr)
        return 1
    # A manifest is what makes the archive auditable; refuse a silent omission.
    if not any(n.endswith("MANIFEST.txt") for n in names):
        print("error: archive has no MANIFEST.txt", file=sys.stderr)
        return 1
    print(f"archive OK: {len(names)} entries, CRC verified")
    return 0


def count(zip_path: str) -> int:
    try:
        with zipfile.ZipFile(zip_path) as zf:
            n = sum(1 for name in zf.namelist() if not name.endswith("/"))
    except zipfile.BadZipFile as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(n)
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    cmd = argv[1]
    if cmd == "create" and len(argv) == 5:
        return create(argv[2], argv[3], argv[4])
    if cmd == "verify" and len(argv) == 3:
        return verify(argv[2])
    if cmd == "count" and len(argv) == 3:
        return count(argv[2])
    print(f"error: bad arguments for {cmd!r}", file=sys.stderr)
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))