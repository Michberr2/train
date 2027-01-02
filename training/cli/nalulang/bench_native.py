"""Honest side-by-side AI benchmark: NaluLang Native AI Engine vs standard C, C++, Rust, JS, Python."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

from .ast_nodes import NaluLangError
from .compiler import build_file, find_toolchain
from .opt_pass import detect_hardware_profile


def _nalu_mlp_program(size: int, iters: int) -> str:
    """2-layer MLP forward workload in clean NaluLang (fused relu(matmul) + hardware AMX/SIMD)."""
    return f"""# 2-layer AI MLP forward benchmark ({size}x{size}, {iters} pass(es))
tensor a = zeros({size}, {size})
tensor b = zeros({size}, {size})
tensor c = zeros({size}, {size})

for i in 0..{size} {{
    for j in 0..{size} {{
        let v1 = (((i * 17 + j * 31) % 97) - 48) * 0.01
        let v2 = (((i * 23 + j * 13) % 89) - 44) * 0.01
        let v3 = (((i * 11 + j * 29) % 83) - 41) * 0.01
        a[i, j] = v1
        b[i, j] = v2
        c[i, j] = v3
    }}
}}

let checksum: float = 0.0
for step in 0..{iters} {{
    let h = relu(matmul(a, b))
    let y = matmul(h, c)
    checksum = sum(y)
}}
print(checksum)
"""


def _std_c_mlp_program(size: int, iters: int) -> str:
    """Clean, idiomatic standard C99 i-k-j matrix multiply + ReLU (no BLAS/AMX)."""
    return f"""#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void matmul_std(const double *a, const double *b, double *c, int n) {{
    memset(c, 0, (size_t)n * (size_t)n * sizeof(double));
    for (int i = 0; i < n; i++) {{
        double *ci = c + (size_t)i * n;
        for (int k = 0; k < n; k++) {{
            double aik = a[(size_t)i * n + k];
            const double *bk = b + (size_t)k * n;
            for (int j = 0; j < n; j++) ci[j] += aik * bk[j];
        }}
    }}
}}

int main(void) {{
    const int n = {size};
    size_t nn = (size_t)n * (size_t)n;
    double *a = (double *)malloc(nn * sizeof(double));
    double *b = (double *)malloc(nn * sizeof(double));
    double *c = (double *)malloc(nn * sizeof(double));
    double *h = (double *)malloc(nn * sizeof(double));
    double *y = (double *)malloc(nn * sizeof(double));
    for (int i = 0; i < n; i++) {{
        for (int j = 0; j < n; j++) {{
            a[(size_t)i * n + j] = (double)(((i * 17 + j * 31) % 97) - 48) * 0.01;
            b[(size_t)i * n + j] = (double)(((i * 23 + j * 13) % 89) - 44) * 0.01;
            c[(size_t)i * n + j] = (double)(((i * 11 + j * 29) % 83) - 41) * 0.01;
        }}
    }}
    double checksum = 0.0;
    for (int step = 0; step < {iters}; step++) {{
        matmul_std(a, b, h, n);
        for (size_t i = 0; i < nn; i++) if (h[i] < 0.0) h[i] = 0.0;
        matmul_std(h, c, y, n);
        double s = 0.0;
        for (size_t i = 0; i < nn; i++) s += y[i];
        checksum = s;
    }}
    printf("%.6f\\n", checksum);
    free(a); free(b); free(c); free(h); free(y);
    return 0;
}}
"""


def _std_cpp_mlp_program(size: int, iters: int) -> str:
    """Clean, idiomatic standard C++17 std::vector matrix multiply + ReLU."""
    return f"""#include <algorithm>
#include <cstdio>
#include <vector>

static void matmul_std(const std::vector<double> &a, const std::vector<double> &b, std::vector<double> &c, int n) {{
    std::fill(c.begin(), c.end(), 0.0);
    for (int i = 0; i < n; i++) {{
        double *ci = &c[static_cast<size_t>(i) * n];
        for (int k = 0; k < n; k++) {{
            double aik = a[static_cast<size_t>(i) * n + k];
            const double *bk = &b[static_cast<size_t>(k) * n];
            for (int j = 0; j < n; j++) ci[j] += aik * bk[j];
        }}
    }}
}}

