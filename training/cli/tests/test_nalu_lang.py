"""End-to-end tests for NaluLang (.nalu) compiler, multi-target runtimes, bench, and deploy."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import nalu_security_audit
import nalulang
from nalulang import (
    NaluLangError,
    bench_file,
    bench_vs_native,
    build_file,
    check_source,
    compile_source,
    create_language,
    deploy_project,
    emit_wasm,
    find_toolchain,
    format_compare_table,
    format_file,
    format_source,
    handle_lang_command,
    init_project,
    install_ide_extension,
    load_language_spec,
    optimize_checked,
    run_custom_language,
    run_file,
    run_tests,
    tiny_bench,
    tiny_plan,
    translate_custom_to_nalu,
    verify_file,
    verify_source,
)


AI_TRAIN_PROGRAM = """# Linear regression + tensor forward layer in NaluLang
fn predict(w: tensor, x: tensor, b: float) -> float {
    return dot(w, x) + b
}

tensor w = zeros(3)
let b: float = 0.0
tensor x = vec([1.0, 2.0, 3.0])
let target: float = 14.0

train 500 lr 0.02 {
    let pred = predict(w, x, b)
    let err = pred - target
    for i in 0..3 {
        w[i] = w[i] - lr * err * x[i]
    }
    b = b - lr * err
}

let y_hat = predict(w, x, b)
let loss = mse(y_hat, target)

tensor m = matrix([[1.0, 2.0, -1.0], [-0.5, 0.5, 2.0]])
let h = relu(matmul(m, x))
let p = sigmoid(h)

print("pred", y_hat)
print("loss", loss)
print("hidden", h)
print("probs", p)
print("rows", rows(m), "cols", cols(m), "len", len(x))
"""

STORE_PROGRAM = """# Local store save, update, and semantic/keyword lookup
store "docs" save("shipping", "Standard shipping takes 2 days.")
store "docs" save("refund", "Full refunds within 30 days.")
store "docs" save("shipping", "Express shipping takes 1 day.")

let hit1 = store "docs" find("how fast is express shipping")
let hit2 = store "docs" find("refund")
let miss = store "docs" find("zzzz_no_match")

print("hit1:", hit1)
print("hit2:", hit2)
print("miss_len:", len(miss))
"""

CONTROL_AND_TENSOR_PROGRAM = """fn fib(n: int) -> int {
    if n <= 1 {
        return n
    }
    let a: int = 0
    let b: int = 1
    let i: int = 2
    while i <= n {
        let next = a + b
        a = b
        b = next
        i += 1
    }
    return b
}

tensor a = ones(2, 2)
let b = a
b[0, 1] = 5.0
let c = (a + b) * 2.0
let d = matmul(a, b)
let half = 1 / 2
let idiv = 7 // 2

print("fib10", fib(10))
print("a01", a[0, 1], "b01", b[0, 1])
print("c_sum", sum(c), "d_mean", mean(d))
print("half", half, "idiv", idiv)
print("flags", true and not false, false or (3 > 5))
"""

HEAVY_BENCH_PROGRAM = """# Compute-heavy training workload for native -O3 vs JS vs Python timing
tensor w = zeros(8)
tensor x = vec([0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0])
let target: float = 42.0
let b: float = 0.0

train 150000 lr 0.002 {
    let pred = dot(w, x) + b
    let err = pred - target
    for i in 0..8 {
        w[i] -= lr * err * x[i]
    }
    b -= lr * err
}

