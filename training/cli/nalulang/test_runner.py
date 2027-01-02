"""Built-in native test & property-test runner for NaluLang (`nalu lang test`)."""
from __future__ import annotations

from dataclasses import dataclass, field
import itertools
from pathlib import Path
import random
import tempfile

from .ast_nodes import FLOAT, FloatLit, INT, IntLit, NaluLangError, PropertyDecl, UnaryOp
from .checker import check_program
from .compiler import load_source_with_imports, run_file
from .fmt import _fmt_stmts, format_program_decls


@dataclass
class TestCaseResult:
    name: str
    kind: str  # "test" or "property"
    passed: bool
    detail: str
    counterexample: str = ""


@dataclass
class TestSuiteReport:
    ok: bool
    target: str
    results: list[TestCaseResult] = field(default_factory=list)
    cases_run: int = 0

    def format_plain(self) -> str:
        passed = sum(1 for r in self.results if r.passed)
        total = len(self.results)
        lines = [f"NaluLang Tests ({self.target}): {passed}/{total} passed ({self.cases_run} check(s))"]
        for r in self.results:
            tag = "PASS" if r.passed else "FAIL"
            lines.append(f"  [{tag}] {r.kind} \"{r.name}\" — {r.detail}")
            if r.counterexample:
                lines.append(f"         Failing input: {r.counterexample}")
        return "\n".join(lines)


def _const_num(expr) -> float | None:
    if isinstance(expr, IntLit):
        return float(expr.value)
    if isinstance(expr, FloatLit):
        return float(expr.value)
    if isinstance(expr, UnaryOp) and expr.op == "-":
        inner = _const_num(expr.operand)
        return -inner if inner is not None else None
    return None


def _sample_property(prop: PropertyDecl) -> list[tuple[object, ...]]:
    rng = random.Random(1337)
    domains: list[list[object]] = []
    for p in prop.params:
        lo = _const_num(p.start)
        hi = _const_num(p.end)
        if lo is None or hi is None or hi <= lo:
            raise NaluLangError(
                f"Property '{prop.name}' range for '{p.name}' must be constant numbers with start < end.",
                line=p.line,
                col=p.col,
                phase="Test",
            )
        if p.type_name == INT:
            ilo, ihi = int(lo), int(hi)
            pts: list[int] = [ilo, ihi - 1]
            if ilo < 0 < ihi:
                pts.append(0)
            if ilo + 1 < ihi:
                pts.append(ilo + 1)
            span = ihi - ilo
            if span <= 24:
                pts = list(range(ilo, ihi))
            else:
                pts.extend(rng.randint(ilo, ihi - 1) for _ in range(16))
            domains.append(list(dict.fromkeys(pts)))
        else:
            pts_f: list[float] = [lo, hi, (lo + hi) * 0.5]
            if lo < 0.0 < hi:
                pts_f.append(0.0)
            pts_f.extend(round(lo + (hi - lo) * rng.random(), 4) for _ in range(16))
            domains.append(list(dict.fromkeys(pts_f)))
    combos = list(itertools.product(*domains))
    if len(combos) > 64:
        combos = combos[:24] + rng.sample(combos[24:], 40)
    return combos


def run_tests_in_source(
    source: str,
    *,
    filename: str = "test.nalu",
    base_dir: Path | None = None,
    target: str = "c",
    only_properties: bool = False,
) -> TestSuiteReport:
    """Execute all `test` and `property` blocks in a NaluLang source string."""
    prog = load_source_with_imports(source, base_dir=base_dir)
    check_program(prog)
    decls = format_program_decls(prog)
    results: list[TestCaseResult] = []
    cases_run = 0

    with tempfile.TemporaryDirectory(prefix="nalulang_test_") as tmp:
        tmp_path = Path(tmp)
        isolated_env = {"NALU_STORE_DIR": str(tmp_path / "test_store")}

        if not only_properties:
            for idx, td in enumerate(prog.tests):
                body = "\n".join(_fmt_stmts(td.body, 0))
                code = f"{decls}\n{body}\n"
                tf = tmp_path / f"test_{idx}.nalu"
                tf.write_text(code, encoding="utf-8")
                res = run_file(tf, target=target, cwd=tmp_path, env=isolated_env, timeout=15.0)
                cases_run += 1
                if res.returncode == 0:
                    results.append(TestCaseResult(td.name, "test", True, f"ok ({res.run_ms:.1f} ms)"))
                else:
                    msg = (res.stderr or res.stdout or f"exit {res.returncode}").strip().splitlines()[-1]
                    results.append(TestCaseResult(td.name, "test", False, msg))

        for idx, pd in enumerate(prog.properties):
            combos = _sample_property(pd)
            lines = [decls, ""]
            body_lines = _fmt_stmts(pd.body, 1)
            for c_idx, combo in enumerate(combos):
                lines.append(f'print("__PCASE__", {c_idx})')
                lines.append("if true {")
                for p, val in zip(pd.params, combo):
                    vstr = repr(float(val)) if p.type_name == FLOAT else str(int(val))
                    lines.append(f"    let {p.name}: {p.type_name} = {vstr}")
                lines.extend(body_lines)
                lines.append("}")
            lines.append('print("__PROP_OK__")')
            pf = tmp_path / f"prop_{idx}.nalu"
            pf.write_text("\n".join(lines) + "\n", encoding="utf-8")
            res = run_file(pf, target=target, cwd=tmp_path, env=isolated_env, timeout=15.0)
            cases_run += len(combos)
            if res.returncode == 0 and "__PROP_OK__" in res.stdout:
                results.append(TestCaseResult(pd.name, "property", True, f"held for {len(combos)} sample(s)"))
            else:
                fail_idx = 0
                for line in res.stdout.splitlines():
                    if line.startswith("__PCASE__ "):
                        try:
                            fail_idx = int(line.split()[1])
                        except ValueError:
                            pass
                combo = combos[min(fail_idx, len(combos) - 1)]
                ce = ", ".join(f"{p.name} = {val}" for p, val in zip(pd.params, combo))
                msg = (res.stderr or "property failed").strip().splitlines()[-1]
                results.append(TestCaseResult(pd.name, "property", False, msg, counterexample=ce))

    ok = all(r.passed for r in results)
    return TestSuiteReport(ok=ok, target=target, results=results, cases_run=cases_run)


def run_tests(path: str | Path, *, target: str = "c") -> TestSuiteReport:
    """Run all `test` and `property` blocks in a .nalu file or directory."""
    root = Path(path).expanduser().resolve()
    if not root.exists():
        raise NaluLangError(f"Could not find test path '{path}'.", phase="Test")
    files = [root] if root.is_file() else sorted(
        p for p in root.rglob("*.nalu")
        if not any(part in (".git", "build", "dist", "__pycache__") for part in p.parts)
    )
    all_results: list[TestCaseResult] = []
    total_cases = 0
    for f in files:
        rep = run_tests_in_source(f.read_text(encoding="utf-8"), filename=f.name, base_dir=f.parent, target=target)
        all_results.extend(rep.results)
        total_cases += rep.cases_run
    return TestSuiteReport(ok=all(r.passed for r in all_results), target=target, results=all_results, cases_run=total_cases)
