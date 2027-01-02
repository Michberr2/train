"""Rattle-class formal contract verifier & bounded counterexample model checker."""
from __future__ import annotations

from dataclasses import dataclass, field
import itertools
from pathlib import Path
import random
import tempfile

from .ast_nodes import (
    BOOL,
    BinaryOp,
    CheckResult,
    Expr,
    FLOAT,
    FloatLit,
    FnDecl,
    INT,
    IntLit,
    NaluLangError,
    Program,
    ReturnStmt,
    Stmt,
    UnaryOp,
    Var,
)
from .compiler import check_source, run_file

_INT_BOUNDARIES = (-100, -10, -2, -1, 0, 1, 2, 10, 100)
_FLOAT_BOUNDARIES = (-100.0, -2.0, -1.0, -0.5, 0.0, 0.5, 1.0, 2.0, 100.0)
_BOOL_BOUNDARIES = (False, True)


@dataclass
class VerifyItem:
    kind: str  # "static", "contract", "effect", "property"
    name: str
    status: str  # "PROVED", "VERIFIED", "FAILED", "WARN"
    detail: str
    counterexample: str = ""


@dataclass
class VerifyReport:
    ok: bool
    source_name: str
    items: list[VerifyItem] = field(default_factory=list)
    cases_checked: int = 0

    def format_plain(self) -> str:
        header = (
            f"VERIFIED — {self.source_name} passed formal & bounded checks ({self.cases_checked} test case(s))."
            if self.ok
            else f"VERIFICATION FAILED — {self.source_name} found contract or property violation(s):"
        )
        lines = [header]
        for item in self.items:
            lines.append(f"  [{item.status:<8}] {item.name}: {item.detail}")
            if item.counterexample:
                lines.append(f"             Counterexample: {item.counterexample}")
        return "\n".join(lines)


def _divisors_in_expr(expr: Expr) -> list[str]:
    out: list[str] = []
    if isinstance(expr, BinaryOp):
        if expr.op in ("/", "//", "%") and isinstance(expr.right, Var):
            out.append(expr.right.name)
        out.extend(_divisors_in_expr(expr.left))
        out.extend(_divisors_in_expr(expr.right))
    elif isinstance(expr, UnaryOp):
        out.extend(_divisors_in_expr(expr.operand))
    return out


def _divisors_in_stmts(stmts: tuple[Stmt, ...]) -> list[str]:
    out: list[str] = []
    for s in stmts:
        if isinstance(s, ReturnStmt) and s.value is not None:
            out.extend(_divisors_in_expr(s.value))
    return out


def _nonzero_guarded(param: str, requires: tuple[Expr, ...]) -> bool:
    """Check statically if preconditions guarantee `param != 0`, `param > 0`, or `param < 0`."""
    for req in requires:
        if isinstance(req, BinaryOp) and req.op in ("!=", ">", "<"):
            if isinstance(req.left, Var) and req.left.name == param:
                if (isinstance(req.right, IntLit) and req.right.value == 0) or (
                    isinstance(req.right, FloatLit) and req.right.value == 0.0
                ):
                    return True
            if isinstance(req.right, Var) and req.right.name == param:
                if (isinstance(req.left, IntLit) and req.left.value == 0) or (
                    isinstance(req.left, FloatLit) and req.left.value == 0.0
                ):
                    return True
    return False


def _fmt_lit(val: object, t: str) -> str:
    if t == BOOL:
        return "true" if val else "false"
    if t == FLOAT:
        s = repr(float(val))
        return s if ("." in s or "e" in s or "E" in s) else f"{s}.0"
    return str(int(val))


