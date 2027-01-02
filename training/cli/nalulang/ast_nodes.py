"""AST nodes, type constants, and plain-English diagnostics for NaluLang v3."""
from __future__ import annotations

from dataclasses import dataclass, field

# Core built-in type names.
INT = "int"
FLOAT = "float"
BOOL = "bool"
STR = "str"
TENSOR = "tensor"
VOID = "void"
VALID_TYPES = frozenset({INT, FLOAT, BOOL, STR, TENSOR, VOID})

# Typed side-effect names for `pure fn` and `uses [...]`.
VALID_EFFECTS = frozenset({"io", "store", "ai", "net", "fs"})


class NaluLangError(Exception):
    """Plain-English syntax, type, contract, or build error with source location."""

    def __init__(
        self,
        message: str,
        *,
        line: int = 0,
        col: int = 0,
        hint: str = "",
        phase: str = "NaluLang",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.line = line
        self.col = col
        self.hint = hint
        self.phase = phase

    def format_plain(self, source: str = "", filename: str = "") -> str:
        loc = ""
        if filename and self.line > 0:
            loc = f" in {filename} (line {self.line}, column {self.col})"
        elif self.line > 0:
            loc = f" on line {self.line}, column {self.col}"
        parts = [f"{self.phase} problem{loc}: {self.message}"]
        if source and self.line > 0:
            lines = source.splitlines()
            if 1 <= self.line <= len(lines):
                src_line = lines[self.line - 1]
                parts.append(f"  {self.line} | {src_line}")
                if self.col > 0:
                    pad = " " * (len(str(self.line)) + 3 + max(0, self.col - 1))
                    parts.append(f"{pad}^")
        if self.hint:
            parts.append(f"  Tip: {self.hint}")
        return "\n".join(parts)


# --- Base markers ---


@dataclass(frozen=True)
class Node:
    line: int
    col: int


class Stmt(Node):
    pass


class Expr(Node):
    pass


# --- Program & Top-Level Declarations ---


@dataclass(frozen=True)
class ImportDecl(Node):
    path: str


@dataclass(frozen=True)
class FieldDecl(Node):
    name: str
    type_name: str


@dataclass(frozen=True)
class StructDecl(Node):
    name: str
    fields: tuple[FieldDecl, ...]


@dataclass(frozen=True)
class EnumDecl(Node):
    name: str
    variants: tuple[str, ...]


@dataclass(frozen=True)
class Param(Node):
    name: str
    type_name: str


@dataclass(frozen=True)
class FnDecl(Node):
    name: str
    params: tuple[Param, ...]
    return_type: str | None
    body: tuple[Stmt, ...]
    is_pure: bool = False
    effects: frozenset[str] | None = None  # None = unconstrained; frozenset() = pure
    requires: tuple[Expr, ...] = ()
    ensures: tuple[Expr, ...] = ()


@dataclass(frozen=True)
class TestDecl(Node):
    name: str
    body: tuple[Stmt, ...]


@dataclass(frozen=True)
class PropertyParam(Node):
    name: str
    type_name: str
    start: Expr
    end: Expr


@dataclass(frozen=True)
class PropertyDecl(Node):
    name: str
    params: tuple[PropertyParam, ...]
    body: tuple[Stmt, ...]


@dataclass(frozen=True)
class Program:
    functions: tuple[FnDecl, ...]
    body: tuple[Stmt, ...]
    imports: tuple[ImportDecl, ...] = ()
    structs: tuple[StructDecl, ...] = ()
    enums: tuple[EnumDecl, ...] = ()
    tests: tuple[TestDecl, ...] = ()
    properties: tuple[PropertyDecl, ...] = ()


# --- Match Arm ---


@dataclass(frozen=True)
class MatchArm(Node):
    pattern: Expr | None  # None = wildcard `_`
    body: tuple[Stmt, ...]
    value_expr: Expr | None = None  # Set when arm is a single expression


# --- Statements ---


@dataclass(frozen=True)
class LetStmt(Stmt):
    name: str
    type_name: str | None
    value: Expr


@dataclass(frozen=True)
class AssignStmt(Stmt):
    name: str
    op: str  # "=", "+=", "-=", "*=", "/="
    value: Expr


@dataclass(frozen=True)
class IndexAssignStmt(Stmt):
    target: str
    indices: tuple[Expr, ...]
    op: str
    value: Expr


@dataclass(frozen=True)
class FieldAssignStmt(Stmt):
    target: str
    field: str
    op: str
    value: Expr


@dataclass(frozen=True)
class IfStmt(Stmt):
    cond: Expr
    then_body: tuple[Stmt, ...]
    else_body: tuple[Stmt, ...] = ()


@dataclass(frozen=True)
class MatchStmt(Stmt):
    subject: Expr
    arms: tuple[MatchArm, ...]


@dataclass(frozen=True)
class ForStmt(Stmt):
    var: str
    start: Expr
    end: Expr
    body: tuple[Stmt, ...]


@dataclass(frozen=True)
class WhileStmt(Stmt):
    cond: Expr
    body: tuple[Stmt, ...]


@dataclass(frozen=True)
class TrainStmt(Stmt):
    steps: Expr
    lr: Expr
    body: tuple[Stmt, ...]


@dataclass(frozen=True)
class ReturnStmt(Stmt):
    value: Expr | None


@dataclass(frozen=True)
class BreakStmt(Stmt):
    pass


@dataclass(frozen=True)
class ContinueStmt(Stmt):
    pass


@dataclass(frozen=True)
class AssertStmt(Stmt):
    cond: Expr
    message: Expr | None = None


@dataclass(frozen=True)
class PrintStmt(Stmt):
    args: tuple[Expr, ...]


@dataclass(frozen=True)
class StoreSaveStmt(Stmt):
    store_name: Expr
    key: Expr
    value: Expr


@dataclass(frozen=True)
class ExprStmt(Stmt):
    expr: Expr


# --- Expressions ---


@dataclass(frozen=True)
class IntLit(Expr):
    value: int


@dataclass(frozen=True)
class FloatLit(Expr):
    value: float


@dataclass(frozen=True)
class BoolLit(Expr):
    value: bool


@dataclass(frozen=True)
class StrLit(Expr):
    value: str


@dataclass(frozen=True)
class ListLit(Expr):
    items: tuple[Expr, ...]


@dataclass(frozen=True)
class StructLit(Expr):
    struct_name: str
    fields: tuple[tuple[str, Expr], ...]


@dataclass(frozen=True)
class FieldExpr(Expr):
    target: Expr
    field: str


@dataclass(frozen=True)
class EnumVariantExpr(Expr):
    enum_name: str
    variant: str


@dataclass(frozen=True)
class MatchExpr(Expr):
    subject: Expr
    arms: tuple[MatchArm, ...]


@dataclass(frozen=True)
class Var(Expr):
    name: str


@dataclass(frozen=True)
class UnaryOp(Expr):
    op: str  # "-", "not"
    operand: Expr


@dataclass(frozen=True)
class BinaryOp(Expr):
    op: str
    left: Expr
    right: Expr


@dataclass(frozen=True)
class Call(Expr):
    name: str
    args: tuple[Expr, ...]


@dataclass(frozen=True)
class IndexExpr(Expr):
    target: Expr
    indices: tuple[Expr, ...]


@dataclass(frozen=True)
class StoreFindExpr(Expr):
    store_name: Expr
    query: Expr


# --- Type-check summary ---


@dataclass
class FnSig:
    name: str
    param_types: tuple[str, ...]
    return_type: str
    effects: frozenset[str] | None = None
    inferred_effects: frozenset[str] = field(default_factory=frozenset)


@dataclass
class CheckResult:
    program: Program
    expr_types: dict[int, str] = field(default_factory=dict)
    let_types: dict[int, str] = field(default_factory=dict)
    assign_types: dict[int, str] = field(default_factory=dict)
    fn_sigs: dict[str, FnSig] = field(default_factory=dict)
    structs: dict[str, StructDecl] = field(default_factory=dict)
    enums: dict[str, EnumDecl] = field(default_factory=dict)
    mutated_vars: dict[str, set[str]] = field(default_factory=dict)
    uses_tensor: bool = False
    uses_store: bool = False
    uses_str_concat: bool = False
    uses_math: bool = False
    uses_train: bool = False
    uses_quant: bool = False
    opt_folded: int = 0
    opt_fused: list[str] = field(default_factory=list)

    def type_of(self, expr: Expr) -> str:
        return self.expr_types[id(expr)]
