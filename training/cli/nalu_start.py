#!/usr/bin/env python3
"""Starts `nalu` and `nalu-obl`, and keeps a copy that is known to work.

Several agents edit this folder. When the files have changed, the changed CLI must first start by itself; if it
cannot, the last working copy is used and the user is told which edit broke it. Unchanged files cost a few milliseconds.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

CLI = Path(__file__).resolve().parent
GOOD = CLI.parent / ".cli-last-good"  # beside cli/, so paths worked out from the files still hold
HUB = CLI.parent / "assist" / "uncensored_teachers" / "teacher_hub.py"
MAIN = {"nalu": "nalu_cli.py", "nalu-obl": "nalu-obl"}


def files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.is_file() and (p.suffix == ".py" or p.name == "nalu-obl"))


def signature() -> str:
    seen = [(p.name, st.st_mtime_ns, st.st_size) for p in [*files(CLI), HUB] if p.exists() for st in [p.stat()]]
    return hashlib.sha256(repr(seen).encode()).hexdigest()


def fault(folder: Path) -> str:
    """Why the CLI in this folder does not start, or nothing when it does."""
    for name in MAIN.values():
        try:
            run = subprocess.run([sys.executable, "-B", str(folder / name), "--help"], capture_output=True, text=True, timeout=45, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            return f"{name}: {exc}"
        if run.returncode or "usage:" not in run.stdout:
            return f"{name}: {(run.stderr.strip().splitlines() or ['it stopped without a word'])[-1][:200]}"
    return ""


def keep(sig: str) -> None:
    new = GOOD.with_name(f"{GOOD.name}.{os.getpid()}")
    new.mkdir()
    for p in files(CLI):
        shutil.copy2(p, new / p.name)
    (new / "signature").write_text(sig)
    old = GOOD.with_name(f"{GOOD.name}.old.{os.getpid()}")
    if GOOD.exists():
        GOOD.rename(old)
    new.rename(GOOD)
    shutil.rmtree(old, ignore_errors=True)


def choose() -> Path:
    try:
        sig = signature()
        if (GOOD / "signature").is_file() and (GOOD / "signature").read_text() == sig:
            return CLI
        why = fault(CLI)
        if not why:
            if signature() == sig:  # nobody saved a file in the meantime
                keep(sig)
            return CLI
        if GOOD.is_dir() and not fault(GOOD):
            sys.stderr.write(f"  A recent edit broke the CLI, so this is the last working copy.\n  {why}\n\n")
            return GOOD
    except OSError:
        pass
    return CLI


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in MAIN else "nalu"
    os.execv(sys.executable, [sys.executable, "-B", str(choose() / MAIN[name]), *sys.argv[2:]])