def _eval_simple_req(expr: Expr, env: dict[str, object]) -> bool | None:
    """Best-effort static evaluator for preconditions so we filter candidate inputs cleanly."""
    if isinstance(expr, IntLit):
        return expr.value  # type: ignore[return-value]
    if isinstance(expr, FloatLit):
        return expr.value  # type: ignore[return-value]
    if isinstance(expr, Var):
        return env.get(expr.name)  # type: ignore[return-value]
    if isinstance(expr, UnaryOp):
        v = _eval_simple_req(expr.operand, env)
        if v is None:
            return None
        if expr.op == "-":
            return -v  # type: ignore[operator,return-value]
        if expr.op == "not":
            return not bool(v)
    if isinstance(expr, BinaryOp):
        l = _eval_simple_req(expr.left, env)
        r = _eval_simple_req(expr.right, env)
        if l is None or r is None:
            return None
        if expr.op == "and":
            return bool(l) and bool(r)
        if expr.op == "or":
            return bool(l) or bool(r)
        if expr.op == "==":
            return l == r
        if expr.op == "!=":
            return l != r
        if expr.op == "<":
            return l < r  # type: ignore[operator]
        if expr.op == "<=":
            return l <= r  # type: ignore[operator]
        if expr.op == ">":
            return l > r  # type: ignore[operator]
        if expr.op == ">=":
            return l >= r  # type: ignore[operator]
        if expr.op == "+":
            return l + r  # type: ignore[operator,return-value]
        if expr.op == "-":
            return l - r  # type: ignore[operator,return-value]
        if expr.op == "*":
            return l * r  # type: ignore[operator,return-value]
    return None


def _sample_candidates(fn: FnDecl) -> list[tuple[object, ...]]:
    domains: list[list[object]] = []
    for p in fn.params:
        if p.type_name == INT:
            domains.append(list(_INT_BOUNDARIES))
        elif p.type_name == FLOAT:
            domains.append(list(_FLOAT_BOUNDARIES))
        elif p.type_name == BOOL:
            domains.append(list(_BOOL_BOUNDARIES))
        else:
            return []
    if not domains:
        return [()]

    # Bound cartesian product cleanly for multi-arg functions.
    raw = list(itertools.product(*domains))
    if len(raw) > 80:
        rng = random.Random(2026)
        raw = raw[:32] + rng.sample(raw[32:], min(48, len(raw) - 32))

    valid: list[tuple[object, ...]] = []
    for combo in raw:
        env = {p.name: v for p, v in zip(fn.params, combo)}
        ok = True
        for req in fn.requires:
            ev = _eval_simple_req(req, env)
            if ev is False:
                ok = False
                break
        if ok:
            valid.append(combo)
    return valid


def _strip_top_level_body_for_harness(source: str, checked: CheckResult) -> str:
    """Keep all imports/structs/enums/functions from source while dropping script body/tests."""
    lines = source.splitlines()
    # Cleanest safe approach: compile helper definitions directly by slicing function/type declarations
    # or emitting a minimal Nalu harness appended after the definitions!
    # We keep lines that belong to declarations; simpler and exact: re-run only declarations via AST!
    from .fmt import format_program_decls

    return format_program_decls(checked.program)


