"""Plain-English CLI entry point for `nalu lang` / `/lang`."""
from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
import shlex
import sys

from .ast_nodes import NaluLangError
from .bench_native import bench_vs_native
from .compiler import TARGETS, bench_file, build_file, check_source, run_file
from .deployer import EXAMPLES, PROVIDERS, deploy_project, init_project
from .fmt import format_file
from .ide_support import format_compare_table, install_ide_extension
from .lang_builder import STYLE_PRESETS, create_language, run_custom_language
from .test_runner import run_tests
from .tiny_engine import tiny_bench, tiny_plan
from .verifier import verify_file

_HELP_TEXT = """NaluLang v3 (.nalu) — readable, formally verified language with native AI speed & WebAssembly.

Commands:
  nalu lang init [folder] [--template train|app] [--name NAME]
      Create a clean starter project (main.nalu, nalu.toml, NALU.md, AGENTS.md).

  nalu lang check <file.nalu>
      Check types, typed side effects (pure/uses), and contracts in plain English.

  nalu lang verify <file.nalu>
      Run formal static & bounded model checking on requires/ensures contracts and properties.

  nalu lang test <file_or_dir> [--target c|js|python|rust|wasm]
      Run all built-in test "..." and property "..." blocks.

  nalu lang fmt <file.nalu> [--write | --check]
      Format .nalu source cleanly while preserving short human comments.

  nalu lang build <file.nalu> [--target c|cpp|rust|js|ts|python|wasm] [--out PATH] [--no-compile]
      Compile to clean target code (hardware-native -O3 C/C++/Rust or real binary .wasm).

  nalu lang run <file.nalu> [--target c|cpp|rust|js|python|wasm]
      Compile and run your .nalu file right away (default: fast native C).

  nalu lang bench <file.nalu> [--targets c,cpp,rust,js,python] [--runs 3]
  nalu lang bench --vs-native [size] [--iters 16] [--runs 3]
      Compare speed across targets, or race NaluLang Native AI vs standard C, C++, Rust, JS, Python.

  nalu lang tiny-plan --params 70B --ram 8GB [--vram 4GB]
      Show how to fit a huge AI model on a tiny CPU/GPU using 1.58-bit Ternary & mmap streaming.

  nalu lang tiny-bench [--layers 8] [--dim 512]
      Run a real native .nalum mmap layer-streaming + 1.58-bit Ternary + Tiny LoRA benchmark.

  nalu lang create-lang <name> [--out DIR] [--style english|ai|minimal] [--spec file.naludef]
      Generate a complete starter compiler & test kit for YOUR OWN programming language.

  nalu lang run-custom <spec.naludef> <program> [--target c|cpp|rust|js|python|wasm]
      Compile and run a program written in your own custom .naludef language.

  nalu lang install-ide [--out DIR]
      Generate the official VS Code / Cursor / Antigravity extension for .nalu, .naludef, .nalum.

  nalu lang compare
      Show an honest feature matrix of NaluLang v3 vs Blood, Rattle, C, C++, Rust, and Python.

  nalu lang deploy <file.nalu> [--target js|c|cpp|rust] [--provider local|docker|cloudflare|vercel|fly] [--out DIR] [--execute]
      Package a clean, downloadable deployment bundle (safe dry-run unless --execute is passed).

  nalu lang examples [--write DIR]
      View starter .nalu examples (or save them to a folder to try right away).
"""


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nalu lang", add_help=False)
    sub = p.add_subparsers(dest="cmd")

    p_init = sub.add_parser("init", add_help=False)
    p_init.add_argument("folder", nargs="?", default="nalu-app")
    p_init.add_argument("--template", "-t", default="train", choices=("train", "app"))
    p_init.add_argument("--name", default=None)
    p_init.add_argument("--force", action="store_true")

    p_check = sub.add_parser("check", add_help=False)
    p_check.add_argument("file")

    p_verify = sub.add_parser("verify", add_help=False)
    p_verify.add_argument("file")

    p_test = sub.add_parser("test", add_help=False)
    p_test.add_argument("path")
    p_test.add_argument("--target", "-t", default="c")

    p_fmt = sub.add_parser("fmt", add_help=False)
    p_fmt.add_argument("file")
    p_fmt.add_argument("--write", "-w", action="store_true")
    p_fmt.add_argument("--check", action="store_true")

    p_ide = sub.add_parser("install-ide", add_help=False)
    p_ide.add_argument("--out", "-o", default=None)

    sub.add_parser("compare", add_help=False)

    p_build = sub.add_parser("build", add_help=False)
    p_build.add_argument("file")
    p_build.add_argument("--target", "-t", default="c")
    p_build.add_argument("--out", "-o", default=None)
    p_build.add_argument("--no-compile", action="store_true")
    p_build.add_argument("--cargo", action="store_true")

    p_run = sub.add_parser("run", add_help=False)
    p_run.add_argument("file")
    p_run.add_argument("--target", "-t", default="c")

    p_bench = sub.add_parser("bench", add_help=False)
    p_bench.add_argument("file", nargs="?", default=None)
    p_bench.add_argument("--vs-native", dest="vs_native", action="store_true")
    p_bench.add_argument("--size", type=int, default=None)
    p_bench.add_argument("--iters", type=int, default=16)
    p_bench.add_argument("--targets", default=None)
    p_bench.add_argument("--runs", type=int, default=3)

    p_tp = sub.add_parser("tiny-plan", add_help=False)
    p_tp.add_argument("--params", default="70B")
    p_tp.add_argument("--ram", default="8GB")
    p_tp.add_argument("--vram", default="0GB")

    p_tb = sub.add_parser("tiny-bench", add_help=False)
    p_tb.add_argument("--layers", type=int, default=8)
    p_tb.add_argument("--dim", type=int, default=512)

    p_cl = sub.add_parser("create-lang", add_help=False)
    p_cl.add_argument("name")
    p_cl.add_argument("--out", "-o", default=None)
    p_cl.add_argument("--style", default="english", choices=tuple(STYLE_PRESETS.keys()))
    p_cl.add_argument("--spec", default=None)
    p_cl.add_argument("--force", action="store_true")

    p_rc = sub.add_parser("run-custom", add_help=False)
    p_rc.add_argument("spec")
    p_rc.add_argument("program")
    p_rc.add_argument("--target", "-t", default="c")

    p_deploy = sub.add_parser("deploy", add_help=False)
    p_deploy.add_argument("file")
    p_deploy.add_argument("--target", "-t", default="js")
    p_deploy.add_argument("--provider", "-p", default="local", choices=PROVIDERS)
    p_deploy.add_argument("--out", "-o", default=None)
    p_deploy.add_argument("--execute", action="store_true")

    p_ex = sub.add_parser("examples", add_help=False)
    p_ex.add_argument("--write", default=None)

    sub.add_parser("help", add_help=False)
    return p