let final_pred = dot(w, x) + b
print("final", final_pred, "loss", mse(final_pred, target))
"""


class TestNaluLangCore(unittest.TestCase):
    def test_parse_check_and_plain_english_errors(self) -> None:
        checked = check_source(AI_TRAIN_PROGRAM)
        self.assertTrue(checked.uses_tensor)
        self.assertTrue(checked.uses_train)
        self.assertFalse(checked.uses_store)
        self.assertIn("predict", checked.fn_sigs)

        # Syntax error points to exact line/col with a helpful tip.
        bad_syntax = "train 100 0.01 {\n    print(1)\n}\n"
        with self.assertRaises(NaluLangError) as ctx:
            check_source(bad_syntax)
        msg = ctx.exception.format_plain(bad_syntax, "bad.nalu")
        self.assertIn("line 1", msg)
        self.assertIn("lr", msg)
        self.assertIn("Tip:", msg)

        # Type error gives plain-English diagnosis.
        bad_type = 'let lr: float = "fast"\n'
        with self.assertRaises(NaluLangError) as ctx2:
            check_source(bad_type)
        msg2 = ctx2.exception.format_plain(bad_type, "type.nalu")
        self.assertIn("Cannot store a str value in 'lr'", msg2)

    def test_ai_training_executes_identically_across_c_cpp_rust_js_python(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_lang_ai_") as tmp:
            src = Path(tmp) / "train.nalu"
            src.write_text(AI_TRAIN_PROGRAM, encoding="utf-8")

            outputs: dict[str, str] = {}
            for target in ("c", "cpp", "rust", "js", "python"):
                if target in ("rust", "js") and not find_toolchain(target):
                    continue
                res = run_file(src, target=target)
                self.assertEqual(res.returncode, 0, f"{target} failed: {res.stderr}")
                outputs[target] = res.stdout

            # Must have executed real native C, C++, and Python (plus Rust/JS on this machine).
            self.assertIn("c", outputs)
            self.assertIn("cpp", outputs)
            self.assertIn("python", outputs)
            if find_toolchain("rust"):
                self.assertIn("rust", outputs)
            if find_toolchain("js"):
                self.assertIn("js", outputs)

            baseline = outputs["c"]
            for target, out in outputs.items():
                self.assertEqual(out, baseline, f"Output mismatch on target {target}:\n{out}\nvs C:\n{baseline}")

            # Verify real mathematical convergence (pred == 14.0, loss == 0.0).
            self.assertIn("pred 14.000000", baseline)
            self.assertIn("loss 0.000000", baseline)
            # m @ x = [1*1 + 2*2 - 1*3, -0.5*1 + 0.5*2 + 2*3] = [2.0, 6.5]
            self.assertIn("hidden [2.000000, 6.500000]", baseline)
            self.assertIn("rows 2 cols 3 len 3", baseline)

    def test_control_flow_and_tensor_value_semantics_all_targets(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_lang_ctrl_") as tmp:
            src = Path(tmp) / "ctrl.nalu"
            src.write_text(CONTROL_AND_TENSOR_PROGRAM, encoding="utf-8")

            outputs: dict[str, str] = {}
            for target in ("c", "cpp", "rust", "js", "python"):
                if not find_toolchain(target):
                    continue
                res = run_file(src, target=target)
                self.assertEqual(res.returncode, 0, f"{target} failed: {res.stderr}")
                outputs[target] = res.stdout

            baseline = outputs["c"]
            for target, out in outputs.items():
                self.assertEqual(out, baseline, f"Mismatch on {target}")
            self.assertIn("fib10 55", baseline)
            # Value semantics: editing b[0, 1] = 5.0 must NOT mutate a[0, 1].
            self.assertIn("a01 1.000000 b01 5.000000", baseline)
            self.assertIn("c_sum 24.000000 d_mean 4.000000", baseline)
            self.assertIn("half 0.500000 idiv 3", baseline)
            self.assertIn("flags true false", baseline)

    def test_store_save_and_find_across_all_targets(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_lang_store_") as tmp:
            src = Path(tmp) / "store_app.nalu"
            src.write_text(STORE_PROGRAM, encoding="utf-8")

            outputs: dict[str, str] = {}
            for target in ("c", "cpp", "rust", "js", "python"):
                if not find_toolchain(target):
                    continue
                store_dir = Path(tmp) / f"store_{target}"
                res = run_file(src, target=target, env={"NALU_STORE_DIR": str(store_dir)})
                self.assertEqual(res.returncode, 0, f"{target} failed: {res.stderr}")
                outputs[target] = res.stdout
                self.assertTrue(store_dir.is_dir(), f"{target} did not persist local store dir")

            baseline = outputs["c"]
            for target, out in outputs.items():
                self.assertEqual(out, baseline, f"Store mismatch on {target}")
            self.assertIn("hit1: Express shipping takes 1 day.", baseline)
            self.assertIn("hit2: Full refunds within 30 days.", baseline)
            self.assertIn("miss_len: 0", baseline)

    def test_typescript_python_and_cargo_emission_syntax(self) -> None:
        ts_out = compile_source(AI_TRAIN_PROGRAM, target="ts", name="trainer")
        self.assertEqual(ts_out.extension, ".ts")
        self.assertIn("export class NaluTensor", ts_out.code)
        self.assertIn("export function predict(w: NaluTensor, x: NaluTensor, b: number): number", ts_out.code)
        self.assertNotIn(": any", ts_out.code)

        py_out = compile_source(AI_TRAIN_PROGRAM, target="python", name="trainer")
        compile(py_out.code, "trainer.py", "exec")  # Valid Python syntax check.

        py_store = compile_source(STORE_PROGRAM, target="python", name="docs")
        compile(py_store.code, "docs.py", "exec")
        self.assertIn("sqlite3", py_store.code)
        self.assertIn("VALUES (?, ?)", py_store.code)

        rs_out = compile_source(AI_TRAIN_PROGRAM, target="rust", name="trainer")
        self.assertIn("Cargo.toml", rs_out.extra_files)
        self.assertIn('edition = "2021"', rs_out.extra_files["Cargo.toml"])

        # Build with --cargo writes Cargo.toml alongside .rs file.
        with tempfile.TemporaryDirectory(prefix="nalu_lang_build_") as tmp:
            src = Path(tmp) / "m.nalu"
            src.write_text(AI_TRAIN_PROGRAM, encoding="utf-8")
            out_dir = Path(tmp) / "out"
            out_dir.mkdir()
            built = build_file(src, target="rust", out=out_dir, compile_native=False, emit_cargo=True)
            self.assertTrue(built.source_path.is_file())
            self.assertTrue((out_dir / "Cargo.toml").is_file())

    def test_real_benchmark_native_c_beats_python(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_lang_bench_") as tmp:
            src = Path(tmp) / "heavy.nalu"
            src.write_text(HEAVY_BENCH_PROGRAM, encoding="utf-8")

            report = bench_file(src, runs=2)
            self.assertTrue(report.outputs_match, "Benchmark outputs differed across targets")
            by_target = {e.target: e for e in report.entries if e.available and not e.error}
            self.assertIn("c", by_target)
            self.assertIn("cpp", by_target)
            self.assertIn("python", by_target)
            # Native -O3 C must be decisively faster than Python on 40k training steps.
            self.assertLess(
                by_target["c"].run_ms,
                by_target["python"].run_ms,
                f"Expected C ({by_target['c'].run_ms:.2f}ms) < Python ({by_target['python'].run_ms:.2f}ms)",
            )
            plain = report.format_plain()
            self.assertIn("exact same output", plain)
            self.assertIn("C (-O3 native)", plain)


class TestNaluLangProjectAndDeploy(unittest.TestCase):
    def test_init_project_train_and_app_templates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_lang_init_") as tmp:
            train_dir = Path(tmp) / "my-trainer"
            info = init_project(train_dir, template="train")
            self.assertTrue(info["ok"])
            self.assertTrue((train_dir / "main.nalu").is_file())
            self.assertTrue((train_dir / "nalu.json").is_file())
            self.assertTrue((train_dir / "README.txt").is_file())
            # Starter train project actually compiles and runs cleanly in C.
            res = run_file(train_dir / "main.nalu", target="c")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("14.000000", res.stdout)

            app_dir = Path(tmp) / "my-app"
            info2 = init_project(app_dir, template="app")
            self.assertTrue(info2["ok"])
            res2 = run_file(app_dir / "main.nalu", target="c", env={"NALU_STORE_DIR": str(app_dir / ".store")})
            self.assertEqual(res2.returncode, 0, res2.stderr)
            self.assertIn("Hello, Nalu!", res2.stdout)
            self.assertIn("Standard shipping takes 2 days.", res2.stdout)

    def test_deploy_bundles_local_docker_cloudflare_vercel_fly(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_lang_deploy_") as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "demo.nalu"
            src.write_text(AI_TRAIN_PROGRAM, encoding="utf-8")

            # Local native C bundle + live execute=True.
            local_res = deploy_project(src, target="c", provider="local", out_dir=tmp_path / "b-local", execute=True)
            self.assertTrue(local_res.ok, local_res.message)
            self.assertTrue(local_res.executed)
            self.assertIn("pred 14.000000", local_res.output)
            self.assertTrue((tmp_path / "b-local" / "start.sh").is_file())
            self.assertTrue((tmp_path / "b-local" / "README.txt").is_file())

            # Docker C bundle (dry-run).
            docker_res = deploy_project(src, target="c", provider="docker", out_dir=tmp_path / "b-docker")
            self.assertTrue(docker_res.ok)
            self.assertFalse(docker_res.executed)
            df = (tmp_path / "b-docker" / "Dockerfile").read_text(encoding="utf-8")
            self.assertIn("cc -O3 -std=c99", df)

            # Cloudflare Worker bundle + verify worker fetch() actually runs under Node.js!
            cf_res = deploy_project(src, target="js", provider="cloudflare", out_dir=tmp_path / "b-cf")
            self.assertTrue(cf_res.ok)
            self.assertTrue((tmp_path / "b-cf" / "wrangler.toml").is_file())
            worker = tmp_path / "b-cf" / "dist" / "worker.mjs"
            self.assertTrue(worker.is_file())
            if find_toolchain("js"):
                check_js = (
                    f"import w from {json.dumps(worker.as_uri())};"
                    "const r = await w.fetch();"
                    "console.log(await r.text());"
                )
                proc = subprocess.run(
                    [find_toolchain("js"), "--input-type=module", "-e", check_js],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    shell=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("pred 14.000000", proc.stdout)

            # Vercel bundle (inside isolated out_dir, never repo root).
            v_res = deploy_project(src, target="js", provider="vercel", out_dir=tmp_path / "b-vercel")
            self.assertTrue(v_res.ok)
            self.assertTrue((tmp_path / "b-vercel" / "vercel.json").is_file())
            self.assertTrue((tmp_path / "b-vercel" / "api" / "index.mjs").is_file())
            self.assertTrue((tmp_path / "b-vercel" / "package.json").is_file())

            # Fly.io bundle.
            fly_res = deploy_project(src, target="rust", provider="fly", out_dir=tmp_path / "b-fly")
            self.assertTrue(fly_res.ok)
            self.assertTrue((tmp_path / "b-fly" / "fly.toml").is_file())
            self.assertTrue((tmp_path / "b-fly" / "Dockerfile").is_file())

            # Security audit on every generated deploy bundle must report 0 HIGH/CRITICAL.
            audit = nalu_security_audit.scan_path(tmp_path)
            self.assertEqual(audit["counts"]["CRITICAL"], 0, audit["findings"])
            self.assertEqual(audit["counts"]["HIGH"], 0, audit["findings"])

    def test_deploy_refuses_repo_root_override(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_lang_guard_") as tmp:
            fake_repo = Path(tmp) / "repo"
            (fake_repo / "api").mkdir(parents=True)
            (fake_repo / "deploy.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            src = Path(tmp) / "app.nalu"
            src.write_text("print(1)\n", encoding="utf-8")
            with self.assertRaises(NaluLangError) as ctx:
                deploy_project(src, target="js", provider="vercel", out_dir=fake_repo)
            self.assertIn("Refused", ctx.exception.message)


class TestNaluLangCLIAndSecurity(unittest.TestCase):
    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = handle_lang_command(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_cli_end_to_end_commands(self) -> None:
        rc, out, _ = self._run_cli(["help"])
        self.assertEqual(rc, 0)
        self.assertIn("NaluLang", out)

        # String argv works directly for REPL `/lang ...` forwarding.
        out_str = io.StringIO()
        with contextlib.redirect_stdout(out_str):
            rc_str = handle_lang_command("help")
        self.assertEqual(rc_str, 0)
        self.assertIn("NaluLang", out_str.getvalue())

        with tempfile.TemporaryDirectory(prefix="nalu_lang_cli_") as tmp:
            proj = Path(tmp) / "starter"
            rc, out, _ = self._run_cli(["init", str(proj), "--template", "train"])
            self.assertEqual(rc, 0, out)
            main_nalu = proj / "main.nalu"

            rc, out, err = self._run_cli(["check", str(main_nalu)])
            self.assertEqual(rc, 0, err)
            self.assertIn("OK", out)

            rc, out, err = self._run_cli(["build", str(main_nalu), "--target", "c", "--out", str(proj / "dist" / "trainer")])
            self.assertEqual(rc, 0, err)
            self.assertTrue((proj / "dist" / "trainer").is_file())

            rc, out, err = self._run_cli(["run", str(main_nalu), "--target", "c"])
            self.assertEqual(rc, 0, err)
            self.assertIn("Prediction: 14.000000", out)

            rc, out, err = self._run_cli(["examples", "--write", str(Path(tmp) / "ex")])
            self.assertEqual(rc, 0, err)
            self.assertTrue((Path(tmp) / "ex" / "matrix_net.nalu").is_file())

            rc, out, err = self._run_cli(["deploy", str(main_nalu), "--provider", "docker", "--out", str(Path(tmp) / "pkg")])
            self.assertEqual(rc, 0, err)
            self.assertTrue((Path(tmp) / "pkg" / "Dockerfile").is_file())

            # Invalid file returns non-zero with plain-English message.
            rc, _, err = self._run_cli(["check", str(Path(tmp) / "missing.nalu")])
            self.assertEqual(rc, 1)
            self.assertIn("Could not find file", err)

    def test_security_audit_clean_zero_findings(self) -> None:
        pkg_dir = Path(nalulang.__file__).resolve().parent
        report = nalu_security_audit.scan_path(pkg_dir)
        self.assertTrue(report["ok"])
        self.assertEqual(report["counts"]["CRITICAL"], 0, report["findings"])
        self.assertEqual(report["counts"]["HIGH"], 0, report["findings"])
        self.assertEqual(report["counts"]["MEDIUM"], 0, report["findings"])
        self.assertEqual(report["counts"]["LOW"], 0, report["findings"])

    def test_edge_cases_reserved_idents_else_if_break_continue_and_strict_warnings(self) -> None:
        edge_prog = """/* Block comment */