int main() {{
    const int n = {size};
    size_t nn = static_cast<size_t>(n) * n;
    std::vector<double> a(nn), b(nn), c(nn), h(nn), y(nn);
    for (int i = 0; i < n; i++) {{
        for (int j = 0; j < n; j++) {{
            a[static_cast<size_t>(i) * n + j] = static_cast<double>(((i * 17 + j * 31) % 97) - 48) * 0.01;
            b[static_cast<size_t>(i) * n + j] = static_cast<double>(((i * 23 + j * 13) % 89) - 44) * 0.01;
            c[static_cast<size_t>(i) * n + j] = static_cast<double>(((i * 11 + j * 29) % 83) - 41) * 0.01;
        }}
    }}
    double checksum = 0.0;
    for (int step = 0; step < {iters}; step++) {{
        matmul_std(a, b, h, n);
        for (double &v : h) if (v < 0.0) v = 0.0;
        matmul_std(h, c, y, n);
        double s = 0.0;
        for (double v : y) s += v;
        checksum = s;
    }}
    std::printf("%.6f\\n", checksum);
    return 0;
}}
"""


def _std_rust_mlp_program(size: int, iters: int) -> str:
    """Clean, idiomatic standard Rust Vec<f64> matrix multiply + ReLU."""
    return f"""fn matmul_std(a: &[f64], b: &[f64], c: &mut [f64], n: usize) {{
    c.fill(0.0);
    for i in 0..n {{
        let ci = &mut c[i * n..(i + 1) * n];
        for k in 0..n {{
            let aik = a[i * n + k];
            let bk = &b[k * n..(k + 1) * n];
            for j in 0..n {{
                ci[j] += aik * bk[j];
            }}
        }}
    }}
}}

fn main() {{
    let n: usize = {size};
    let nn = n * n;
    let mut a = vec![0.0_f64; nn];
    let mut b = vec![0.0_f64; nn];
    let mut c = vec![0.0_f64; nn];
    let mut h = vec![0.0_f64; nn];
    let mut y = vec![0.0_f64; nn];
    for i in 0..n {{
        for j in 0..n {{
            a[i * n + j] = ((((i * 17 + j * 31) % 97) as i64 - 48) as f64) * 0.01;
            b[i * n + j] = ((((i * 23 + j * 13) % 89) as i64 - 44) as f64) * 0.01;
            c[i * n + j] = ((((i * 11 + j * 29) % 83) as i64 - 41) as f64) * 0.01;
        }}
    }}
    let mut checksum = 0.0_f64;
    for _ in 0..{iters} {{
        matmul_std(&a, &b, &mut h, n);
        for v in &mut h {{ if *v < 0.0 {{ *v = 0.0; }} }}
        matmul_std(&h, &c, &mut y, n);
        checksum = y.iter().sum();
    }}
    println!("{{:.6}}", checksum);
}}
"""


def _std_js_mlp_program(size: int, iters: int) -> str:
    """Clean standard JavaScript Float64Array matrix multiply + ReLU."""
    return f"""const n = {size};
const nn = n * n;
const a = new Float64Array(nn);
const b = new Float64Array(nn);
const c = new Float64Array(nn);
const h = new Float64Array(nn);
const y = new Float64Array(nn);

for (let i = 0; i < n; i++) {{
  for (let j = 0; j < n; j++) {{
    a[i * n + j] = (((i * 17 + j * 31) % 97) - 48) * 0.01;
    b[i * n + j] = (((i * 23 + j * 13) % 89) - 44) * 0.01;
    c[i * n + j] = (((i * 11 + j * 29) % 83) - 41) * 0.01;
  }}
}}

function matmul(x, w, out) {{
  out.fill(0.0);
  for (let i = 0; i < n; i++) {{
    const iOff = i * n;
    for (let k = 0; k < n; k++) {{
      const aik = x[iOff + k];
      const kOff = k * n;
      for (let j = 0; j < n; j++) out[iOff + j] += aik * w[kOff + j];
    }}
  }}
}}

let checksum = 0.0;
for (let step = 0; step < {iters}; step++) {{
  matmul(a, b, h);
  for (let i = 0; i < nn; i++) if (h[i] < 0.0) h[i] = 0.0;
  matmul(h, c, y);
  let s = 0.0;
  for (let i = 0; i < nn; i++) s += y[i];
  checksum = s;
}}
console.log(checksum.toFixed(6));
"""


def _std_py_mlp_program(size: int, iters: int) -> str:
    """Clean standard Python matrix multiply + ReLU."""
    return f"""n = {size}