def handle_lang_command(argv: Sequence[str] | str | None = None) -> int:
    """Run a `nalu lang ...` CLI command and return a process exit code (0 = ok)."""
    if argv is None:
        raw = list(sys.argv[1:])
    elif isinstance(argv, str):
        try:
            raw = shlex.split(argv)
        except ValueError as exc:
            print(f"Could not parse command quotes: {exc}", file=sys.stderr)
            return 1
    else:
        raw = list(argv)
    if not raw or raw[0] in ("help", "-h", "--help"):
        print(_HELP_TEXT.strip())
        return 0

    parser = _build_parser()
    try:
        args = parser.parse_args(raw)
    except SystemExit:
        print("Could not understand those options. Here is how NaluLang works:\n")
        print(_HELP_TEXT.strip())
        return 1

    try:
        if args.cmd == "init":
            info = init_project(args.folder, template=args.template, name=args.name, force=args.force)
            print(f"Created NaluLang {info['template']} project in {info['folder']}:")
            for f in info["files"]:
                print(f"  - {Path(str(f)).name}")
            print(f"Next step: nalu lang run {Path(str(info['folder'])) / 'main.nalu'}")
            return 0

        if args.cmd == "check":
            path = Path(args.file).expanduser()
            if not path.is_file():
                raise NaluLangError(f"Could not find file '{args.file}'.", phase="Check")
            src = path.read_text(encoding="utf-8")
            try:
                checked = check_source(src, base_dir=path.parent)
            except NaluLangError as exc:
                print(exc.format_plain(src, path.name), file=sys.stderr)
                return 1
            features: list[str] = []
            if checked.program.structs:
                features.append(f"{len(checked.program.structs)} struct(s)")
            if checked.program.enums:
                features.append(f"{len(checked.program.enums)} enum(s)")
            if checked.program.functions:
                features.append(f"{len(checked.program.functions)} function(s)")
            contracts = sum(len(f.requires) + len(f.ensures) for f in checked.program.functions)
            if contracts:
                features.append(f"{contracts} contract(s)")
            if checked.program.tests or checked.program.properties:
                features.append(f"{len(checked.program.tests)} test(s), {len(checked.program.properties)} property(ies)")
            if checked.uses_tensor:
                features.append("tensors")
            if checked.uses_train:
                features.append("training loop")
            if checked.uses_store:
                features.append("local store")
            detail = f" ({', '.join(features)})" if features else ""
            print(f"OK — {path.name} passed all checks{detail}.")
            return 0

        if args.cmd == "verify":
            rep = verify_file(args.file)
            print(rep.format_plain())
            return 0 if rep.ok else 1

        if args.cmd == "test":
            rep = run_tests(args.path, target=args.target)
            print(rep.format_plain())
            return 0 if rep.ok else 1

        if args.cmd == "fmt":
            changed, formatted = format_file(args.file, write=args.write, check=args.check)
            if args.check:
                if changed:
                    print(f"Needs formatting: {args.file} (run `nalu lang fmt {args.file} --write`)", file=sys.stderr)
                    return 1
                print(f"OK — {args.file} is already formatted.")
                return 0
            if args.write:
                print(f"Formatted {args.file}." if changed else f"No changes needed for {args.file}.")
                return 0
            print(formatted, end="")
            return 0

        if args.cmd == "install-ide":
            info = install_ide_extension(out_dir=args.out)
            print(f"Generated NaluLang IDE extension in {info['folder']}:")
            for f in info["files"]:
                print(f"  - {Path(str(f)).relative_to(Path(str(info['folder'])))}")
            print("See README.md inside that folder to enable in VS Code, Cursor, or Antigravity.")
            return 0

        if args.cmd == "compare":
            print(format_compare_table())
            return 0

        if args.cmd == "build":
            path = Path(args.file).expanduser()
            src = path.read_text(encoding="utf-8") if path.is_file() else ""
            try:
                built = build_file(
                    path,
                    target=args.target,
                    out=args.out,
                    compile_native=not args.no_compile,
                    emit_cargo=args.cargo,
                )
            except NaluLangError as exc:
                print(exc.format_plain(src, path.name), file=sys.stderr)
                return 1
            print(f"Built {path.name} -> {built.target}:")
            print(f"  Code:   {built.source_path}")
            if built.binary_path:
                print(f"  Binary: {built.binary_path} (compiled in {built.compile_ms:.1f} ms)")
            for extra in built.extra_files:
                print(f"  Extra:  {extra}")
            return 0

        if args.cmd == "run":
            path = Path(args.file).expanduser()
            src = path.read_text(encoding="utf-8") if path.is_file() else ""
            try:
                res = run_file(path, target=args.target)
            except NaluLangError as exc:
                print(exc.format_plain(src, path.name), file=sys.stderr)
                return 1
            if res.stdout:
                print(res.stdout, end="")
            if res.stderr:
                print(res.stderr, end="", file=sys.stderr)
            return res.returncode

        if args.cmd == "bench":
            if args.vs_native:
                size = args.size
                if size is None and args.file is not None:
                    if args.file.lstrip("-").isdigit():
                        size = int(args.file)
                    else:
                        raise NaluLangError(
                            f"Expected a matrix size number after --vs-native, got '{args.file}'.",
                            hint="Example: nalu lang bench --vs-native 256",
                            phase="Benchmark",
                        )
                report = bench_vs_native(
                    size=256 if size is None else size,
                    iters=args.iters,
                    runs=args.runs,
                )
                print(report.format_plain())
                return 0 if report.checksums_match else 1
            if not args.file:
                raise NaluLangError(
                    "Provide a .nalu file to benchmark, or pass --vs-native.",
                    hint="Example: nalu lang bench --vs-native 256",
                    phase="Benchmark",
                )
            targets = [t.strip() for t in args.targets.split(",") if t.strip()] if args.targets else None
            report = bench_file(args.file, targets=targets, runs=args.runs)
            print(report.format_plain())
            return 0 if report.outputs_match else 1

        if args.cmd == "tiny-plan":
            plan = tiny_plan(params=args.params, ram=args.ram, vram=args.vram)
            print(plan.format_plain())
            return 0

        if args.cmd == "tiny-bench":
            report = tiny_bench(layers=args.layers, dim=args.dim)
            print(report.format_plain())
            return 0

        if args.cmd == "create-lang":
            info = create_language(
                args.name,
                out_dir=args.out,
                style=args.style,
                spec_path=args.spec,
                force=args.force,
            )
            print(f"Created your own '{info['name']}' programming language in {info['folder']}:")
            for f in info["files"]:
                print(f"  - {Path(str(f)).name}")
            print(f"Try it now: nalu lang run-custom {info['spec']} {info['hello']} --target c")
            return 0

        if args.cmd == "run-custom":
            res = run_custom_language(args.spec, args.program, target=args.target)
            if res.stdout:
                print(res.stdout, end="")
            if res.stderr:
                print(res.stderr, end="", file=sys.stderr)
            return res.returncode

        if args.cmd == "deploy":
            res = deploy_project(
                args.file,
                target=args.target,
                provider=args.provider,
                out_dir=args.out,
                execute=args.execute,
            )
            print(res.message)
            if res.output:
                print(res.output.rstrip())
            print(f"Files written ({len(res.files)}):")
            for f in res.files:
                print(f"  - {f.relative_to(res.out_dir)}")
            return 0 if res.ok else 1

        if args.cmd == "examples":
            if args.write:
                dest = Path(args.write).expanduser().resolve()
                dest.mkdir(parents=True, exist_ok=True)
                for key, item in EXAMPLES.items():
                    out_file = dest / f"{key}.nalu"
                    out_file.write_text(item["code"], encoding="utf-8")
                    print(f"Wrote {out_file} — {item['title']}")
                return 0
            for key, item in EXAMPLES.items():
                print(f"=== {key}.nalu — {item['title']} ===")
                print(item["code"].strip())
                print("")
            print("Tip: run `nalu lang examples --write ./nalu-examples` to save and run them.")
            return 0

        print(_HELP_TEXT.strip())
        return 0
    except NaluLangError as exc:
        print(exc.format_plain(), file=sys.stderr)
        return 1
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"NaluLang problem: {exc}", file=sys.stderr)
        return 1
