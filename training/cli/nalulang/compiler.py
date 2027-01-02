"""Multi-target compiler, native runner, and real speed benchmarker for NaluLang."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

from .ast_nodes import CheckResult, NaluLangError, Program
from .checker import check_program
from .emit_c import emit_c
from .emit_js import emit_js
from .emit_py import emit_py
from .emit_rust import emit_cargo_toml, emit_rust
from .emit_wasm import emit_wasm
from .opt_pass import detect_hardware_profile, optimize_checked
from .parser import parse

TARGETS = ("c", "cpp", "rust", "js", "ts", "python", "wasm")

_TARGET_ALIASES = {
    "c": "c",
    "c99": "c",
    "cpp": "cpp",
    "c++": "cpp",
    "cxx": "cpp",
    "rust": "rust",
    "rs": "rust",
    "js": "js",
    "mjs": "js",
    "javascript": "js",
    "ts": "ts",
    "typescript": "ts",
    "py": "python",
    "python": "python",
    "wasm": "wasm",
    "wat": "wasm",
    "webassembly": "wasm",
}

TARGET_EXT = {
    "c": ".c",
    "cpp": ".cpp",
    "rust": ".rs",
    "js": ".mjs",
    "ts": ".ts",
    "python": ".py",
    "wasm": ".wasm",
}

TARGET_LABEL = {
    "c": "C (-O3 native)",
    "cpp": "C++ (-O3 native)",
    "rust": "Rust (-O native)",
    "js": "JavaScript (Node)",
    "ts": "TypeScript",
    "python": "Python",
    "wasm": "WebAssembly (.wasm)",
}


def normalize_target(target: str) -> str:
    key = (target or "c").strip().lower()
    if key not in _TARGET_ALIASES:
        allowed = ", ".join(TARGETS)
        raise NaluLangError(
            f"Unknown build target '{target}'.",
            hint=f"Choose one of: {allowed}.",
            phase="Build",
        )
    return _TARGET_ALIASES[key]


def find_toolchain(target: str) -> str | None:
    """Locate the native compiler or runtime for a target without raising."""
    t = normalize_target(target)
    if t == "c":
        for tool in ("cc", "clang", "gcc"):
            found = shutil.which(tool)
            if found:
                return found
        return None
    if t == "cpp":
        for tool in ("c++", "clang++", "g++"):
            found = shutil.which(tool)
            if found:
                return found
        return None
    if t == "rust":
        found = shutil.which("rustc")
        if found:
            return found
        cargo_bin = Path.home() / ".cargo" / "bin" / ("rustc.exe" if os.name == "nt" else "rustc")
        return str(cargo_bin) if cargo_bin.is_file() else None
    if t == "js":
        return shutil.which("node")
    if t == "wasm":
        return shutil.which("node")
    if t == "ts":
        return shutil.which("tsx") or shutil.which("tsc")
    if t == "python":
        return sys.executable
    return None


@dataclass
class CompiledOutput:
    target: str
    code: str
    checked: CheckResult
    extension: str
    extra_files: dict[str, str] = field(default_factory=dict)
    binary_bytes: bytes | None = None


@dataclass
class BuildResult:
    target: str
    source_path: Path
    binary_path: Path | None
    compile_ms: float
    code: str
    extra_files: list[Path] = field(default_factory=list)


@dataclass
class RunResult:
    target: str
    stdout: str
    stderr: str
    returncode: int
    compile_ms: float
    run_ms: float


@dataclass
class BenchEntry:
    target: str
    label: str
    available: bool
    compile_ms: float = 0.0
    run_ms: float = 0.0
    min_ms: float = 0.0
    stdout: str = ""
    error: str = ""


@dataclass
class BenchReport:
    source_path: Path
    runs: int
    entries: list[BenchEntry]
    outputs_match: bool

    def format_plain(self) -> str:
        lines = [f"Speed comparison for {self.source_path.name} ({self.runs} run(s) each):"]
        ok_entries = [e for e in self.entries if e.available and not e.error]
        ok_entries.sort(key=lambda e: e.run_ms)
        py_entry = next((e for e in ok_entries if e.target == "python"), None)
        js_entry = next((e for e in ok_entries if e.target == "js"), None)
        fastest = ok_entries[0] if ok_entries else None

        for entry in ok_entries:
            notes: list[str] = []
            if fastest and entry.target == fastest.target and len(ok_entries) > 1:
                notes.append("fastest")
            if py_entry and entry.target != "python" and entry.run_ms > 0:
                ratio = py_entry.run_ms / entry.run_ms
                if ratio >= 1.15:
                    notes.append(f"{ratio:.1f}x faster than Python")
            if js_entry and entry.target not in ("js", "python") and entry.run_ms > 0:
                ratio = js_entry.run_ms / entry.run_ms
                if ratio >= 1.15:
                    notes.append(f"{ratio:.1f}x faster than JS")
            suffix = f"  ({', '.join(notes)})" if notes else ""
            lines.append(
                f"  {entry.label:<19} {entry.run_ms:7.2f} ms  (build {entry.compile_ms:5.1f} ms){suffix}"
            )

        for entry in self.entries:
            if not entry.available or entry.error:
                reason = entry.error or "compiler/runtime not installed"
                lines.append(f"  {entry.label:<19} skipped ({reason})")

        if ok_entries:
            status = "Yes — every language produced the exact same output." if self.outputs_match else "Warning — outputs differed!"
            lines.append(f"Output check: {status}")
        return "\n".join(lines)


def _resolve_import_path(
    raw: str,
    cur_dir: Path,
    search_base: Path,
    *,
    line: int,
    col: int,
) -> Path:
    """Resolve a relative .nalu import inside search_base, blocking traversal and escaping symlinks."""
    cleaned = raw.strip()
    if not cleaned:
        raise NaluLangError("Import path cannot be empty.", line=line, col=col, phase="Import")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in cleaned):
        raise NaluLangError(
            "Import path contains invalid control characters.",
            line=line,
            col=col,
            phase="Import",
        )
    if (
        cleaned.startswith(("~", "/", "\\"))
        or "\\" in cleaned
        or ":" in cleaned
        or Path(cleaned).is_absolute()
    ):
        raise NaluLangError(
            f"Import path '{cleaned}' must be a relative path inside the project folder.",
            line=line,
            col=col,
            hint='Use a relative .nalu path like import "math_mod.nalu" or import "utils/math.nalu".',
            phase="Import",
        )
    if cleaned.endswith("/"):
        raise NaluLangError(
            f"Import path '{cleaned}' points to a folder, not a .nalu file.",
            line=line,
            col=col,
            phase="Import",
        )

    rel = Path(cleaned)
    if not rel.parts or any(part in ("..", "") for part in rel.parts):
        raise NaluLangError(
            f"Import path '{cleaned}' cannot use '..' to leave the project folder.",
            line=line,
            col=col,
            hint="Keep all imported .nalu modules inside the project directory.",
            phase="Import",
        )

    if rel.suffix:
        if rel.suffix.lower() != ".nalu":
            raise NaluLangError(
                f"Imported file '{cleaned}' must have a '.nalu' extension.",
                line=line,
                col=col,
                hint="Only .nalu source modules can be imported.",
                phase="Import",
            )
        target_rel = rel
    else:
        target_rel = rel.with_name(f"{rel.name}.nalu")

    # Walk each path segment so intermediate or leaf symlinks cannot escape search_base.
    probe = cur_dir
    for part in target_rel.parts:
        probe = probe / part
        try:
            if probe.is_symlink():
                resolved_step = probe.resolve()
                if not resolved_step.is_relative_to(search_base):
                    raise NaluLangError(
                        f"Import '{cleaned}' follows a symlink outside the project folder.",
                        line=line,
                        col=col,
                        hint="Keep all imported .nalu modules inside the project directory.",
                        phase="Import",
                    )
        except NaluLangError:
            raise
        except (OSError, RuntimeError):
            raise NaluLangError(
                f"Could not safely resolve import path '{cleaned}'.",
                line=line,
                col=col,
                phase="Import",
            )

    try:
        cand = probe.resolve()
    except (OSError, RuntimeError):
        raise NaluLangError(
            f"Could not safely resolve import path '{cleaned}'.",
            line=line,
            col=col,
            phase="Import",
        )

    if not cand.is_relative_to(search_base):
        raise NaluLangError(
            f"Import '{cleaned}' resolves outside the project folder.",
            line=line,
            col=col,
            hint="Keep all imported .nalu modules inside the project directory.",
            phase="Import",
        )
    if cand.suffix.lower() != ".nalu":
        raise NaluLangError(
            f"Import '{cleaned}' resolves to a non-.nalu file.",
            line=line,
            col=col,
            hint="Only .nalu source modules can be imported.",
            phase="Import",
        )
    if not cand.is_file():
        raise NaluLangError(
            f"Could not find imported module '{cleaned}'.",
            line=line,
            col=col,
            hint=f"Checked relative to {cur_dir}.",
            phase="Import",
        )
    return cand


def load_source_with_imports(source: str, *, base_dir: Path | None = None, _root_path: Path | None = None) -> Program:
    """Parse source and recursively resolve `import \"mod.nalu\"` declarations with cycle detection."""
    root_prog = parse(source)
    if not root_prog.imports:
        return root_prog

    search_base = (base_dir or Path.cwd()).resolve()
    loaded: list[Program] = []
    visited: set[Path] = set()
    active_stack: list[Path] = []
    if _root_path is not None:
        rp = _root_path.resolve()
        visited.add(rp)
        active_stack.append(rp)

    def _visit(prog: Program, cur_dir: Path) -> None:
        for imp in prog.imports:
            cand = _resolve_import_path(imp.path, cur_dir, search_base, line=imp.line, col=imp.col)
            if cand in active_stack:
                chain = " -> ".join(p.name for p in active_stack + [cand])
                raise NaluLangError(
                    f"Circular import detected: {chain}.",
                    line=imp.line,
                    col=imp.col,
                    hint="Break the import cycle by moving shared definitions into a separate module.",
                    phase="Import",
                )
            if cand in visited:
                continue
            visited.add(cand)
            active_stack.append(cand)
            mod_prog = parse(cand.read_text(encoding="utf-8"))
            _visit(mod_prog, cand.parent)
            loaded.append(mod_prog)
            active_stack.pop()

    _visit(root_prog, search_base)

    # Merge imported enums, structs, functions before root declarations (deduped by traversal order).
    enums = tuple(e for m in loaded for e in m.enums) + root_prog.enums
    structs = tuple(s for m in loaded for s in m.structs) + root_prog.structs
    functions = tuple(f for m in loaded for f in m.functions) + root_prog.functions
    return Program(
        functions=functions,
        body=root_prog.body,
        imports=root_prog.imports,
        structs=structs,
        enums=enums,
        tests=root_prog.tests,
        properties=root_prog.properties,
    )


def check_source(source: str, *, base_dir: Path | None = None) -> CheckResult:
    """Parse (with imports) and type/contract/effect-check NaluLang source text."""
    return check_program(load_source_with_imports(source, base_dir=base_dir))


def compile_source(
    source: str,
    target: str = "c",
    *,
    name: str = "app",
    auto_run_js: bool = True,
    optimize: bool = True,
    base_dir: Path | None = None,
) -> CompiledOutput:
    """Compile NaluLang source text to clean, optimized target code (or binary .wasm)."""
    t = normalize_target(target)
    checked = check_source(source, base_dir=base_dir)
    if optimize:
        checked = optimize_checked(checked)
    extra: dict[str, str] = {}
    bin_bytes: bytes | None = None
    if t == "c":
        code = emit_c(checked, cpp=False)
    elif t == "cpp":
        code = emit_c(checked, cpp=True)
    elif t == "rust":
        code = emit_rust(checked)
        extra["Cargo.toml"] = emit_cargo_toml(name)
    elif t == "js":
        code = emit_js(checked, typescript=False, auto_run=auto_run_js)
    elif t == "ts":
        code = emit_js(checked, typescript=True, auto_run=auto_run_js)
    elif t == "python":
        code = emit_py(checked)
    elif t == "wasm":
        art = emit_wasm(checked, name=name)
        code = art.wat_text
        bin_bytes = art.wasm_bytes
        extra[f"{name}.wat"] = art.wat_text
        extra[f"{name}_wasm.mjs"] = art.loader_mjs
    else:
        raise NaluLangError(f"Unsupported target '{t}'.", phase="Build")
    return CompiledOutput(
        target=t,
        code=code,
        checked=checked,
        extension=TARGET_EXT[t],
        extra_files=extra,
        binary_bytes=bin_bytes,
    )


def _resolve_output_paths(
    in_path: Path,
    target: str,
    out: str | Path | None,
) -> tuple[Path, Path | None]:
    ext = TARGET_EXT[target]
    exe_ext = ".exe" if os.name == "nt" else ""
    native = target in ("c", "cpp", "rust")
    stem = in_path.stem

    if out is None:
        out_dir = in_path.parent / "build"
        src_path = out_dir / f"{stem}{ext}"
        bin_path = (out_dir / f"{stem}_{target}{exe_ext}") if native else None
        return src_path, bin_path

    out_path = Path(out).expanduser()
    if out_path.is_dir() or str(out).endswith(("/", "\\")):
        src_path = out_path / f"{stem}{ext}"
        bin_path = (out_path / f"{stem}{exe_ext}") if native else None
        return src_path, bin_path

    if out_path.suffix.lower() == ext:
        src_path = out_path
        bin_path = out_path.with_suffix(exe_ext) if native else None
        return src_path, bin_path

    if native:
        src_path = out_path.with_suffix(ext)
        bin_path = out_path if out_path.suffix == exe_ext else out_path.with_suffix(exe_ext)
        return src_path, bin_path

    return out_path.with_suffix(ext) if not out_path.suffix else out_path, None


def _compile_native(target: str, src_path: Path, bin_path: Path, *, optimize: bool) -> float:
    compiler = find_toolchain(target)
    if not compiler:
        hint_map = {
            "c": "Install Xcode Command Line Tools (macOS) or gcc/clang (Linux/Windows).",
            "cpp": "Install Xcode Command Line Tools (macOS) or g++/clang++ (Linux/Windows).",
            "rust": "Install Rust from https://rustup.rs to compile native Rust binaries.",
        }
        raise NaluLangError(
            f"Could not find a compiler for '{target}' on this computer.",
            hint=hint_map.get(target, ""),
            phase="Build",
        )

    hw = detect_hardware_profile()
    if target == "c":
        cmd = [compiler, "-O3" if optimize else "-O0", "-std=c99"]
        if optimize:
            cmd.extend(hw.c_flags)
        cmd.extend([str(src_path), "-o", str(bin_path)])
        if os.name != "nt":
            cmd.append("-lm")
        if optimize:
            cmd.extend(hw.link_flags)
    elif target == "cpp":
        cmd = [compiler, "-O3" if optimize else "-O0", "-std=c++17"]
        if optimize:
            cmd.extend(hw.c_flags)
        cmd.extend([str(src_path), "-o", str(bin_path)])
        if optimize:
            cmd.extend(hw.link_flags)
    elif target == "rust":
        safe_crate = "".join(c if (c.isalnum() or c == "_") else "_" for c in src_path.stem).lstrip("0123456789") or "nalu_app"
        cmd = [compiler, "--edition", "2021", "--crate-name", safe_crate]
        if optimize:
            cmd.extend(["-C", "opt-level=3"])
        cmd.extend([str(src_path), "-o", str(bin_path)])
    else:
        return 0.0

    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            shell=False,
        )
    except subprocess.TimeoutExpired:
        raise NaluLangError(
            f"Native {target} compiler timed out after 60 seconds.",
            phase="Build",
        )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise NaluLangError(
            f"Native {target} compiler failed:\n{err}",
            phase="Build",
        )
    return elapsed_ms


def build_file(
    path: str | Path,
    target: str = "c",
    out: str | Path | None = None,
    *,
    optimize: bool = True,
    compile_native: bool = True,
    emit_cargo: bool = False,
) -> BuildResult:
    """Compile a .nalu file to target source (and native binary for C/C++/Rust)."""
    in_path = Path(path).expanduser().resolve()
    if not in_path.is_file():
        raise NaluLangError(
            f"Could not find file '{path}'.",
            hint="Check the file path and make sure it ends with .nalu.",
            phase="Build",
        )
    source = in_path.read_text(encoding="utf-8")
    t = normalize_target(target)
    src_path, bin_path = _resolve_output_paths(in_path, t, out)
    stem_name = src_path.stem if t == "wasm" else in_path.stem
    compiled = compile_source(source, target=t, name=stem_name, base_dir=in_path.parent)
    src_path.parent.mkdir(parents=True, exist_ok=True)

    extras: list[Path] = []
    if t == "wasm":
        assert compiled.binary_bytes is not None
        src_path.write_bytes(compiled.binary_bytes)
        for fname, content in compiled.extra_files.items():
            ef = src_path.parent / fname
            ef.write_text(content, encoding="utf-8")
            extras.append(ef)
        return BuildResult(
            target=t,
            source_path=src_path,
            binary_path=src_path,
            compile_ms=0.0,
            code=compiled.code,
            extra_files=extras,
        )

    src_path.write_text(compiled.code, encoding="utf-8")

    if emit_cargo and t == "rust" and "Cargo.toml" in compiled.extra_files:
        cargo_path = src_path.parent / "Cargo.toml"
        cargo_path.write_text(compiled.extra_files["Cargo.toml"], encoding="utf-8")
        extras.append(cargo_path)

    compile_ms = 0.0
    final_bin: Path | None = None
    if t in ("c", "cpp", "rust") and compile_native and bin_path is not None:
        compile_ms = _compile_native(t, src_path, bin_path, optimize=optimize)
        final_bin = bin_path

    return BuildResult(
        target=t,
        source_path=src_path,
        binary_path=final_bin,
        compile_ms=compile_ms,
        code=compiled.code,
        extra_files=extras,
    )


def _exec_cmd_for_build(built: BuildResult) -> list[str]:
    t = built.target
    if t in ("c", "cpp", "rust"):
        if not built.binary_path:
            raise NaluLangError(f"No compiled binary produced for {t}.", phase="Run")
        return [str(built.binary_path)]
    if t == "js":
        node = find_toolchain("js")
        if not node:
            raise NaluLangError(
                "Node.js is not installed on this computer.",
                hint="Install Node.js 18+ or run with --target c or --target python.",
                phase="Run",
            )
        return [node, str(built.source_path)]
    if t == "wasm":
        node = find_toolchain("wasm")
        if not node:
            raise NaluLangError(
                "Node.js is required to execute compiled .wasm binaries locally.",
                hint="Install Node.js 18+ or run with --target c or --target python.",
                phase="Run",
            )
        loader = next((p for p in built.extra_files if p.name.endswith("_wasm.mjs")), None)
        if not loader:
            raise NaluLangError("Missing WebAssembly ESM loader.", phase="Run")
        return [node, str(loader)]
    if t == "python":
        return [sys.executable, str(built.source_path)]
    if t == "ts":
        tsx = shutil.which("tsx")
        if tsx:
            return [tsx, str(built.source_path)]
        raise NaluLangError(
            "TypeScript emits clean .ts files, and running .ts directly requires 'tsx'.",
            hint="Use --target js to run immediately in Node.js, or build --target ts to export TypeScript.",
            phase="Run",
        )
    raise NaluLangError(f"Cannot run target '{t}'.", phase="Run")


def run_file(
    path: str | Path,
    target: str = "c",
    *,
    args: list[str] | None = None,
    cwd: str | Path | None = None,
    timeout: float = 30.0,
    env: dict[str, str] | None = None,
) -> RunResult:
    """Build and execute a .nalu file cleanly in an isolated temp folder."""
    t = normalize_target(target)
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    with tempfile.TemporaryDirectory(prefix="nalulang_run_") as tmp:
        built = build_file(path, target=t, out=Path(tmp), optimize=True, compile_native=True)
        cmd = _exec_cmd_for_build(built) + list(args or [])
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(cwd) if cwd else None,
                env=run_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                shell=False,
            )
        except subprocess.TimeoutExpired:
            raise NaluLangError(
                f"Program timed out after {timeout:g} second(s).",
                hint="Check for an infinite loop (e.g. while true) or pass a longer timeout.",
                phase="Run",
            )
        run_ms = (time.perf_counter() - t0) * 1000.0
    return RunResult(
        target=t,
        stdout=proc.stdout,
        stderr=proc.stderr,
        returncode=proc.returncode,
        compile_ms=built.compile_ms,
        run_ms=run_ms,
    )


def bench_file(
    path: str | Path,
    *,
    targets: list[str] | None = None,
    runs: int = 3,
    timeout: float = 30.0,
) -> BenchReport:
    """Compile and benchmark real execution speed across native C/C++/Rust vs JS/Python."""
    in_path = Path(path).expanduser().resolve()
    if not in_path.is_file():
        raise NaluLangError(f"Could not find file '{path}'.", phase="Benchmark")
    if int(runs) <= 0:
        raise NaluLangError(f"Run count (--runs) must be greater than zero (got {runs}).", phase="Benchmark")
    chosen = [normalize_target(t) for t in (targets or ["c", "cpp", "rust", "js", "python"])]
    runs = int(runs)
    entries: list[BenchEntry] = []

    with tempfile.TemporaryDirectory(prefix="nalulang_bench_") as tmp:
        tmp_path = Path(tmp)
        store_dir = tmp_path / "store"
        env = os.environ.copy()
        env["NALU_STORE_DIR"] = str(store_dir)

        for t in chosen:
            label = TARGET_LABEL.get(t, t)
            if not find_toolchain(t):
                entries.append(BenchEntry(target=t, label=label, available=False))
                continue
            try:
                t_dir = tmp_path / t
                t_dir.mkdir(parents=True, exist_ok=True)
                built = build_file(in_path, target=t, out=t_dir, optimize=True, compile_native=True)
                cmd = _exec_cmd_for_build(built)
                # Warm up once (eliminates OS code-sign / linker / cache cold-start skew).
                warm = subprocess.run(
                    cmd,
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    shell=False,
                )
                if warm.returncode != 0:
                    raise NaluLangError(
                        (warm.stderr or warm.stdout or f"exit code {warm.returncode}").strip(),
                        phase="Benchmark",
                    )
                timings: list[float] = []
                last_out = warm.stdout
                for _ in range(runs):
                    t0 = time.perf_counter()
                    proc = subprocess.run(
                        cmd,
                        env=env,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=timeout,
                        shell=False,
                    )
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    if proc.returncode != 0:
                        raise NaluLangError(
                            (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip(),
                            phase="Benchmark",
                        )
                    timings.append(dt_ms)
                    last_out = proc.stdout
                entries.append(
                    BenchEntry(
                        target=t,
                        label=label,
                        available=True,
                        compile_ms=built.compile_ms,
                        run_ms=statistics.median(timings),
                        min_ms=min(timings),
                        stdout=last_out,
                    )
                )
            except (NaluLangError, subprocess.TimeoutExpired) as exc:
                msg = exc.message if isinstance(exc, NaluLangError) else f"timed out after {timeout:g}s"
                entries.append(BenchEntry(target=t, label=label, available=True, error=msg))

    outputs = [e.stdout for e in entries if e.available and not e.error]
    outputs_match = len(set(outputs)) <= 1
    return BenchReport(source_path=in_path, runs=runs, entries=entries, outputs_match=outputs_match)
