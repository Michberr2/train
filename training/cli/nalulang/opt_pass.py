"""AI-aware AST optimization pass and hardware acceleration detection."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import platform
import sys

from .ast_nodes import (
    AssertStmt,
    AssignStmt,
    BinaryOp,
    Call,
    CheckResult,
    Expr,
    ExprStmt,
    FieldAssignStmt,
    FieldExpr,
    FloatLit,
    FnDecl,
    ForStmt,
    IfStmt,
    IndexAssignStmt,
    IndexExpr,
    IntLit,
    LetStmt,
    ListLit,
    MatchArm,
    MatchExpr,
    MatchStmt,
    PrintStmt,
    Program,
    ReturnStmt,
    Stmt,
    StoreFindExpr,
    StoreSaveStmt,
    StructLit,
    TENSOR,
    TrainStmt,
    UnaryOp,
    WhileStmt,
)
from .checker import check_program


@dataclass
class HardwareProfile:
    backend: str  # "apple-accelerate", "avx2-fma", "arm-neon", "portable-tiled"
    label: str
    c_flags: tuple[str, ...]
    link_flags: tuple[str, ...]


def detect_hardware_profile() -> HardwareProfile:
    """Detect the fastest native AI math backend available on this machine."""
    arch = platform.machine().lower()
    if sys.platform == "darwin" and Path("/System/Library/Frameworks/Accelerate.framework").exists():
        return HardwareProfile(
            backend="apple-accelerate",
            label="Apple Accelerate (AMX + vDSP SIMD)",
            c_flags=("-DNALU_USE_ACCELERATE", "-DACCELERATE_NEW_LAPACK"),
            link_flags=("-framework", "Accelerate"),
        )
    if arch in ("x86_64", "amd64"):
        return HardwareProfile(
            backend="avx2-fma",
            label="x86_64 AVX2/FMA cache-tiled kernel",
            c_flags=("-march=native",),
            link_flags=(),
        )
    if arch in ("arm64", "aarch64"):
        return HardwareProfile(
            backend="arm-neon",
            label="ARM64 NEON cache-tiled kernel",
            c_flags=(),
            link_flags=(),
        )
    return HardwareProfile(
        backend="portable-tiled",
        label="Portable cache-tiled native C kernel",
        c_flags=(),
        link_flags=(),
    )


@dataclass
class _OptState:
    folded: int = 0
    fused: list[str] = field(default_factory=list)


def _num_val(expr: Expr) -> tuple[bool, int | float]:
    if isinstance(expr, IntLit):
        return True, expr.value
    if isinstance(expr, FloatLit):
        return True, expr.value
    return False, 0


def _opt_expr(expr: Expr, state: _OptState, expr_types: dict[int, str]) -> Expr:
    if isinstance(expr, UnaryOp):
        inner = _opt_expr(expr.operand, state, expr_types)
        if expr.op == "-" and isinstance(inner, IntLit):
            state.folded += 1
            return IntLit(expr.line, expr.col, -inner.value)
        if expr.op == "-" and isinstance(inner, FloatLit):
            state.folded += 1
            return FloatLit(expr.line, expr.col, -inner.value)
        return UnaryOp(expr.line, expr.col, expr.op, inner)

    if isinstance(expr, BinaryOp):
        left = _opt_expr(expr.left, state, expr_types)
        right = _opt_expr(expr.right, state, expr_types)
        ok_l, vl = _num_val(left)
        ok_r, vr = _num_val(right)
        if ok_l and ok_r and expr.op in ("+", "-", "*", "/", "//"):
            if expr.op == "/" and vr != 0:
                state.folded += 1
                return FloatLit(expr.line, expr.col, float(vl) / float(vr))
            if expr.op == "//" and isinstance(vl, int) and isinstance(vr, int) and vr != 0:
                state.folded += 1
                return IntLit(expr.line, expr.col, int(vl / vr))
            if expr.op in ("+", "-", "*"):
                res = vl + vr if expr.op == "+" else (vl - vr if expr.op == "-" else vl * vr)
                state.folded += 1
                if isinstance(vl, int) and isinstance(vr, int):
                    return IntLit(expr.line, expr.col, int(res))
                return FloatLit(expr.line, expr.col, float(res))
        return BinaryOp(expr.line, expr.col, expr.op, left, right)

    if isinstance(expr, ListLit):
        return ListLit(expr.line, expr.col, tuple(_opt_expr(i, state, expr_types) for i in expr.items))

    if isinstance(expr, IndexExpr):
        return IndexExpr(
            expr.line,
            expr.col,
            _opt_expr(expr.target, state, expr_types),
            tuple(_opt_expr(i, state, expr_types) for i in expr.indices),
        )

    if isinstance(expr, StoreFindExpr):
        return StoreFindExpr(
            expr.line,
            expr.col,
            _opt_expr(expr.store_name, state, expr_types),
            _opt_expr(expr.query, state, expr_types),
        )

    if isinstance(expr, StructLit):
        return StructLit(expr.line, expr.col, expr.struct_name, tuple((k, _opt_expr(v, state, expr_types)) for k, v in expr.fields))

    if isinstance(expr, FieldExpr):
        return FieldExpr(expr.line, expr.col, _opt_expr(expr.target, state, expr_types), expr.field)

    if isinstance(expr, MatchExpr):
        return MatchExpr(
            expr.line,
            expr.col,
            _opt_expr(expr.subject, state, expr_types),
            tuple(
                MatchArm(
                    a.line,
                    a.col,
                    _opt_expr(a.pattern, state, expr_types) if a.pattern is not None else None,
                    (),
                    _opt_expr(a.value_expr, state, expr_types) if a.value_expr is not None else None,
                )
                for a in expr.arms
            ),
        )

    if isinstance(expr, Call):
        orig_args = expr.args
        args = tuple(_opt_expr(a, state, expr_types) for a in orig_args)

        # Fuse relu(matmul(a, b)) -> _nalu_matmul_relu(a, b) (no extra matrix copy).
        if expr.name == "relu" and len(args) == 1:
            inner = args[0]
            if isinstance(inner, Call) and inner.name == "matmul" and len(inner.args) == 2:
                state.fused.append("relu(matmul) -> fused_matmul_relu")
                return Call(expr.line, expr.col, "_nalu_matmul_relu", inner.args)
            # Fuse relu(matmul(x, w) + b) -> linear_relu(x, w, b) when bias is a tensor.
            if (
                isinstance(inner, BinaryOp)
                and inner.op == "+"
                and isinstance(orig_args[0], BinaryOp)
                and expr_types.get(id(orig_args[0].right)) == TENSOR
                and isinstance(inner.left, Call)
                and inner.left.name == "matmul"
                and len(inner.left.args) == 2
            ):
                state.fused.append("relu(matmul + bias) -> fused_linear_relu")
                return Call(
                    expr.line,
                    expr.col,
                    "linear_relu",
                    (inner.left.args[0], inner.left.args[1], inner.right),
                )

        # Fuse sigmoid(matmul(a, b)) -> _nalu_matmul_sigmoid(a, b).
        if expr.name == "sigmoid" and len(args) == 1:
            inner = args[0]
            if isinstance(inner, Call) and inner.name == "matmul" and len(inner.args) == 2:
                state.fused.append("sigmoid(matmul) -> fused_matmul_sigmoid")
                return Call(expr.line, expr.col, "_nalu_matmul_sigmoid", inner.args)

        return Call(expr.line, expr.col, expr.name, args)

    return expr


def _opt_stmts(stmts: tuple[Stmt, ...], state: _OptState, expr_types: dict[int, str]) -> tuple[Stmt, ...]:
    out: list[Stmt] = []
    for s in stmts:
        if isinstance(s, LetStmt):
            out.append(LetStmt(s.line, s.col, s.name, s.type_name, _opt_expr(s.value, state, expr_types)))
        elif isinstance(s, AssignStmt):
            out.append(AssignStmt(s.line, s.col, s.name, s.op, _opt_expr(s.value, state, expr_types)))
        elif isinstance(s, IndexAssignStmt):
            out.append(
                IndexAssignStmt(
                    s.line,
                    s.col,
                    s.target,
                    tuple(_opt_expr(i, state, expr_types) for i in s.indices),
                    s.op,
                    _opt_expr(s.value, state, expr_types),
                )
            )
        elif isinstance(s, IfStmt):
            out.append(
                IfStmt(
                    s.line,
                    s.col,
                    _opt_expr(s.cond, state, expr_types),
                    _opt_stmts(s.then_body, state, expr_types),
                    _opt_stmts(s.else_body, state, expr_types),
                )
            )
        elif isinstance(s, ForStmt):
            out.append(
                ForStmt(
                    s.line,
                    s.col,
                    s.var,
                    _opt_expr(s.start, state, expr_types),
                    _opt_expr(s.end, state, expr_types),
                    _opt_stmts(s.body, state, expr_types),
                )
            )
        elif isinstance(s, WhileStmt):
            out.append(
                WhileStmt(
                    s.line,
                    s.col,
                    _opt_expr(s.cond, state, expr_types),
                    _opt_stmts(s.body, state, expr_types),
                )
            )
        elif isinstance(s, TrainStmt):
            out.append(
                TrainStmt(
                    s.line,
                    s.col,
                    _opt_expr(s.steps, state, expr_types),
                    _opt_expr(s.lr, state, expr_types),
                    _opt_stmts(s.body, state, expr_types),
                )
            )
        elif isinstance(s, ReturnStmt):
            out.append(
                ReturnStmt(
                    s.line,
                    s.col,
                    _opt_expr(s.value, state, expr_types) if s.value is not None else None,
                )
            )
        elif isinstance(s, PrintStmt):
            out.append(PrintStmt(s.line, s.col, tuple(_opt_expr(a, state, expr_types) for a in s.args)))
        elif isinstance(s, StoreSaveStmt):
            out.append(
                StoreSaveStmt(
                    s.line,
                    s.col,
                    _opt_expr(s.store_name, state, expr_types),
                    _opt_expr(s.key, state, expr_types),
                    _opt_expr(s.value, state, expr_types),
                )
            )
        elif isinstance(s, FieldAssignStmt):
            out.append(FieldAssignStmt(s.line, s.col, s.target, s.field, s.op, _opt_expr(s.value, state, expr_types)))
        elif isinstance(s, MatchStmt):
            out.append(
                MatchStmt(
                    s.line,
                    s.col,
                    _opt_expr(s.subject, state, expr_types),
                    tuple(
                        MatchArm(
                            a.line,
                            a.col,
                            _opt_expr(a.pattern, state, expr_types) if a.pattern is not None else None,
                            _opt_stmts(a.body, state, expr_types),
                            None,
                        )
                        for a in s.arms
                    ),
                )
            )
        elif isinstance(s, AssertStmt):
            out.append(
                AssertStmt(
                    s.line,
                    s.col,
                    _opt_expr(s.cond, state, expr_types),
                    _opt_expr(s.message, state, expr_types) if s.message is not None else None,
                )
            )
        elif isinstance(s, ExprStmt):
            out.append(ExprStmt(s.line, s.col, _opt_expr(s.expr, state, expr_types)))
        else:
            out.append(s)
    return tuple(out)


def optimize_checked(checked: CheckResult) -> CheckResult:
    """Apply AI operator fusion & constant folding and re-verify types cleanly."""
    state = _OptState()
    et = checked.expr_types
    opt_fns = tuple(
        FnDecl(
            f.line,
            f.col,
            f.name,
            f.params,
            f.return_type,
            _opt_stmts(f.body, state, et),
            is_pure=f.is_pure,
            effects=f.effects,
            requires=f.requires,
            ensures=f.ensures,
        )
        for f in checked.program.functions
    )
    opt_body = _opt_stmts(checked.program.body, state, et)
    if state.folded == 0 and not state.fused:
        return checked
    opt_prog = Program(
        functions=opt_fns,
        body=opt_body,
        imports=checked.program.imports,
        structs=checked.program.structs,
        enums=checked.program.enums,
        tests=checked.program.tests,
        properties=checked.program.properties,
    )
    new_checked = check_program(opt_prog)
    new_checked.opt_folded = state.folded
    new_checked.opt_fused = state.fused
    return new_checked