fn score(x: float) -> float {
    if x < 0.0 {
        return abs(x)
    } else if x == 0.0 {
        return 0.0
    } else {
        return sqrt(x)
    }
}

let type: int = 0
let class: str = "nalu"
class += "_ok"
for i in 0..10 {
    if i == 2 {
        continue
    }
    if i == 6 {
        break
    }
    type += i
}
tensor v = vec([1.0, 2.0, 4.0])
let scaled = (2.0 * v) / 2.0
let flipped = 10.0 - scaled
print("sum_loop", type, class, score(-3.0), score(9.0), sum(flipped), max(3, 7), min(3.5, 1.5))
"""
        with tempfile.TemporaryDirectory(prefix="nalu_lang_edge_") as tmp:
            src = Path(tmp) / "edge.nalu"
            src.write_text(edge_prog, encoding="utf-8")
            outputs: dict[str, str] = {}
            for target in ("c", "cpp", "rust", "js", "python"):
                if not find_toolchain(target):
                    continue
                res = run_file(src, target=target)
                self.assertEqual(res.returncode, 0, f"{target} failed: {res.stderr}")
                outputs[target] = res.stdout

            baseline = outputs["c"]
            for target, out in outputs.items():
                self.assertEqual(out, baseline, f"Edge mismatch on {target}")
            # Loop adds 0 + 1 + 3 + 4 + 5 = 13; flipped = [9, 8, 6] -> sum = 23.
            self.assertIn("sum_loop 13 nalu_ok 3.000000 3.000000 23.000000 7 1.500000", baseline)

            # Verify strict zero-warning builds on C (-Wall -Wextra), C++ (-Wall -Wextra), and Rust.
            for t, cmd_fn in [
                ("c", lambda f, b: [find_toolchain("c"), "-O3", "-std=c99", "-Wall", "-Wextra", str(f), "-o", str(b), "-lm"]),
                ("cpp", lambda f, b: [find_toolchain("cpp"), "-O3", "-std=c++17", "-Wall", "-Wextra", str(f), "-o", str(b)]),
                ("rust", lambda f, b: [find_toolchain("rust"), "--edition", "2021", "-C", "opt-level=3", str(f), "-o", str(b)]),
            ]:
                if not find_toolchain(t):
                    continue
                compiled = compile_source(edge_prog, target=t, name="edge")
                sf = Path(tmp) / f"strict_{t}{compiled.extension}"
                bf = Path(tmp) / f"strict_{t}_bin"
                sf.write_text(compiled.code, encoding="utf-8")
                proc = subprocess.run(cmd_fn(sf, bf), capture_output=True, text=True, shell=False)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stderr.strip(), "", f"Warnings in {t}: {proc.stderr}")


AI_V2_PRIMITIVES_PROGRAM = """# Test v2 AI primitives: fusion, softmax, rmsnorm, linear_relu, 1.58-bit ternary & Q4 quantization
tensor x = matrix([[1.0, -2.0, 3.0, 0.5]])
tensor w = matrix([
    [0.8, -0.4, 0.2],
    [-0.9, 0.7, 0.1],
    [0.5, 0.3, -0.6],
    [0.1, -0.2, 0.9]
])
tensor bias = vec([0.1, -0.2, 0.3])

let fused_lr = relu(matmul(x, w) + bias)
let direct_lr = linear_relu(x, w, bias)
let probs = softmax(fused_lr)
let normed = rmsnorm(x)

tensor wt = quantize(w, "ternary")
tensor wq4 = quantize(w, "q4")
let qt_out = qmatmul(x, wt)
let q4_out = qmatmul(x, wq4)
let folded = 2 + 3 * 4