a = [[(((i * 17 + j * 31) % 97) - 48) * 0.01 for j in range(n)] for i in range(n)]
b = [[(((i * 23 + j * 13) % 89) - 44) * 0.01 for j in range(n)] for i in range(n)]
c = [[(((i * 11 + j * 29) % 83) - 41) * 0.01 for j in range(n)] for i in range(n)]

def matmul(x, w):
    out = [[0.0] * n for _ in range(n)]
    for i in range(n):
        xi = x[i]
        oi = out[i]
        for k in range(n):
            aik = xi[k]
            wk = w[k]
            for j in range(n):
                oi[j] += aik * wk[j]
    return out

checksum = 0.0
for _ in range({iters}):
    h = matmul(a, b)
    for row in h:
        for j in range(n):
            if row[j] < 0.0:
                row[j] = 0.0
    y = matmul(h, c)
    checksum = sum(sum(row) for row in y)
print(f"{{checksum:.6f}}")
"""


@dataclass
class NativeBenchRow:
    key: str
    label: str
    available: bool
    ms_per_pass: float = 0.0
    total_ms: float = 0.0
    iters: int = 1
    gflops: float = 0.0
    checksum: float = 0.0
    error: str = ""


@dataclass
class NativeBenchReport:
    size: int
    iters: int
    hardware_label: str
    fusions: list[str]
    rows: list[NativeBenchRow]
    checksums_match: bool

    def format_plain(self) -> str:
        ok = [r for r in self.rows if r.available and not r.error]
        ok.sort(key=lambda r: r.ms_per_pass)
        nalu = next((r for r in ok if r.key == "nalulang"), None)
        by_key = {r.key: r for r in ok}

        lines = [
            f"Honest AI Workload Benchmark: {self.size}x{self.size} 2-layer MLP (H = relu(A @ B), Y = H @ C)",
            f"  Hardware backend: {self.hardware_label}",
        ]
        if self.fusions:
            lines.append(f"  AST optimizations: {', '.join(self.fusions)}")
        lines.append("")

        for row in ok:
            note = ""
            if nalu and row.key == "nalulang":
                parts: list[str] = []
                for k, lbl in (("std_c", "std C"), ("std_cpp", "std C++"), ("std_rust", "std Rust"), ("js", "JS"), ("python", "Python")):
                    other = by_key.get(k)
                    if other and row.ms_per_pass > 0:
                        ratio = other.ms_per_pass / row.ms_per_pass
                        parts.append(f"{ratio:.1f}x vs {lbl}")
                if parts:
                    note = f"  ({', '.join(parts)})"
            lines.append(
                f"  {row.label:<26} {row.ms_per_pass:7.2f} ms/pass  | {row.gflops:6.2f} GFLOP/s  | sum={row.checksum:.4f}{note}"
            )

        for row in self.rows:
            if not row.available or row.error:
                lines.append(f"  {row.label:<26} skipped ({row.error or 'toolchain not installed'})")

        verdict = (
            "Yes — every runtime matched the exact same mathematical checksum."
            if self.checksums_match
            else "Warning — checksum mismatch detected!"
        )
        lines.append(f"Checksum check: {verdict}")
        return "\n".join(lines)


def _measure_cmd(cmd: list[str], *, runs: int, warmup: int = 1, timeout: float = 45.0) -> tuple[float, float]:
    last_out = ""
    try:
        for _ in range(warmup):
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, shell=False)
            if p.returncode != 0:
                raise NaluLangError((p.stderr or p.stdout or f"exit {p.returncode}").strip(), phase="Benchmark")
            last_out = p.stdout.strip()
        times: list[float] = []
        for _ in range(max(1, runs)):
            t0 = time.perf_counter()
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, shell=False)
            dt = (time.perf_counter() - t0) * 1000.0
            if p.returncode != 0:
                raise NaluLangError((p.stderr or p.stdout or f"exit {p.returncode}").strip(), phase="Benchmark")
            times.append(dt)
            last_out = p.stdout.strip()
    except subprocess.TimeoutExpired:
        raise NaluLangError("Benchmark run timed out before finishing.", phase="Benchmark")
    return statistics.median(times), float(last_out.splitlines()[-1])


def bench_vs_native(
    *,
    size: int = 256,
    iters: int = 16,
    runs: int = 3,
    include_python: bool = True,
) -> NativeBenchReport:
    """Run an honest side-by-side AI benchmark of NaluLang Native vs standard C, C++, Rust, JS, Python."""
    if int(size) <= 0:
        raise NaluLangError(f"Matrix size must be greater than zero (got {size}).", hint="Example: nalu lang bench --vs-native 256", phase="Benchmark")
    if int(iters) <= 0:
        raise NaluLangError(f"Iteration count (--iters) must be greater than zero (got {iters}).", phase="Benchmark")
    if int(runs) <= 0:
        raise NaluLangError(f"Run count (--runs) must be greater than zero (got {runs}).", phase="Benchmark")
    size = max(32, min(1024, int(size)))
    iters = min(64, int(iters))
    runs = min(10, int(runs))
    hw = detect_hardware_profile()
    # Two N x N matrix multiplies per pass = 4 * N^3 FLOPs.
    flops_per_pass = 4.0 * float(size ** 3)
    exe = ".exe" if os.name == "nt" else ""
    rows: list[NativeBenchRow] = []
    fusions: list[str] = []

    with tempfile.TemporaryDirectory(prefix="nalulang_vs_native_") as tmp:
        tmp_path = Path(tmp)

        # 1. NaluLang Native AI Engine (.nalu -> AST fusion + Accelerate/SIMD).
        cc = find_toolchain("c")
        if cc:
            nalu_src_path = tmp_path / "mlp.nalu"
            nalu_code = _nalu_mlp_program(size, iters)
            nalu_src_path.write_text(nalu_code, encoding="utf-8")
            from .compiler import check_source
            from .opt_pass import optimize_checked
            opt_chk = optimize_checked(check_source(nalu_code))
            fusions = list(dict.fromkeys(opt_chk.opt_fused))
            built = build_file(nalu_src_path, target="c", out=tmp_path / "nalu_ai", optimize=True, compile_native=True)
            total_ms, chk = _measure_cmd([str(built.binary_path)], runs=runs)
            ms_pass = total_ms / iters
            rows.append(
                NativeBenchRow(
                    key="nalulang",
                    label="NaluLang Native AI",
                    available=True,
                    ms_per_pass=ms_pass,
                    total_ms=total_ms,
                    iters=iters,
                    gflops=(flops_per_pass / (ms_pass * 1e6)) if ms_pass > 0 else 0.0,
                    checksum=chk,
                )
            )
        else:
            rows.append(NativeBenchRow(key="nalulang", label="NaluLang Native AI", available=False))

        # 2. Standard hand-written C99 (`cc -O3`, plain i-k-j loop).
        if cc:
            c_file = tmp_path / "std_mlp.c"
            c_bin = tmp_path / f"std_mlp_c{exe}"
            c_file.write_text(_std_c_mlp_program(size, iters), encoding="utf-8")
            cmd = [cc, "-O3", "-std=c99", str(c_file), "-o", str(c_bin)]
            if os.name != "nt":
                cmd.append("-lm")
            try:
                subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60, shell=False)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                raise NaluLangError(f"Failed to compile Standard C benchmark: {exc}", phase="Benchmark")
            total_ms, chk = _measure_cmd([str(c_bin)], runs=runs)
            ms_pass = total_ms / iters
            rows.append(
                NativeBenchRow(
                    key="std_c",
                    label="Standard C (cc -O3)",
                    available=True,
                    ms_per_pass=ms_pass,
                    total_ms=total_ms,
                    iters=iters,
                    gflops=(flops_per_pass / (ms_pass * 1e6)) if ms_pass > 0 else 0.0,
                    checksum=chk,
                )
            )
        else:
            rows.append(NativeBenchRow(key="std_c", label="Standard C (cc -O3)", available=False))

        # 3. Standard hand-written C++17 (`c++ -O3`).
        cxx = find_toolchain("cpp")
        if cxx:
            cpp_file = tmp_path / "std_mlp.cpp"
            cpp_bin = tmp_path / f"std_mlp_cpp{exe}"
            cpp_file.write_text(_std_cpp_mlp_program(size, iters), encoding="utf-8")
            try:
                subprocess.run([cxx, "-O3", "-std=c++17", str(cpp_file), "-o", str(cpp_bin)], check=True, capture_output=True, text=True, timeout=60, shell=False)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                raise NaluLangError(f"Failed to compile Standard C++ benchmark: {exc}", phase="Benchmark")
            total_ms, chk = _measure_cmd([str(cpp_bin)], runs=runs)
            ms_pass = total_ms / iters
            rows.append(
                NativeBenchRow(
                    key="std_cpp",
                    label="Standard C++ (c++ -O3)",
                    available=True,
                    ms_per_pass=ms_pass,
                    total_ms=total_ms,
                    iters=iters,
                    gflops=(flops_per_pass / (ms_pass * 1e6)) if ms_pass > 0 else 0.0,
                    checksum=chk,
                )
            )
        else:
            rows.append(NativeBenchRow(key="std_cpp", label="Standard C++ (c++ -O3)", available=False))

        # 4. Standard hand-written Rust (`rustc -C opt-level=3`).
        rustc = find_toolchain("rust")
        if rustc:
            rs_file = tmp_path / "std_mlp.rs"
            rs_bin = tmp_path / f"std_mlp_rs{exe}"
            rs_file.write_text(_std_rust_mlp_program(size, iters), encoding="utf-8")
            try:
                subprocess.run([rustc, "--edition", "2021", "-C", "opt-level=3", str(rs_file), "-o", str(rs_bin)], check=True, capture_output=True, text=True, timeout=60, shell=False)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                raise NaluLangError(f"Failed to compile Standard Rust benchmark: {exc}", phase="Benchmark")
            total_ms, chk = _measure_cmd([str(rs_bin)], runs=runs)
            ms_pass = total_ms / iters
            rows.append(
                NativeBenchRow(
                    key="std_rust",
                    label="Standard Rust (-O3)",
                    available=True,
                    ms_per_pass=ms_pass,
                    total_ms=total_ms,
                    iters=iters,
                    gflops=(flops_per_pass / (ms_pass * 1e6)) if ms_pass > 0 else 0.0,
                    checksum=chk,
                )
            )
        else:
            rows.append(NativeBenchRow(key="std_rust", label="Standard Rust (-O3)", available=False))

        # 5. Standard JavaScript (Node.js).
        node = find_toolchain("js")
        if node:
            js_iters = iters if size <= 256 else max(1, iters // 2)
            js_file = tmp_path / "std_mlp.mjs"
            js_file.write_text(_std_js_mlp_program(size, js_iters), encoding="utf-8")
            total_ms, chk = _measure_cmd([node, str(js_file)], runs=max(1, min(runs, 2)))
            ms_pass = total_ms / js_iters
            rows.append(
                NativeBenchRow(
                    key="js",
                    label="JavaScript (Node)",
                    available=True,
                    ms_per_pass=ms_pass,
                    total_ms=total_ms,
                    iters=js_iters,
                    gflops=(flops_per_pass / (ms_pass * 1e6)) if ms_pass > 0 else 0.0,
                    checksum=chk,
                )
            )
        else:
            rows.append(NativeBenchRow(key="js", label="JavaScript (Node)", available=False))

        # 6. Standard Python (1 pass when N > 128 to keep interactive latency low, still exact same N x N math).
        if include_python:
            py_iters = iters if size <= 96 else 1
            py_file = tmp_path / "std_mlp.py"
            py_file.write_text(_std_py_mlp_program(size, py_iters), encoding="utf-8")
            total_ms, chk = _measure_cmd([sys.executable, str(py_file)], runs=1, warmup=0, timeout=60.0)
            ms_pass = total_ms / py_iters
            rows.append(
                NativeBenchRow(
                    key="python",
                    label="Python (stdlib)",
                    available=True,
                    ms_per_pass=ms_pass,
                    total_ms=total_ms,
                    iters=py_iters,
                    gflops=(flops_per_pass / (ms_pass * 1e6)) if ms_pass > 0 else 0.0,
                    checksum=chk,
                )
            )

    ok_chks = [r.checksum for r in rows if r.available and not r.error]
    checksums_match = True
    if len(ok_chks) > 1:
        ref = ok_chks[0]
        tol = max(1e-3, abs(ref) * 1e-6)
        checksums_match = all(abs(c - ref) <= tol for c in ok_chks[1:])

    return NativeBenchReport(
        size=size,
        iters=iters,
        hardware_label=hw.label,
        fusions=fusions,
        rows=rows,
        checksums_match=checksums_match,
    )