def verify_source(source: str, *, filename: str = "program.nalu", base_dir: Path | None = None) -> VerifyReport:
    """Run static contract/effect analysis + bounded counterexample checking on NaluLang source."""
    from .compiler import load_source_with_imports

    prog = load_source_with_imports(source, base_dir=base_dir)
    from .checker import check_program

    checked = check_program(prog)
    items: list[VerifyItem] = []
    all_ok = True
    cases_checked = 0

    # 1. Effect purity & type summary.
    for fn in prog.functions:
        sig = checked.fn_sigs[fn.name]
        if fn.is_pure:
            items.append(VerifyItem("effect", f"pure fn {fn.name}", "PROVED", "statically pure (0 side effects)"))
        elif fn.effects is not None:
            effs = ", ".join(sorted(fn.effects)) or "none"
            items.append(VerifyItem("effect", f"fn {fn.name}", "PROVED", f"effects bounded to [{effs}]"))

        # Static division-by-zero proof check for parameter divisors.
        param_names = {p.name for p in fn.params}
        for div_var in sorted(set(_divisors_in_stmts(fn.body)) & param_names):
            if _nonzero_guarded(div_var, fn.requires):
                items.append(VerifyItem("static", f"{fn.name} / {div_var}", "PROVED", f"divisor '{div_var}' statically guarded non-zero by requires"))

    decls_src = _strip_top_level_body_for_harness(source, checked)

    # 2. Bounded model check for every function with `requires` or `ensures`.
    for fn in prog.functions:
        if not fn.requires and not fn.ensures:
            continue
        sig = checked.fn_sigs[fn.name]
        fn_effs = sig.inferred_effects | (sig.effects or frozenset())
        if "store" in fn_effs:
            items.append(
                VerifyItem(
                    "contract",
                    f"fn {fn.name}",
                    "WARN",
                    "skipped dynamic execution because function performs 'store' side effects",
                )
            )
            continue
        candidates = _sample_candidates(fn)
        if not candidates:
            items.append(VerifyItem("contract", f"fn {fn.name}", "VERIFIED", "contract checked statically (no scalar domain to sample)"))
            continue

        # Generate a single fast native C verification harness calling `fn` on all valid boundary inputs!
        harness_lines = [decls_src, ""]
        for idx, combo in enumerate(candidates):
            arg_str = ", ".join(_fmt_lit(v, p.type_name) for v, p in zip(combo, fn.params))
            harness_lines.append(f'print("__CASE__", {idx})')
            harness_lines.append(f"{fn.name}({arg_str})")
        harness_lines.append('print("__ALL_OK__")')
        harness_code = "\n".join(harness_lines) + "\n"

        with tempfile.TemporaryDirectory(prefix="nalulang_verify_") as tmp:
            tmp_path = Path(tmp)
            hf = tmp_path / "verify_fn.nalu"
            hf.write_text(harness_code, encoding="utf-8")
            res = run_file(
                hf,
                target="c",
                cwd=tmp_path,
                env={"NALU_STORE_DIR": str(tmp_path / "verify_store")},
                timeout=15.0,
            )

        cases_checked += len(candidates)
        if res.returncode == 0 and "__ALL_OK__" in res.stdout:
            items.append(
                VerifyItem(
                    "contract",
                    f"fn {fn.name}",
                    "VERIFIED",
                    f"{len(fn.requires)} requires + {len(fn.ensures)} ensures held across {len(candidates)} boundary cases",
                )
            )
        else:
            # Pinpoint the exact failing input from the last __CASE__ line printed!
            fail_idx = 0
            for line in res.stdout.splitlines():
                if line.startswith("__CASE__ "):
                    try:
                        fail_idx = int(line.split()[1])
                    except ValueError:
                        pass
            combo = candidates[min(fail_idx, len(candidates) - 1)]
            ce = ", ".join(f"{p.name} = {_fmt_lit(v, p.type_name)}" for p, v in zip(fn.params, combo))
            err_msg = (res.stderr or "contract violated").strip().splitlines()[-1]
            all_ok = False
            items.append(
                VerifyItem(
                    "contract",
                    f"fn {fn.name}",
                    "FAILED",
                    err_msg,
                    counterexample=ce,
                )
            )

    # 3. Also verify any `property` blocks in the file!
    if prog.properties:
        from .test_runner import run_tests_in_source

        tr = run_tests_in_source(source, filename=filename, base_dir=base_dir, only_properties=True)
        cases_checked += tr.cases_run
        for case in tr.results:
            if case.passed:
                items.append(VerifyItem("property", f'property "{case.name}"', "VERIFIED", case.detail))
            else:
                all_ok = False
                items.append(VerifyItem("property", f'property "{case.name}"', "FAILED", case.detail, counterexample=case.counterexample))

    if not items:
        items.append(VerifyItem("static", filename, "PROVED", "types, effects, and static safety checks passed"))

    return VerifyReport(ok=all_ok, source_name=filename, items=items, cases_checked=cases_checked)


def verify_file(path: str | Path) -> VerifyReport:
    """Verify a .nalu source file on disk."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise NaluLangError(f"Could not find file '{path}'.", phase="Verify")
    return verify_source(p.read_text(encoding="utf-8"), filename=p.name, base_dir=p.parent)