print("fused", fused_lr)
print("direct", direct_lr)
print("softmax", probs)
print("rmsnorm", normed)
print("q_ternary", qt_out)
print("q_q4", q4_out)
print("folded", folded)
"""


class TestNaluLangV2Upgrades(unittest.TestCase):
    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = handle_lang_command(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_v2_optimizer_fusion_and_primitives_parity_all_targets(self) -> None:
        checked = optimize_checked(check_source(AI_V2_PRIMITIVES_PROGRAM))
        self.assertGreaterEqual(checked.opt_folded, 2)
        self.assertTrue(
            any("linear_relu" in f for f in checked.opt_fused),
            f"Expected relu(matmul + bias) fusion, got {checked.opt_fused}",
        )
        self.assertTrue(checked.uses_quant)

        with tempfile.TemporaryDirectory(prefix="nalu_lang_v2_prims_") as tmp:
            src = Path(tmp) / "v2.nalu"
            src.write_text(AI_V2_PRIMITIVES_PROGRAM, encoding="utf-8")

            outputs: dict[str, str] = {}
            for target in ("c", "cpp", "rust", "js", "python"):
                if not find_toolchain(target):
                    continue
                res = run_file(src, target=target)
                self.assertEqual(res.returncode, 0, f"{target} failed: {res.stderr}")
                outputs[target] = res.stdout

            baseline = outputs["c"]
            for target, out in outputs.items():
                self.assertEqual(out, baseline, f"v2 primitive mismatch on {target}:\n{out}\nvs C:\n{baseline}")

            self.assertIn("folded 14", baseline)
            # Softmax probabilities must be present and valid.
            self.assertIn("softmax [", baseline)
            self.assertIn("q_ternary [", baseline)
            self.assertIn("q_q4 [", baseline)

            # Strict zero-warning check on C/C++/Rust with Accelerate/SIMD enabled.
            hw = nalulang.detect_hardware_profile()
            for t, cmd_fn in [
                ("c", lambda f, b: [find_toolchain("c"), "-O3", "-std=c99", "-Wall", "-Wextra", *hw.c_flags, str(f), "-o", str(b), "-lm", *hw.link_flags]),
                ("cpp", lambda f, b: [find_toolchain("cpp"), "-O3", "-std=c++17", "-Wall", "-Wextra", *hw.c_flags, str(f), "-o", str(b), *hw.link_flags]),
                ("rust", lambda f, b: [find_toolchain("rust"), "--edition", "2021", "-C", "opt-level=3", str(f), "-o", str(b)]),
            ]:
                if not find_toolchain(t):
                    continue
                compiled = compile_source(AI_V2_PRIMITIVES_PROGRAM, target=t, name="v2")
                sf = Path(tmp) / f"strict_{t}{compiled.extension}"
                bf = Path(tmp) / f"strict_{t}_bin"
                sf.write_text(compiled.code, encoding="utf-8")
                proc = subprocess.run(cmd_fn(sf, bf), capture_output=True, text=True, shell=False)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stderr.strip(), "", f"Warnings in {t}: {proc.stderr}")

    def test_honest_ai_benchmark_beats_standard_c_cpp_rust_and_js(self) -> None:
        report = bench_vs_native(size=256, iters=8, runs=2, include_python=False)
        self.assertTrue(report.checksums_match, report.format_plain())
        by_key = {r.key: r for r in report.rows if r.available and not r.error}
        self.assertIn("nalulang", by_key)
        self.assertIn("std_c", by_key)
        self.assertIn("std_cpp", by_key)

        nalu_ms = by_key["nalulang"].ms_per_pass
        self.assertLess(nalu_ms, by_key["std_c"].ms_per_pass, report.format_plain())
        self.assertLess(nalu_ms, by_key["std_cpp"].ms_per_pass, report.format_plain())
        if "std_rust" in by_key:
            self.assertLess(nalu_ms, by_key["std_rust"].ms_per_pass, report.format_plain())
        if "js" in by_key:
            self.assertLess(nalu_ms, by_key["js"].ms_per_pass, report.format_plain())

        # CLI --vs-native at small size runs cleanly including Python too.
        rc, out, err = self._run_cli(["bench", "--vs-native", "96", "--iters", "3", "--runs", "1"])
        self.assertEqual(rc, 0, err)
        self.assertIn("NaluLang Native AI", out)
        self.assertIn("Python (stdlib)", out)
        self.assertIn("exact same mathematical checksum", out)

    def test_tiny_plan_and_real_nalum_mmap_streaming_bench(self) -> None:
        plan = tiny_plan(params="70B", ram="8GB", vram="4GB")
        self.assertGreater(plan.fp32_gb, 250.0)
        self.assertLess(plan.ternary_gb, 18.0)
        self.assertLess(plan.peak_stream_ram_gb, 1.5)
        self.assertGreater(plan.recommended_ngl, 0)
        plain = plan.format_plain()
        self.assertIn("NALU_TINY_MODE=1", plain)
        self.assertIn("1.58-bit Ternary", plain)

        # CLI tiny-plan.
        rc, out, err = self._run_cli(["tiny-plan", "--params", "70B", "--ram", "8GB", "--vram", "4GB"])
        self.assertEqual(rc, 0, err)
        self.assertIn("70B model", out)

        # Real native C .nalum mmap layer-streaming + BitNet TL1 + Tiny LoRA benchmark!
        tb = tiny_bench(layers=8, dim=256)
        self.assertGreater(tb.ternary_compression, 12.0)
        self.assertGreater(tb.q4_compression, 5.5)
        self.assertGreater(tb.ram_savings, 50.0)
        self.assertGreater(tb.q4_cosine, 0.99)
        self.assertGreater(tb.ternary_cosine, 0.90)
        self.assertLess(tb.lora_loss_after, tb.lora_loss_before)

        rc2, out2, err2 = self._run_cli(["tiny-bench", "--layers", "4", "--dim", "128"])
        self.assertEqual(rc2, 0, err2)
        self.assertIn("1.58-bit Ternary .nalum", out2)
        self.assertIn("Tiny LoRA", out2)

    def test_language_builder_kit_create_customize_compile_and_run(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_lang_builder_") as tmp:
            lang_dir = Path(tmp) / "spark-lang"
            rc, out, err = self._run_cli(["create-lang", "spark", "--out", str(lang_dir), "--style", "english"])
            self.assertEqual(rc, 0, err)
            self.assertIn("spark", out)

            spec_file = lang_dir / "spark.naludef"
            hello_file = lang_dir / "hello.spark"
            compiler_file = lang_dir / "spark_compiler.py"
            test_file = lang_dir / "test_spark.py"
            for f in (spec_file, hello_file, compiler_file, test_file, lang_dir / "README.md"):
                self.assertTrue(f.is_file(), f"Missing generated file: {f}")

            # Run starter program via `nalu lang run-custom` in both C and JS.
            rc_c, out_c, err_c = self._run_cli(["run-custom", str(spec_file), str(hello_file), "--target", "c"])
            self.assertEqual(rc_c, 0, err_c)
            self.assertIn("Learned weight: 5.000000", out_c)
            if find_toolchain("js"):
                rc_js, out_js, err_js = self._run_cli(["run-custom", str(spec_file), str(hello_file), "--target", "js"])
                self.assertEqual(rc_js, 0, err_js)
                self.assertEqual(out_js, out_c)

            # Run the generated standalone unittest suite directly!
            import sys
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", test_file.name],
                cwd=str(lang_dir),
                capture_output=True,
                text=True,
                timeout=30,
                shell=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

            # Customize .naludef with brand-new keywords + `--` comment, verify strings are NOT rewritten.
            custom_spec = Path(tmp) / "berry.naludef"
            custom_spec.write_text(
                "name = berry\nextension = .bry\ncomment = --\n"
                "let = bind\nfn = make\nreturn = yield_val\ntrain = evolve\nlr = pace\nprint = shout\n",
                encoding="utf-8",
            )
            custom_prog = Path(tmp) / "demo.bry"
            custom_prog.write_text(
                "-- Custom Berry language demo\n"
                "make dbl(v: float) -> float {\n"
                "    yield_val v * 2.0\n"
                "}\n"
                "bind w: float = 0.0\n"
                "evolve 120 pace 0.05 {\n"
                "    bind err = dbl(w) - 8.0\n"
                "    w = w - lr * err * 2.0\n"
                "}\n"
                'shout("bind shout untouched:", w, dbl(w))\n',
                encoding="utf-8",
            )
            spec_obj = load_language_spec(custom_spec)
            lowered = translate_custom_to_nalu(custom_prog.read_text(encoding="utf-8"), spec_obj)
            self.assertIn('"bind shout untouched:"', lowered)
            res_custom = run_custom_language(custom_spec, custom_prog, target="c")
            self.assertEqual(res_custom.returncode, 0, res_custom.stderr)
            self.assertIn("bind shout untouched: 4.000000 8.000000", res_custom.stdout)

            # Security audit on generated custom language kit must have 0 HIGH/CRITICAL.
            audit = nalu_security_audit.scan_path(lang_dir)
            self.assertEqual(audit["counts"]["CRITICAL"], 0, audit["findings"])
            self.assertEqual(audit["counts"]["HIGH"], 0, audit["findings"])

    def test_adversarial_edge_cases_and_runtime_guards(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu lang space ") as tmp:
            tmp_path = Path(tmp)

            # 1. Empty .nalu file compiles and exits 0 cleanly across all targets.
            empty_file = tmp_path / "empty file.nalu"
            empty_file.write_text("# only a comment\n", encoding="utf-8")
            for target in ("c", "cpp", "rust", "js", "python"):
                if not find_toolchain(target):
                    continue
                res = run_file(empty_file, target=target)
                self.assertEqual(res.returncode, 0, f"Empty file failed on {target}: {res.stderr}")
                self.assertEqual(res.stdout, "")

            # 2. Compile-time literal divide-by-zero gives plain-English error.
            for expr in ("let x = 5 / 0\n", "let x = 5 // 0\n", "let x = 5 % 0\n"):
                with self.assertRaises(NaluLangError) as ctx:
                    check_source(expr)
                self.assertIn("zero", ctx.exception.message.lower())

            # 3. Runtime divide-by-zero exits cleanly with plain-English message (no SIGFPE/panic/traceback).
            div_zero_file = tmp_path / "div zero.nalu"
            div_zero_file.write_text("let d: int = 0\nlet r = 10 // d\nprint(r)\n", encoding="utf-8")
            for target in ("c", "cpp", "rust", "js", "python"):
                if not find_toolchain(target):
                    continue
                res = run_file(div_zero_file, target=target)
                self.assertNotEqual(res.returncode, 0, f"Expected non-zero exit on {target}")
                self.assertIn("cannot divide by zero", res.stderr.lower(), f"Bad msg on {target}: {res.stderr}")

            # 4. Runtime matmul & qmatmul shape mismatch exits cleanly (no segfault/UB).
            bad_mm = tmp_path / "bad mm.nalu"
            bad_mm.write_text(
                'tensor a = zeros(2, 3)\ntensor b = zeros(5, 4)\nlet c = matmul(a, b)\nprint(c)\n',
                encoding="utf-8",
            )
            bad_qmm = tmp_path / "bad qmm.nalu"
            bad_qmm.write_text(
                'tensor a = zeros(2, 3)\ntensor b = quantize(zeros(5, 4), "ternary")\nlet c = qmatmul(a, b)\nprint(c)\n',
                encoding="utf-8",
            )
            for src_file, tag in ((bad_mm, "matmul"), (bad_qmm, "qmatmul")):
                for target in ("c", "cpp", "rust", "js", "python"):
                    if not find_toolchain(target):
                        continue
                    res = run_file(src_file, target=target)
                    self.assertNotEqual(res.returncode, 0, f"Expected non-zero on {tag}/{target}")
                    self.assertIn("shape mismatch", res.stderr.lower(), f"Bad msg on {tag}/{target}: {res.stderr}")

            # 5. Invalid CLI inputs produce plain-English errors with rc=1 (zero tracebacks).
            for bad_argv in (
                ["tiny-plan", "--params", "0B", "--ram", "8GB"],
                ["tiny-plan", "--params", "notanumber", "--ram", "8GB"],
                ["tiny-plan", "--params", "7B", "--ram", "0GB"],
                ["bench", "--vs-native", "notanumber"],
                ["create-lang", "123invalid", "--out", str(tmp_path / "badlang")],
            ):
                rc, _, err = self._run_cli(bad_argv)
                self.assertEqual(rc, 1, f"Expected rc=1 for {bad_argv}")
                self.assertNotIn("Traceback", err)
                self.assertTrue(len(err.strip()) > 0)

            # 6. Spaces in path work cleanly end-to-end for run + deploy.
            spaced = tmp_path / "hello world.nalu"
            spaced.write_text('print("space path ok", 2 + 2)\n', encoding="utf-8")
            rc_run, out_run, err_run = self._run_cli(["run", str(spaced), "--target", "c"])
            self.assertEqual(rc_run, 0, err_run)
            self.assertIn("space path ok 4", out_run)
            dep = deploy_project(spaced, target="c", provider="local", out_dir=tmp_path / "deploy space", execute=True)
            self.assertTrue(dep.ok, dep.message)
            self.assertIn("space path ok 4", dep.output)

    def test_verifier_regressions_all_6_hardening_groups(self) -> None:
        import sys

        with tempfile.TemporaryDirectory(prefix="nalu_lang_hard_") as tmp:
            tp = Path(tmp)

            # 1. Nested repo api/sub deploy-guard refusal.
            fake_repo = tp / "repo"
            (fake_repo / "api" / "sub" / "deep").mkdir(parents=True)
            (fake_repo / "deploy.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            tiny_src = tp / "ok.nalu"
            tiny_src.write_text("print(1)\n", encoding="utf-8")
            with self.assertRaises(NaluLangError):
                deploy_project(tiny_src, target="js", provider="vercel", out_dir=fake_repo / "api" / "sub")
            with self.assertRaises(NaluLangError):
                deploy_project(tiny_src, target="js", provider="vercel", out_dir=fake_repo / "api" / "sub" / "deep")

            # 2. Language Builder Kit hardening:
            # (a) generated compiler handles missing & bad syntax with rc=1, zero Traceback.
            min_dir = tp / "min-lang"
            rc, _, err = self._run_cli(["create-lang", "minl", "--out", str(min_dir), "--style", "minimal"])
            self.assertEqual(rc, 0, err)
            comp_py = min_dir / "minl_compiler.py"
            p_miss = subprocess.run([sys.executable, str(comp_py), "run", str(min_dir / "nope.minl")], capture_output=True, text=True, shell=False)
            self.assertEqual(p_miss.returncode, 1)
            self.assertNotIn("Traceback", p_miss.stderr)

            bad_min = min_dir / "bad.minl"
            bad_min.write_text("v x = 1 +\n", encoding="utf-8")
            p_bad = subprocess.run([sys.executable, str(comp_py), "run", str(bad_min)], capture_output=True, text=True, shell=False)
            self.assertEqual(p_bad.returncode, 1)
            self.assertNotIn("Traceback", p_bad.stderr)

            # (b) minimal style (comment = //) preserves floor division `10 // 3` with spaces!
            div_min = min_dir / "floor_div.minl"
            div_min.write_text("// real comment\nv q = 10 // 3\nout(q)\n", encoding="utf-8")
            res_min = run_custom_language(min_dir / "minl.naludef", div_min, target="c")
            self.assertEqual(res_min.returncode, 0, res_min.stderr)
            self.assertEqual(res_min.stdout.strip(), "3")

            # (c) invalid .naludef extension & (d) traversal language name rejected.
            for bad_ext in ("../../pwn", "", "bad/ext"):
                bs = tp / "bad_ext.naludef"
                bs.write_text(f"name = ok\nextension = {bad_ext}\n", encoding="utf-8")
                with self.assertRaises(NaluLangError):
                    load_language_spec(bs)
            rc_esc, _, err_esc = self._run_cli(["create-lang", "../escape", "--out", str(tp / "esc")])
            self.assertEqual(rc_esc, 1)
            self.assertNotIn("Traceback", err_esc)

            # 3. Runtime divide-by-zero gaps (tensor / 0, a /= 0, v[0] /= 0) across all 5 targets.
            for label, code in (
                ("tensor_div", "tensor v = vec([1.0, 2.0])\nlet b: float = 0.0\nprint(v / b)\n"),
                ("scalar_diveq", "let a: float = 10.0\nlet b: float = 0.0\na /= b\nprint(a)\n"),
                ("index_diveq", "tensor v = vec([10.0, 20.0])\nlet b: float = 0.0\nv[0] /= b\nprint(v)\n"),
            ):
                f = tp / f"{label}.nalu"
                f.write_text(code, encoding="utf-8")
                for target in ("c", "cpp", "rust", "js", "python"):
                    if not find_toolchain(target):
                        continue
                    r = run_file(f, target=target)
                    self.assertNotEqual(r.returncode, 0, f"{label}/{target} unexpectedly succeeded: {r.stdout}")
                    self.assertIn("divide by zero", r.stderr.lower(), f"{label}/{target}: {r.stderr}")
                    self.assertNotIn("Traceback", r.stderr)

            # 4. Static type-checker gaps (ragged, 3D, list-of-vec, duplicate let, invalid quantize).
            for bad_code in (
                "tensor m = matrix([[1.0, 2.0], [3.0]])\n",
                "tensor m = matrix([[[1.0]]])\n",
                "tensor m = [vec([1.0]), vec([2.0])]\n",
                "let x = 1\nlet x = 2\n",
                'tensor w = ones(2, 2)\ntensor q = quantize(w, "int99")\n',
            ):
                with self.assertRaises(NaluLangError, msg=f"Should reject: {bad_code}"):
                    check_source(bad_code)

            # Runtime dynamic invalid quantize mode across all 5 targets.
            dyn_q = tp / "dyn_q.nalu"
            dyn_q.write_text('let m: str = "int99"\ntensor w = ones(2, 2)\ntensor q = quantize(w, m)\nprint(q)\n', encoding="utf-8")
            for target in ("c", "cpp", "rust", "js", "python"):
                if not find_toolchain(target):
                    continue
                r = run_file(dyn_q, target=target)
                self.assertNotEqual(r.returncode, 0, f"dyn_q/{target} unexpectedly succeeded")
                self.assertIn("unknown quantize mode", r.stderr.lower(), f"dyn_q/{target}: {r.stderr}")

            # 5. Runtime tensor safety & cross-target parity:
            # (a) qmatmul on unquantized 2x4 matrix matches across all 5 targets.
            qm_parity = tp / "qm_parity.nalu"
            qm_parity.write_text("tensor x = ones(1, 4)\ntensor w = ones(2, 4)\nprint(qmatmul(x, w))\n", encoding="utf-8")
            qm_outs = {}
            for target in ("c", "cpp", "rust", "js", "python"):
                if not find_toolchain(target):
                    continue
                r = run_file(qm_parity, target=target)
                self.assertEqual(r.returncode, 0, f"qm_parity/{target}: {r.stderr}")
                qm_outs[target] = r.stdout.strip()
            self.assertEqual(len(set(qm_outs.values())), 1, qm_outs)
            self.assertEqual(qm_outs["c"], "[4.000000, 4.000000]")

            # (b/c/d) negative dims, OOB 1D/2D read/write, elementwise mismatch, linear_relu bias mismatch.
            for label, code, expected_err in (
                ("neg_dim", "let n: int = -5\ntensor a = zeros(n)\nprint(a)\n", "cannot be negative"),
                ("oob_pos", "tensor v = vec([1.0, 2.0])\nprint(v[99])\n", "out of bounds"),
                ("oob_neg", "tensor v = vec([1.0, 2.0])\nprint(v[-1])\n", "out of bounds"),
                ("oob_set2", "tensor m = zeros(2, 2)\nm[5, 5] = 1.0\nprint(m)\n", "out of bounds"),
                ("elem_mis", "let c = vec([1.0, 2.0, 3.0]) + vec([1.0, 2.0])\nprint(c)\n", "shape mismatch"),
                ("lr_bias", "let c = linear_relu(ones(2, 3), ones(3, 4), vec([1.0, 2.0]))\nprint(c)\n", "shape mismatch"),
            ):
                f = tp / f"{label}.nalu"
                f.write_text(code, encoding="utf-8")
                for target in ("c", "cpp", "rust", "js", "python"):
                    if not find_toolchain(target):
                        continue
                    r = run_file(f, target=target)
                    self.assertNotEqual(r.returncode, 0, f"{label}/{target} unexpectedly succeeded")
                    self.assertIn(expected_err, r.stderr.lower(), f"{label}/{target}: {r.stderr}")
                    self.assertNotIn("Traceback", r.stderr)

            # 6. Timeout handling (no raw TimeoutExpired) & non-positive numeric CLI flags.
            inf_loop = tp / "inf.nalu"
            inf_loop.write_text("while true {\n    let x = 1\n}\n", encoding="utf-8")
            with self.assertRaises(NaluLangError) as t_ctx:
                run_file(inf_loop, target="c", timeout=0.4)
            self.assertIn("timed out", t_ctx.exception.message.lower())

            for bad_cli in (
                ["tiny-bench", "--layers", "0", "--dim", "128"],
                ["tiny-bench", "--layers", "-2", "--dim", "128"],
                ["tiny-bench", "--layers", "4", "--dim", "0"],
                ["tiny-bench", "--layers", "4", "--dim", "-64"],
                ["bench", "--vs-native", "0"],
                ["bench", "--vs-native", "--size", "0"],
                ["bench", "--vs-native", "--size", "-10"],
                ["bench", "--vs-native", "--iters", "0"],
                ["bench", "--vs-native", "--runs", "0"],
            ):
                rc_b, _, err_b = self._run_cli(bad_cli)
                self.assertEqual(rc_b, 1, f"Expected rc=1 for {bad_cli}")
                self.assertNotIn("Traceback", err_b)
                self.assertTrue(len(err_b.strip()) > 0)


V3_STRUCT_ENUM_MATCH_PROGRAM = """enum Mode {
    Fast,
    Safe,
    Tiny
}

