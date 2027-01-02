"""NaluLang v3 (.nalu) — readable, formally verified language with native AI speed & WebAssembly."""
from __future__ import annotations

from .ast_nodes import CheckResult, NaluLangError, VALID_EFFECTS
from .bench_native import NativeBenchReport, NativeBenchRow, bench_vs_native
from .cli import handle_lang_command
from .compiler import (
    BenchEntry,
    BenchReport,
    BuildResult,
    CompiledOutput,
    RunResult,
    TARGETS,
    bench_file,
    build_file,
    check_source,
    compile_source,
    find_toolchain,
    load_source_with_imports,
    run_file,
)
from .deployer import EXAMPLES, PROVIDERS, DeployResult, deploy_project, init_project
from .emit_wasm import WasmArtifacts, emit_wasm
from .fmt import format_file, format_source
from .ide_support import format_compare_table, install_ide_extension
from .lang_builder import (
    LanguageSpec,
    STYLE_PRESETS,
    create_language,
    load_language_spec,
    run_custom_language,
    translate_custom_to_nalu,
)
from .opt_pass import HardwareProfile, detect_hardware_profile, optimize_checked
from .parser import parse
from .test_runner import TestCaseResult, TestSuiteReport, run_tests, run_tests_in_source
from .tiny_engine import TinyBenchReport, TinyPlan, tiny_bench, tiny_plan
from .verifier import VerifyItem, VerifyReport, verify_file, verify_source

__all__ = [
    "BenchEntry",
    "BenchReport",
    "BuildResult",
    "CheckResult",
    "CompiledOutput",
    "DeployResult",
    "EXAMPLES",
    "HardwareProfile",
    "LanguageSpec",
    "NaluLangError",
    "NativeBenchReport",
    "NativeBenchRow",
    "PROVIDERS",
    "RunResult",
    "STYLE_PRESETS",
    "TARGETS",
    "TestCaseResult",
    "TestSuiteReport",
    "TinyBenchReport",
    "TinyPlan",
    "VALID_EFFECTS",
    "VerifyItem",
    "VerifyReport",
    "WasmArtifacts",
    "bench_file",
    "bench_vs_native",
    "build_file",
    "check_source",
    "compile_source",
    "create_language",
    "deploy_project",
    "detect_hardware_profile",
    "emit_wasm",
    "find_toolchain",
    "format_compare_table",
    "format_file",
    "format_source",
    "handle_lang_command",
    "init_project",
    "install_ide_extension",
    "load_language_spec",
    "load_source_with_imports",
    "optimize_checked",
    "parse",
    "run_custom_language",
    "run_file",
    "run_tests",
    "run_tests_in_source",
    "tiny_bench",
    "tiny_plan",
    "translate_custom_to_nalu",
    "verify_file",
    "verify_source",
]
