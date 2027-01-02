#!/usr/bin/env python3
"""Cross-platform Python entry point for `nalu-obl` console script (macOS, Windows, Linux)."""
from __future__ import annotations

from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import os
from pathlib import Path
import sys


def _configure_stdio() -> None:
    if os.name == "nt":
        os.environ.setdefault("PYTHONUTF8", "1")
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")
        for stream in (sys.stdout, sys.stderr):
            reconf = getattr(stream, "reconfigure", None)
            if callable(reconf):
                try:
                    reconf(encoding="utf-8", errors="replace")
                except Exception:
                    pass


def _find_obl_script(cli_dir: Path) -> Path:
    nalu_home = Path(os.environ.get("NALU_HOME") or (Path.home() / ".nalu"))
    candidates = (
        cli_dir / "nalu-obl",
        nalu_home / "cli" / "nalu-obl",
        Path(sys.prefix) / "share" / "nalu-cli" / "nalu-obl",
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    raise FileNotFoundError(
        f"Could not find 'nalu-obl' script next to {cli_dir}. "
        "Reinstall with `pip install --force-reinstall ./training/cli` or run the platform installer."
    )


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    cli_dir = Path(__file__).resolve().parent
    teachers_dir = cli_dir.parent / "assist" / "uncensored_teachers"
    for p in (cli_dir, teachers_dir):
        if p.is_dir() and str(p) not in sys.path:
            sys.path.insert(0, str(p))
    obl_path = _find_obl_script(cli_dir)
    loader = SourceFileLoader("nalu_obl_entry", str(obl_path))
    spec = spec_from_loader(loader.name, loader)
    if spec is None:
        raise RuntimeError(f"Could not load {obl_path}")
    mod = module_from_spec(spec)
    loader.exec_module(mod)
    return int(mod.main(argv))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("")
        raise SystemExit(130)