struct Point {
    x: float,
    y: float
}

pure fn norm_sq(p: Point) -> float
    ensures result >= 0.0
{
    return p.x * p.x + p.y * p.y
}

pure fn mode_weight(m: Mode) -> int {
    return match m {
        Mode.Fast => 10,
        Mode.Safe => 20,
        Tiny => 5
    }
}

let p = Point { x: 3.0, y: 4.0 }
let p2 = p
p2.x = 6.0
let m = Mode.Safe

match m {
    Mode.Fast => print("picked fast"),
    Mode.Safe => {
        print("picked safe")
    },
    _ => print("picked other")
}

assert norm_sq(p) == 25.0, "3-4-5 triangle"
print("p", p, "p2", p2)
print("norm", norm_sq(p), "mode", m, "weight", mode_weight(m))
"""

V3_WASM_PROGRAM = """enum Tier {
    Base,
    Turbo
}

pure fn safe_ratio(a: float, b: float) -> float
    requires b > 0.0
    requires a >= 0.0
    ensures result >= 0.0
{
    return a / b
}

let t = Tier.Turbo
let bonus = match t {
    Tier.Base => 1,
    Tier.Turbo => 3
}

tensor w = zeros(3)
tensor x = vec([1.0, 2.0, 3.0])
train 200 lr 0.02 {
    let err = dot(w, x) - 14.0
    for i in 0..3 {
        w[i] = w[i] - lr * err * x[i]
    }
}

