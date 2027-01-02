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


def _utf8_env() -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def files(folder: Path) -> list[Path]:
    found = [
        p for p in folder.iterdir()
        if p.is_file() and (p.suffix in (".py", ".json") or p.name == "nalu-obl")
    ]
    lang_dir = folder / "nalulang"
    if lang_dir.is_dir():
        found.extend(
            p for p in lang_dir.rglob("*.py")
            if p.is_file() and "__pycache__" not in p.parts
        )
    return sorted(found)


def signature() -> str:
    seen = [
        (str(p.relative_to(CLI)) if p.is_relative_to(CLI) else p.name, st.st_mtime_ns, st.st_size)
        for p in [*files(CLI), HUB]
        if p.exists()
        for st in [p.stat()]
    ]
    return hashlib.sha256(repr(seen).encode("utf-8")).hexdigest()


def fault(folder: Path) -> str:
    """Why the CLI in this folder does not start, or nothing when it does."""
    env = _utf8_env()
    for name in MAIN.values():
        entry = folder / name
        if not entry.is_file():
            return f"{name}: file not found"
        try:
            run = subprocess.run(
                [sys.executable, "-B", str(entry), "--help"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=45,
                stdin=subprocess.DEVNULL,
                env=env,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return f"{name}: {exc}"
        if run.returncode or "usage:" not in run.stdout.lower():
            return f"{name}: {(run.stderr.strip().splitlines() or ['it stopped without a word'])[-1][:200]}"
    return ""


def keep(sig: str) -> None:
    new = GOOD.with_name(f"{GOOD.name}.{os.getpid()}")
    old = GOOD.with_name(f"{GOOD.name}.old.{os.getpid()}")
    shutil.rmtree(new, ignore_errors=True)
    shutil.rmtree(old, ignore_errors=True)
    try:
        new.mkdir(parents=True, exist_ok=True)
        for p in files(CLI):
            dest = new / p.relative_to(CLI)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest)
        (new / "signature").write_text(sig, encoding="utf-8")
        if GOOD.exists():
            GOOD.rename(old)
        new.rename(GOOD)
    except OSError:
        shutil.rmtree(new, ignore_errors=True)
        # If GOOD was moved to old before new.rename failed, restore GOOD
        if not GOOD.exists() and old.exists():
            try:
                old.rename(GOOD)
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(old, ignore_errors=True)


def choose() -> Path:
    try:
        sig = signature()
        sig_file = GOOD / "signature"
        if sig_file.is_file() and sig_file.read_text(encoding="utf-8", errors="replace").strip() == sig:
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


def _run_windows(target: str, argv: list[str]) -> int:
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    proc = subprocess.Popen([sys.executable, "-B", target, *argv])
    while True:
        try:
            return int(proc.wait())
        except KeyboardInterrupt:
            # Let the child CLI handle Ctrl+C cleanly without printing a launcher traceback
            if proc.poll() is not None:
                return int(proc.returncode or 130)


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in MAIN else "nalu"
    target = str(choose() / MAIN[name])
    if os.name == "nt":
        raise SystemExit(_run_windows(target, sys.argv[2:]))
    os.execv(sys.executable, [sys.executable, "-B", target, *sys.argv[2:]])