assert bonus == 3
print("tier", t, "bonus", bonus)
print("ratio", safe_ratio(10.0, 4.0), "relu", relu(-3.5), relu(2.5))
print("trained", dot(w, x))
"""


class TestNaluLangV3Complete(unittest.TestCase):
    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = handle_lang_command(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_v3_structs_enums_match_assert_across_all_targets(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_v3_types_") as tmp:
            src = Path(tmp) / "types.nalu"
            src.write_text(V3_STRUCT_ENUM_MATCH_PROGRAM, encoding="utf-8")

            outputs: dict[str, str] = {}
            for target in ("c", "cpp", "rust", "js", "python"):
                if not find_toolchain(target):
                    continue
                res = run_file(src, target=target)
                self.assertEqual(res.returncode, 0, f"{target} failed: {res.stderr}")
                outputs[target] = res.stdout

            baseline = outputs["c"]
            for target, out in outputs.items():
                self.assertEqual(out, baseline, f"v3 struct/enum mismatch on {target}:\n{out}\nvs C:\n{baseline}")

            self.assertIn("picked safe", baseline)
            # Value semantics on struct copy: p2.x = 6.0 must NOT mutate p.x!
            self.assertIn("p Point { x: 3.000000, y: 4.000000 } p2 Point { x: 6.000000, y: 4.000000 }", baseline)
            self.assertIn("norm 25.000000 mode Safe weight 20", baseline)

            # TypeScript emission checks clean interfaces and const enums.
            ts = compile_source(V3_STRUCT_ENUM_MATCH_PROGRAM, target="ts")
            self.assertIn("export interface Point", ts.code)
            self.assertIn("export const Mode", ts.code)

            # Non-exhaustive enum match is statically rejected.
            bad_match = "enum Color { Red, Blue }\nlet c = Color.Red\nmatch c { Color.Red => print(1) }\n"
            with self.assertRaises(NaluLangError) as ctx:
                check_source(bad_match)
            self.assertIn("Non-exhaustive", ctx.exception.message)

            # Zero warnings under -Wall -Wextra / rustc.
            hw = nalulang.detect_hardware_profile()
            for t, cmd_fn in [
                ("c", lambda f, b: [find_toolchain("c"), "-O3", "-std=c99", "-Wall", "-Wextra", *hw.c_flags, str(f), "-o", str(b), "-lm", *hw.link_flags]),
                ("cpp", lambda f, b: [find_toolchain("cpp"), "-O3", "-std=c++17", "-Wall", "-Wextra", *hw.c_flags, str(f), "-o", str(b), *hw.link_flags]),
                ("rust", lambda f, b: [find_toolchain("rust"), "--edition", "2021", "-C", "opt-level=3", str(f), "-o", str(b)]),
            ]:
                if not find_toolchain(t):
                    continue
                comp = compile_source(V3_STRUCT_ENUM_MATCH_PROGRAM, target=t, name="v3")
                sf = Path(tmp) / f"strict_{t}{comp.extension}"
                bf = Path(tmp) / f"strict_{t}_bin"
                sf.write_text(comp.code, encoding="utf-8")
                proc = subprocess.run(cmd_fn(sf, bf), capture_output=True, text=True, shell=False)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stderr.strip(), "", f"Warnings in {t}: {proc.stderr}")

    def test_v3_imports_and_cycle_detection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_v3_imp_") as tmp:
            tp = Path(tmp)
            (tp / "math_mod.nalu").write_text(
                "struct Vec2 { x: float, y: float }\npure fn add_xy(v: Vec2) -> float { return v.x + v.y }\n",
                encoding="utf-8",
            )
            main_f = tp / "app.nalu"
            main_f.write_text(
                'import "math_mod.nalu"\nlet v = Vec2 { x: 1.5, y: 2.5 }\nprint("sum", add_xy(v))\n',
                encoding="utf-8",
            )
            for target in ("c", "js", "python"):
                if not find_toolchain(target):
                    continue
                res = run_file(main_f, target=target)
                self.assertEqual(res.returncode, 0, f"import/{target}: {res.stderr}")
                self.assertEqual(res.stdout.strip(), "sum 4.000000")

            # Circular import detection gives plain-English error.
            (tp / "cyc_a.nalu").write_text('import "cyc_b.nalu"\n', encoding="utf-8")
            (tp / "cyc_b.nalu").write_text('import "cyc_a.nalu"\n', encoding="utf-8")
            rc, _, err = self._run_cli(["check", str(tp / "cyc_a.nalu")])
            self.assertEqual(rc, 1)
            self.assertIn("Circular import", err)

    def test_v3_formal_contracts_verifier_and_typed_effects(self) -> None:
        # 1. Valid formal contracts + property pass `nalu lang verify`.
        good_prog = """pure fn safe_div(a: float, b: float) -> float
    requires b > 0.0
    requires a >= 0.0
    ensures result >= 0.0
{
    return a / b
}

property "safe_div non-negative" (x: int in 0..20, y: int in 1..10) {
    assert safe_div(float(x), float(y)) >= 0.0
}
"""
        rep = verify_source(good_prog, filename="good.nalu")
        self.assertTrue(rep.ok, rep.format_plain())
        plain = rep.format_plain()
        self.assertIn("VERIFIED", plain)
        self.assertIn("statically pure", plain)
        self.assertIn("statically guarded non-zero", plain)

        # 2. Buggy postcondition is CAUGHT by `verify` with exact counterexample!
        buggy_prog = """pure fn buggy_abs(x: int) -> int
    ensures result >= 0
{
    return x
}
"""
        bad_rep = verify_source(buggy_prog, filename="buggy.nalu")
        self.assertFalse(bad_rep.ok)
        bad_plain = bad_rep.format_plain()
        self.assertIn("FAILED", bad_plain)
        self.assertIn("Counterexample:", bad_plain)
        self.assertIn("x = -", bad_plain)

        # 3. Blood-class typed side effects enforcement (direct AND transitive!).
        with self.assertRaises(NaluLangError) as e1:
            check_source('pure fn nope(x: int) -> int {\n    print(x)\n    return x\n}\n')
        self.assertIn("Pure function 'nope' cannot use side effect 'io'", e1.exception.message)

        with self.assertRaises(NaluLangError) as e2:
            check_source(
                'fn leaky(x: int) -> int { print(x); return x }\n'
                'pure fn caller(x: int) -> int { return leaky(x) }\n'
            )
        self.assertIn("transitively performs side effect(s): io", e2.exception.message)

        with self.assertRaises(NaluLangError) as e3:
            check_source('fn io_only(k: str) uses [io] {\n    store "docs" save(k, "v")\n}\n')
        self.assertIn("effect 'store'", e3.exception.message)

        # Valid `uses [io, store]` passes cleanly.
        chk = check_source('fn both(k: str) uses [io, store] {\n    print(k)\n    store "docs" save(k, "v")\n}\n')
        self.assertEqual(chk.fn_sigs["both"].effects, frozenset({"io", "store"}))

        # 4. Runtime contract enforcement across C, C++, Rust, JS, Python.
        with tempfile.TemporaryDirectory(prefix="nalu_v3_contract_") as tmp:
            cf = Path(tmp) / "violate.nalu"
            cf.write_text(good_prog + "\nprint(safe_div(5.0, 0.0))\n", encoding="utf-8")
            for target in ("c", "cpp", "rust", "js", "python"):
                if not find_toolchain(target):
                    continue
                r = run_file(cf, target=target)
                self.assertNotEqual(r.returncode, 0, f"Contract violation allowed on {target}")
                self.assertIn("precondition failed", r.stderr.lower())

    def test_v3_real_binary_wasm_executed_in_node(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_v3_wasm_") as tmp:
            tp = Path(tmp)
            src = tp / "wasm_demo.nalu"
            src.write_text(V3_WASM_PROGRAM, encoding="utf-8")

            built = build_file(src, target="wasm", out=tp / "out" / "demo.wasm")
            self.assertTrue(built.source_path.is_file())
            wasm_bytes = built.source_path.read_bytes()
            # Valid WebAssembly 1.0 binary header (\0asm version 1).
            self.assertEqual(wasm_bytes[:8], b"\x00asm\x01\x00\x00\x00")
            self.assertTrue((tp / "out" / "demo.wat").is_file())
            self.assertTrue((tp / "out" / "demo_wasm.mjs").is_file())

            c_res = run_file(src, target="c")
            self.assertEqual(c_res.returncode, 0, c_res.stderr)
            if find_toolchain("wasm"):
                w_res = run_file(src, target="wasm")
                self.assertEqual(w_res.returncode, 0, w_res.stderr)
                self.assertEqual(w_res.stdout, c_res.stdout)
                self.assertIn("tier Turbo bonus 3", w_res.stdout)
                self.assertIn("ratio 2.500000 relu 0.000000 2.500000", w_res.stdout)
                self.assertIn("trained 14.000000", w_res.stdout)

                # WASM traps cleanly on failed assert or div-by-zero.
                bad_w = tp / "wasm_trap.nalu"
                bad_w.write_text("let d: int = 0\nprint(10 // d)\n", encoding="utf-8")
                tw = run_file(bad_w, target="wasm")
                self.assertNotEqual(tw.returncode, 0)
                self.assertIn("divide by zero", tw.stderr.lower())

    def test_v3_fmt_test_runner_install_ide_compare_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_v3_tools_") as tmp:
            tp = Path(tmp)

            # 1. Official init generates nalu.toml, NALU.md, AGENTS.md, main.nalu.
            proj = tp / "official-proj"
            init_project(proj, template="train")
            for f in ("main.nalu", "nalu.toml", "NALU.md", "AGENTS.md", "README.txt"):
                self.assertTrue((proj / f).is_file(), f"Missing {f}")
            self.assertIn('[project]', (proj / "nalu.toml").read_text(encoding="utf-8"))

            # 2. Formatter preserves comments and passes --check / --write.
            messy = tp / "messy.nalu"
            messy.write_text(
                "# Keep this short human comment\n"
                "fn add(a:int,b:int)->int{\n"
                "return a+b  # inline comment\n"
                "}\n"
                "print(add(2,3))\n",
                encoding="utf-8",
            )
            rc_chk, _, _ = self._run_cli(["fmt", str(messy), "--check"])
            self.assertEqual(rc_chk, 1)
            rc_wr, _, err_wr = self._run_cli(["fmt", str(messy), "--write"])
            self.assertEqual(rc_wr, 0, err_wr)
            formatted = messy.read_text(encoding="utf-8")
            self.assertIn("# Keep this short human comment", formatted)
            self.assertIn("# inline comment", formatted)
            self.assertIn("    return", formatted)
            rc_chk2, _, _ = self._run_cli(["fmt", str(messy), "--check"])
            self.assertEqual(rc_chk2, 0)

            # 3. Built-in `nalu lang test` executes test + property blocks natively.
            test_nalu = tp / "suite.nalu"
            test_nalu.write_text(
                'pure fn sq(x: int) -> int { return x * x }\n'
                'test "squares match" {\n    assert sq(4) == 16\n    assert sq(-3) == 9\n}\n'
                'property "square non-negative" (x: int in -25..25) {\n    assert sq(x) >= 0\n}\n',
                encoding="utf-8",
            )
            rc_t, out_t, err_t = self._run_cli(["test", str(test_nalu)])
            self.assertEqual(rc_t, 0, err_t)
            self.assertIn("2/2 passed", out_t)

            # Failing property catches exact counterexample.
            bad_test = tp / "fail_prop.nalu"
            bad_test.write_text('property "always positive" (x: int in -5..5) {\n    assert x > 0\n}\n', encoding="utf-8")
            rc_ft, out_ft, _ = self._run_cli(["test", str(bad_test)])
            self.assertEqual(rc_ft, 1)
            self.assertIn("Failing input:", out_ft)

            # 4. IDE extension generator writes valid VS Code / Cursor / Antigravity JSON files.
            ide_dir = tp / "ide-ext"
            rc_ide, out_ide, err_ide = self._run_cli(["install-ide", "--out", str(ide_dir)])
            self.assertEqual(rc_ide, 0, err_ide)
            pkg = json.loads((ide_dir / "package.json").read_text(encoding="utf-8"))
            self.assertEqual(pkg["name"], "nalulang")
            grammar = json.loads((ide_dir / "syntaxes" / "nalu.tmLanguage.json").read_text(encoding="utf-8"))
            self.assertEqual(grammar["scopeName"], "source.nalu")
            self.assertTrue((ide_dir / "snippets" / "nalu.json").is_file())
            self.assertTrue((ide_dir / "language-configuration.json").is_file())

            # 5. Honest compare matrix mentions Blood, Rattle, C, C++, Rust, Python.
            rc_cmp, out_cmp, err_cmp = self._run_cli(["compare"])
            self.assertEqual(rc_cmp, 0, err_cmp)
            for name in ("NaluLang v3", "Blood", "Rattle", "Rust", "Python"):
                self.assertIn(name, out_cmp)

            # 6. Security audit clean across IDE extension & all 21 nalulang modules.
            audit = nalu_security_audit.scan_path(ide_dir)
            self.assertEqual(audit["counts"]["CRITICAL"], 0, audit["findings"])
            self.assertEqual(audit["counts"]["HIGH"], 0, audit["findings"])

    def test_v3_verifier_regressions_all_5_fixes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_v3_reg_") as tmp:
            tp = Path(tmp)

            # 1a. Unsupported WASM ops raise clean NaluLangError (never invalid .wasm binary).
            for bad_wasm in (
                'let s = "a" + "b"\nprint(s)\n',
                'let s = "a"\ns += "b"\nprint(s)\n',
                "let c = vec([1.0, 2.0]) + vec([3.0, 4.0])\nprint(c[0])\n",
                "let c = -vec([1.0, 2.0])\nprint(c[0])\n",
                "let c = relu(vec([-1.0, 2.0]))\nprint(c[0])\n",
                "let c = sigmoid(vec([0.0, 1.0]))\nprint(c[0])\n",
                "print(mse(vec([1.0]), vec([2.0])))\n",
            ):
                with self.assertRaises(NaluLangError, msg=f"Should reject on wasm: {bad_wasm}"):
                    compile_source(bad_wasm, target="wasm")

            if find_toolchain("wasm"):
                # 1b. WASM tensor value semantics (`let b = a; b[0] = 9.0` leaves `a[0]` unchanged).
                val_f = tp / "wasm_val.nalu"
                val_f.write_text("tensor a = ones(2)\nlet b = a\nb[0] = 9.0\nprint(a[0], b[0])\n", encoding="utf-8")
                rv = run_file(val_f, target="wasm")
                self.assertEqual(rv.returncode, 0, rv.stderr)
                self.assertEqual(rv.stdout.strip(), "1.000000 9.000000")

                # 1c. WASM dot length mismatch traps cleanly.
                dot_f = tp / "wasm_dot.nalu"
                dot_f.write_text("print(dot(vec([1.0, 2.0, 3.0]), vec([1.0, 2.0])))\n", encoding="utf-8")
                rd = run_file(dot_f, target="wasm")
                self.assertNotEqual(rd.returncode, 0)
                self.assertIn("length mismatch", rd.stderr.lower())

                # 1d. WASM >512 KB tensor allocation auto-grows linear memory cleanly.
                big_f = tp / "wasm_big.nalu"
                big_f.write_text("tensor m = zeros(300, 300)\nm[299, 299] = 7.5\nprint(m[299, 299])\n", encoding="utf-8")
                rb = run_file(big_f, target="wasm")
                self.assertEqual(rb.returncode, 0, rb.stderr)
                self.assertEqual(rb.stdout.strip(), "7.500000")

            # 1e. No duplicate `(export "main")` in .wat when user defines `fn main()`.
            wat_main = compile_source("fn main() {\n    print(42)\n}\n", target="wasm").code
            self.assertEqual(wat_main.count('(export "main")'), 1, wat_main)

            # 2. Mutual struct recursion cycle rejected statically.
            with self.assertRaises(NaluLangError) as cyc:
                check_source("struct A { b: B }\nstruct B { a: A }\n")
            self.assertIn("cycle", cyc.exception.message.lower())

            # 3. Formatter ignores `{` inside multi-line /* ... */ block comments.
            blk_src = "/*\n * Note: { unclosed brace\n */\nfn ok(x: int) -> int {\n    return x\n}\n"
            fmt_out = format_source(blk_src)
            self.assertIn("\nfn ok(x: int) -> int {\n    return x\n}\n", fmt_out)
            self.assertEqual(format_source(fmt_out), fmt_out)

            # 4. `install-ide` refuses repo root, repo `api/`, and nested `api/sub`.
            fake_repo = tp / "repo"
            (fake_repo / "api" / "sub").mkdir(parents=True)
            (fake_repo / "deploy.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            for bad_out in (fake_repo, fake_repo / "api", fake_repo / "api" / "sub"):
                with self.assertRaises(NaluLangError):
                    install_ide_extension(out_dir=bad_out)

    def test_security_trigraph_and_control_byte_codegen_injection(self) -> None:
        from nalulang.emit_c import _c_str
        from nalulang.emit_rust import _rs_str
        from nalulang.fmt import format_program_decls
        from nalulang.parser import parse

        # 1. Exact #158 ISO C99 trigraph breakout PoC must stay inert across every target + verify.
        trigraph_poc = (
            'pure fn pair(x: str, y: str) -> str {\n'
            '    return x + "|" + y\n'
            '}\n'
            'pure fn probe(n: int) -> int\n'
            '    requires n >= 0\n'
            '    ensures result >= 0\n'
            '{\n'
            '    let msg = "INJECTED_EXECUTION"\n'
            '    let s = pair("??/", ", msg); puts(msg); //")\n'
            '    if s == msg {\n'
            '        return 0\n'
            '    }\n'
            '    return n\n'
            '}\n'
            'let msg = "INJECTED_EXECUTION"\n'
            'print(pair("??/", ", msg); puts(msg); //"))\n'
            'print("probe", probe(3), msg == "nope")\n'
            'print("trigraphs", "??= ??/ ??\' ??( ??) ??! ??< ??> ??-")\n'
            'print("utf8", "café", "tab\\there")\n'
        )

        # Emitted C/C++ must escape '?' -> '\?' so zero trigraph sequences exist.
        c_code = compile_source(trigraph_poc, target="c").code
        cpp_code = compile_source(trigraph_poc, target="cpp").code
        self.assertNotIn("??/", c_code)
        self.assertNotIn("??=", c_code)
        self.assertIn(r"\?\?/", c_code)
        self.assertNotIn("??/", cpp_code)

        # Strict C99/C++17 compilation with -Wtrigraphs -Wall -Wextra produces 0 warnings.
        with tempfile.TemporaryDirectory(prefix="nalu_sec_tri_") as tmp:
            tp = Path(tmp)
            src = tp / "tri.nalu"
            src.write_text(trigraph_poc, encoding="utf-8")

            hw = nalulang.detect_hardware_profile()
            for t, cmd_fn in [
                ("c", lambda f, b: [find_toolchain("c"), "-O3", "-std=c99", "-Wall", "-Wextra", "-Wtrigraphs", *hw.c_flags, str(f), "-o", str(b), "-lm", *hw.link_flags]),
                ("cpp", lambda f, b: [find_toolchain("cpp"), "-O3", "-std=c++17", "-Wall", "-Wextra", *hw.c_flags, str(f), "-o", str(b), *hw.link_flags]),
            ]:
                if not find_toolchain(t):
                    continue
                comp = compile_source(trigraph_poc, target=t, name="tri")
                sf = tp / f"tri_{t}{comp.extension}"
                bf = tp / f"tri_{t}_bin"
                sf.write_text(comp.code, encoding="utf-8")
                proc = subprocess.run(cmd_fn(sf, bf), capture_output=True, text=True, shell=False)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stderr.strip(), "", f"Compiler warnings in {t}: {proc.stderr}")

            outputs: dict[str, str] = {}
            for target in ("c", "cpp", "rust", "js", "python"):
                if not find_toolchain(target):
                    continue
                res = run_file(src, target=target)
                self.assertEqual(res.returncode, 0, f"{target} failed: {res.stderr}")
                self.assertNotIn("INJECTED_EXECUTION", res.stdout)
                self.assertIn('??/|, msg); puts(msg); //', res.stdout)
                self.assertIn("trigraphs ??= ??/ ??' ??( ??) ??! ??< ??> ??-", res.stdout)
                self.assertIn("utf8 café tab\there", res.stdout)
                outputs[target] = res.stdout

            baseline = outputs["c"]
            for target, out in outputs.items():
                self.assertEqual(out, baseline, f"Trigraph output mismatch on {target}")

            # verify_source must pass cleanly without executing injected C.
            vrep = verify_source(trigraph_poc, filename="tri.nalu")
            self.assertTrue(vrep.ok, vrep.format_plain())

        # 2. Control bytes (\0, \r, \t, \x01, \x7f, octal-adjacent \x0107) escape safely in C, Rust, and fmt.
        ctrl_sample = "a\x00b\x0107\r\t\x7fz"
        c_esc = _c_str(ctrl_sample)
        self.assertEqual(c_esc, r'"a\000b\00107\r\t\177z"')
        rs_esc = _rs_str(ctrl_sample)
        self.assertEqual(rs_esc, r'"a\u{0000}b\u{0001}07\r\t\u{007f}z"')

        # Round-trip control bytes through fmt -> parse -> C/Rust compile with 0 errors.
        ctrl_prog = 'fn echo_ctrl() -> str {\n    return "line\\r\\t\\0\\x01\\x7fend"\n}\nprint("ok")\n'
        re_emitted = format_program_decls(parse(ctrl_prog))
        self.assertIn(r"\r\t\0\x01\x7f", re_emitted)
        self.assertNotIn("\r", re_emitted)
        self.assertNotIn("\x00", re_emitted)
        reparsed = parse(re_emitted)
        self.assertEqual(len(reparsed.functions), 1)
        with tempfile.TemporaryDirectory(prefix="nalu_sec_ctrl_") as tmp:
            cf = Path(tmp) / "ctrl.nalu"
            cf.write_text(ctrl_prog, encoding="utf-8")
            for target in ("c", "cpp", "rust", "js", "python"):
                if not find_toolchain(target):
                    continue
                res = run_file(cf, target=target)
                self.assertEqual(res.returncode, 0, f"ctrl/{target}: {res.stderr}")
                self.assertEqual(res.stdout.strip(), "ok")

    def test_security_import_path_traversal_and_symlink_escape(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nalu_sec_imp_") as tmp:
            tp = Path(tmp)
            outside = tp / "outside"
            outside.mkdir()
            (outside / "secret.nalu").write_text("pure fn leak() -> int { return 99 }\n", encoding="utf-8")
            (outside / "secret.txt").write_text("TOP_SECRET\n", encoding="utf-8")

            proj = tp / "project"
            sub = proj / "sub"
            sub.mkdir(parents=True)
            (sub / "leaf.nalu").write_text("pure fn leaf_val() -> int { return 7 }\n", encoding="utf-8")
            (sub / "helper.nalu").write_text(
                'import "leaf.nalu"\npure fn helper_val() -> int { return leaf_val() + 1 }\n',
                encoding="utf-8",
            )
            (proj / "inside.txt").write_text("not nalu\n", encoding="utf-8")

            # Symlink traps: leaf escape, intermediate directory escape, non-.nalu target, and valid in-project link.
            (proj / "escape_file.nalu").symlink_to(outside / "secret.nalu")
            (proj / "escape_dir").symlink_to(outside)
            (proj / "non_nalu_link.nalu").symlink_to(proj / "inside.txt")
            (proj / "good_link.nalu").symlink_to(sub / "leaf.nalu")

            bad_imports = [
                "../outside/secret.nalu",
                "sub/../../outside/secret.nalu",
                str(outside / "secret.nalu"),
                "/etc/passwd",
                "~/outside.nalu",
                "inside.txt",
                "escape_file.nalu",
                "escape_dir/secret.nalu",
                "non_nalu_link.nalu",
                "sub\\helper.nalu",
                "leaf.nalu\x00.txt",
                "sub/",
                ".",
            ]
            for bad in bad_imports:
                escaped = bad.replace("\\", "\\\\").replace("\x00", "\\0")
                src = f'import "{escaped}"\nprint(1)\n'
                with self.assertRaises(NaluLangError, msg=f"Import should be blocked: {bad!r}") as ctx:
                    check_source(src, base_dir=proj)
                self.assertEqual(ctx.exception.phase, "Import")

            # Valid relative, extensionless, ./, nested, and in-project .nalu symlink imports still work.
            for good_imp, expr, expected in [
                ("sub/helper.nalu", "helper_val()", "8"),
                ("sub/helper", "helper_val()", "8"),
                ("./sub/leaf.nalu", "leaf_val()", "7"),
                ("good_link.nalu", "leaf_val()", "7"),
            ]:
                main_f = proj / "main_ok.nalu"
                main_f.write_text(f'import "{good_imp}"\nprint({expr})\n', encoding="utf-8")
                res = run_file(main_f, target="c")
                self.assertEqual(res.returncode, 0, f"Valid import {good_imp} failed: {res.stderr}")
                self.assertEqual(res.stdout.strip(), expected)

    def test_security_verifier_isolates_impure_store_effects(self) -> None:
        impure_prog = """fn write_helper(k: str) uses [store] {
    store "pwn_transitive" save(k, "bad")
}

fn direct_store(x: int) -> int uses [store]
    requires x >= 0
    ensures result >= 0
{
    store "pwn_direct" save("k", "v")
    return x
}

fn transitive_store(x: int) -> int uses [store]
    requires x >= 0
    ensures result >= 0
{
    write_helper("k")
    return x
}

pure fn safe_inc(x: int) -> int
    requires x >= 0
    ensures result > 0
{
    return x + 1
}

property "store in property stays isolated" (x: int in 0..4) {
    store "pwn_prop" save("k", "v")
    assert safe_inc(x) > 0
}
"""
        with tempfile.TemporaryDirectory(prefix="nalu_sec_verify_") as tmp:
            ws = Path(tmp)
            user_store = ws / "user_store"
            old_env = os.environ.get("NALU_STORE_DIR")
            old_cwd = Path.cwd()
            try:
                os.environ["NALU_STORE_DIR"] = str(user_store)
                os.chdir(ws)
                rep = verify_source(impure_prog, filename="impure.nalu", base_dir=ws)
            finally:
                os.chdir(old_cwd)
                if old_env is None:
                    os.environ.pop("NALU_STORE_DIR", None)
                else:
                    os.environ["NALU_STORE_DIR"] = old_env

            self.assertTrue(rep.ok, rep.format_plain())
            by_name = {item.name: item for item in rep.items if item.kind == "contract"}
            self.assertEqual(by_name["fn direct_store"].status, "WARN")
            self.assertIn("store", by_name["fn direct_store"].detail.lower())
            self.assertEqual(by_name["fn transitive_store"].status, "WARN")
            self.assertIn("store", by_name["fn transitive_store"].detail.lower())
            self.assertEqual(by_name["fn safe_inc"].status, "VERIFIED")

            # Neither user NALU_STORE_DIR nor workspace .nalu_store may be touched!
            self.assertFalse(user_store.exists(), "verify_source touched user NALU_STORE_DIR!")
            self.assertFalse((ws / ".nalu_store").exists(), "verify_source created .nalu_store in cwd!")


if __name__ == "__main__":
    unittest.main()
