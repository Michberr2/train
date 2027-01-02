"""Clean Python 3.10+ stdlib-only code generator for NaluLang."""
from __future__ import annotations

from .ast_nodes import (
    AssertStmt,
    AssignStmt,
    BOOL,
    BinaryOp,
    BoolLit,
    BreakStmt,
    Call,
    CheckResult,
    ContinueStmt,
    EnumVariantExpr,
    Expr,
    ExprStmt,
    FLOAT,
    FieldAssignStmt,
    FieldExpr,
    FloatLit,
    FnDecl,
    ForStmt,
    INT,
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
    ReturnStmt,
    STR,
    Stmt,
    StoreFindExpr,
    StoreSaveStmt,
    StrLit,
    StructLit,
    TENSOR,
    TrainStmt,
    UnaryOp,
    VOID,
    Var,
    WhileStmt,
)

_PY_RESERVED = frozenset({
    "as", "assert", "async", "await", "class", "def", "del", "elif", "except",
    "finally", "from", "global", "import", "is", "lambda", "nonlocal", "pass",
    "raise", "try", "with", "yield", "None", "True", "False", "main",
})


def _ident(name: str) -> str:
    return f"nalu_u_{name}" if name in _PY_RESERVED else name


_PY_PRINT_HELPERS = """
def _nalu_die(msg: str) -> None:
    import sys
    print(f"NaluLang runtime error: {msg}", file=sys.stderr)
    raise SystemExit(1)


def _nalu_fdiv(a: float, b: float) -> float:
    if b == 0:
        _nalu_die("cannot divide by zero.")
    return float(a) / float(b)


def _nalu_idiv(a: int, b: int) -> int:
    if b == 0:
        _nalu_die("cannot divide by zero.")
    return int(a / b)


def _nalu_imod(a: int, b: int) -> int:
    if b == 0:
        _nalu_die("cannot divide by zero.")
    return a % b


def _nalu_fmt_f64(v: float) -> str:
    clean = 0.0 if v == 0.0 else float(v)
    return f"{clean:.6f}"
""".strip()

_PY_TENSOR_RUNTIME = """
class NaluTensor:
    __slots__ = ("rows", "cols", "size", "data")

    def __init__(self, rows: int, cols: int, data: list[float]) -> None:
        if rows < 0 or cols < 0:
            _nalu_die(f"tensor dimensions cannot be negative ({rows}x{cols}).")
        self.rows = rows
        self.cols = cols
        self.size = rows * cols
        self.data = data

    def get1(self, idx: int) -> float:
        if idx < 0 or idx >= self.size:
            _nalu_die(f"tensor index {idx} out of bounds (len {self.size}).")
        return self.data[idx]

    def get2(self, r: int, c: int) -> float:
        if r < 0 or r >= self.rows or c < 0 or c >= self.cols:
            _nalu_die(f"tensor index [{r}, {c}] out of bounds ({self.rows}x{self.cols}).")
        return self.data[r * self.cols + c]

    def set1(self, idx: int, op: str, val: float) -> None:
        if idx < 0 or idx >= self.size:
            _nalu_die(f"tensor index {idx} out of bounds (len {self.size}).")
        if op == "=":
            self.data[idx] = val
        elif op == "+=":
            self.data[idx] += val
        elif op == "-=":
            self.data[idx] -= val
        elif op == "*=":
            self.data[idx] *= val
        elif op == "/=":
            self.data[idx] = _nalu_fdiv(self.data[idx], val)

    def set2(self, r: int, c: int, op: str, val: float) -> None:
        if r < 0 or r >= self.rows or c < 0 or c >= self.cols:
            _nalu_die(f"tensor index [{r}, {c}] out of bounds ({self.rows}x{self.cols}).")
        idx = r * self.cols + c
        if op == "=":
            self.data[idx] = val
        elif op == "+=":
            self.data[idx] += val
        elif op == "-=":
            self.data[idx] -= val
        elif op == "*=":
            self.data[idx] *= val
        elif op == "/=":
            self.data[idx] = _nalu_fdiv(self.data[idx], val)

    def clone(self) -> "NaluTensor":
        return NaluTensor(self.rows, self.cols, list(self.data))

    def format(self) -> str:
        if self.rows <= 1:
            return "[" + ", ".join(_nalu_fmt_f64(x) for x in self.data) + "]"
        rows = []
        for r in range(self.rows):
            row = self.data[r * self.cols : (r + 1) * self.cols]
            rows.append("[" + ", ".join(_nalu_fmt_f64(x) for x in row) + "]")
        return "[" + ", ".join(rows) + "]"


def _nalu_zeros(rows: int, cols: int) -> NaluTensor:
    if rows < 0 or cols < 0:
        _nalu_die(f"tensor dimensions cannot be negative ({rows}x{cols}).")
    return NaluTensor(rows, cols, [0.0] * (rows * cols))


def _nalu_ones(rows: int, cols: int) -> NaluTensor:
    if rows < 0 or cols < 0:
        _nalu_die(f"tensor dimensions cannot be negative ({rows}x{cols}).")
    return NaluTensor(rows, cols, [1.0] * (rows * cols))


def _nalu_dot(a: NaluTensor, b: NaluTensor) -> float:
    if a.size != b.size:
        _nalu_die(f"dot tensor length mismatch ({a.size} vs {b.size}).")
    return sum(x * y for x, y in zip(a.data, b.data))


def _nalu_matmul(a: NaluTensor, b: NaluTensor) -> NaluTensor:
    if b.rows == 1 and b.cols == a.cols:
        out = [0.0] * a.rows
        for i in range(a.rows):
            off = i * a.cols
            acc = 0.0
            for k in range(a.cols):
                acc += a.data[off + k] * b.data[k]
            out[i] = acc
        return NaluTensor(1, a.rows, out)
    if a.cols != b.rows:
        _nalu_die(f"matmul shape mismatch ({a.rows}x{a.cols} cannot multiply {b.rows}x{b.cols}).")
    out = [0.0] * (a.rows * b.cols)
    for i in range(a.rows):
        a_off = i * a.cols
        c_off = i * b.cols
        for k in range(a.cols):
            aik = a.data[a_off + k]
            b_off = k * b.cols
            for j in range(b.cols):
                out[c_off + j] += aik * b.data[b_off + j]
    return NaluTensor(a.rows, b.cols, out)


def _nalu_relu_t(a: NaluTensor) -> NaluTensor:
    return NaluTensor(a.rows, a.cols, [x if x > 0.0 else 0.0 for x in a.data])


def _nalu_sigmoid_t(a: NaluTensor) -> NaluTensor:
    return NaluTensor(a.rows, a.cols, [1.0 / (1.0 + math.exp(-x)) for x in a.data])


def _nalu_mse_t(a: NaluTensor, b: NaluTensor) -> float:
    if a.size != b.size:
        _nalu_die(f"mse tensor length mismatch ({a.size} vs {b.size}).")
    n = a.size
    if n == 0:
        return 0.0
    return sum((x - y) * (x - y) for x, y in zip(a.data, b.data)) / n


def _nalu_t_add(a: NaluTensor, b: NaluTensor) -> NaluTensor:
    if a.rows != b.rows or a.cols != b.cols:
        _nalu_die(f"tensor shape mismatch ({a.rows}x{a.cols} vs {b.rows}x{b.cols}).")
    return NaluTensor(a.rows, a.cols, [x + y for x, y in zip(a.data, b.data)])


def _nalu_t_sub(a: NaluTensor, b: NaluTensor) -> NaluTensor:
    if a.rows != b.rows or a.cols != b.cols:
        _nalu_die(f"tensor shape mismatch ({a.rows}x{a.cols} vs {b.rows}x{b.cols}).")
    return NaluTensor(a.rows, a.cols, [x - y for x, y in zip(a.data, b.data)])


def _nalu_t_mul(a: NaluTensor, b: NaluTensor) -> NaluTensor:
    if a.rows != b.rows or a.cols != b.cols:
        _nalu_die(f"tensor shape mismatch ({a.rows}x{a.cols} vs {b.rows}x{b.cols}).")
    return NaluTensor(a.rows, a.cols, [x * y for x, y in zip(a.data, b.data)])


def _nalu_t_scale(a: NaluTensor, s: float) -> NaluTensor:
    return NaluTensor(a.rows, a.cols, [x * s for x in a.data])


def _nalu_t_shift(a: NaluTensor, s: float) -> NaluTensor:
    return NaluTensor(a.rows, a.cols, [x + s for x in a.data])


def _nalu_t_rsub(s: float, a: NaluTensor) -> NaluTensor:
    return NaluTensor(a.rows, a.cols, [s - x for x in a.data])


def _nalu_matmul_relu(a: NaluTensor, b: NaluTensor) -> NaluTensor:
    out = _nalu_matmul(a, b)
    out.data = [x if x > 0.0 else 0.0 for x in out.data]
    return out


def _nalu_matmul_sigmoid(a: NaluTensor, b: NaluTensor) -> NaluTensor:
    out = _nalu_matmul(a, b)
    out.data = [1.0 / (1.0 + math.exp(-x)) for x in out.data]
    return out


def _nalu_linear_relu(x: NaluTensor, w: NaluTensor, bias: NaluTensor) -> NaluTensor:
    out = _nalu_matmul(x, w)
    if bias.size == out.cols:
        for r in range(out.rows):
            off = r * out.cols
            for c in range(out.cols):
                v = out.data[off + c] + bias.data[c]
                out.data[off + c] = v if v > 0.0 else 0.0
    elif bias.rows == out.rows and bias.cols == out.cols:
        for i in range(out.size):
            v = out.data[i] + bias.data[i]
            out.data[i] = v if v > 0.0 else 0.0
    else:
        _nalu_die(f"linear_relu bias shape mismatch (output {out.rows}x{out.cols}, bias {bias.rows}x{bias.cols}).")
    return out


def _nalu_softmax(a: NaluTensor) -> NaluTensor:
    out = [0.0] * a.size
    for r in range(a.rows):
        off = r * a.cols
        row = a.data[off : off + a.cols]
        mx = max(row) if row else 0.0
        exps = [math.exp(v - mx) for v in row]
        s = sum(exps)
        inv = 1.0 / s if s > 0.0 else 0.0
        for c, e in enumerate(exps):
            out[off + c] = e * inv
    return NaluTensor(a.rows, a.cols, out)


def _nalu_rmsnorm(a: NaluTensor) -> NaluTensor:
    out = [0.0] * a.size
    for r in range(a.rows):
        off = r * a.cols
        row = a.data[off : off + a.cols]
        ss = sum(v * v for v in row)
        inv = 1.0 / math.sqrt((ss / a.cols if a.cols else 0.0) + 1e-6)
        for c, v in enumerate(row):
            out[off + c] = v * inv
    return NaluTensor(a.rows, a.cols, out)


def _nalu_quantize(w: NaluTensor, mode: str) -> NaluTensor:
    if mode not in ("ternary", "q4"):
        _nalu_die(f"unknown quantize mode '{mode}' (expected 'ternary' or 'q4').")
    out = [0.0] * w.size
    if mode == "q4":
        nblk = (w.size + 31) // 32
        for b in range(nblk):
            s = b * 32
            e = min(s + 32, w.size)
            mx = max((abs(v) for v in w.data[s:e]), default=0.0)
            sc = mx / 7.0 if mx > 1e-12 else 1.0
            for i in range(s, e):
                q = max(-8, min(7, int(math.floor(w.data[i] / sc + 0.5)) if w.data[i] >= 0 else -int(math.floor(-w.data[i] / sc + 0.5))))
                out[i] = float(q) * sc
        return NaluTensor(w.rows, w.cols, out)
    abs_sum = sum(abs(v) for v in w.data)
    sc = abs_sum / w.size if w.size and abs_sum > 1e-12 else 1.0
    for i, v in enumerate(w.data):
        r = v / sc
        q = 1.0 if r >= 0.5 else (-1.0 if r <= -0.5 else 0.0)
        out[i] = q * sc
    return NaluTensor(w.rows, w.cols, out)


def _nalu_qmatmul(x: NaluTensor, qw: NaluTensor) -> NaluTensor:
    if x.rows == 1 and x.cols == qw.cols and x.cols != qw.rows:
        out = [0.0] * qw.rows
        for o in range(qw.rows):
            off = o * x.cols
            out[o] = sum(x.data[k] * qw.data[off + k] for k in range(x.cols))
        return NaluTensor(1, qw.rows, out)
    if x.cols != qw.rows:
        _nalu_die(f"qmatmul shape mismatch ({x.rows}x{x.cols} cannot multiply {qw.rows}x{qw.cols}).")
    return _nalu_matmul(x, qw)
""".strip()

# Native SQLite WAL local store with strictly parameterized queries.
_PY_STORE_RUNTIME = """
def _nalu_store_conn(name: str) -> sqlite3.Connection:
    base = Path(os.environ.get("NALU_STORE_DIR") or ".nalu_store")
    base.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^a-zA-Z0-9_-]", "_", name) or "db"
    conn = sqlite3.connect(str(base / f"{safe}.sqlite"))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS entries (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
    return conn


def _nalu_store_save(name: str, key: str, val: str) -> None:
    with _nalu_store_conn(name) as conn:
        conn.execute(
            "INSERT INTO entries (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, val),
        )


def _nalu_store_find(name: str, query: str) -> str:
    with _nalu_store_conn(name) as conn:
        rows = conn.execute("SELECT k, v FROM entries").fetchall()
    ql = query.lower()
    tokens = [t for t in re.split(r"[^a-z0-9]+", ql) if len(t) >= 2]
    best = ""
    best_score = 0
    for k, v in rows:
        kl = k.lower()
        vl = v.lower()
        sc = 0
        if kl == ql:
            sc += 1000
        if ql and (ql in kl or ql in vl):
            sc += 100
        for tok in tokens:
            if tok in kl:
                sc += 15
            elif tok in vl:
                sc += 10
        if sc > best_score:
            best_score = sc
            best = v
    return best
""".strip()


class _PyEmitter:
    def __init__(self, checked: CheckResult) -> None:
        self.checked = checked
        self.lines: list[str] = []
        self.indent = 0
        self.tmp_id = 0
        self.current_fn_decl: FnDecl | None = None

    def _pytype(self, t: str) -> str:
        base = {INT: "int", FLOAT: "float", BOOL: "bool", STR: "str", TENSOR: "NaluTensor", VOID: "None"}
        return base.get(t, _ident(t))

    def emit(self, text: str = "") -> None:
        pad = "    " * self.indent if text else ""
        self.lines.append(f"{pad}{text}")

    def fresh(self, prefix: str) -> str:
        self.tmp_id += 1
        return f"_nalu_{prefix}_{self.tmp_id}"

    def generate(self) -> str:
        self.emit("# Generated by NaluLang (Python)")
        self.emit("from __future__ import annotations")
        if self.checked.program.structs:
            self.emit("from dataclasses import dataclass")
        self.emit("import math")
        if self.checked.uses_store:
            self.emit("import os")
            self.emit("from pathlib import Path")
            self.emit("import re")
            self.emit("import sqlite3")
        self.emit("")
        self.lines.append(_PY_PRINT_HELPERS)
        self.emit("def _nalu_relu_f64(x: float) -> float: return x if x > 0.0 else 0.0")
        self.emit("def _nalu_sigmoid_f64(x: float) -> float: return 1.0 / (1.0 + math.exp(-x))")
        self.emit("def _nalu_mse_f64(a: float, b: float) -> float: d = a - b; return d * d")
        self.emit("")
        if self.checked.uses_tensor:
            self.lines.append(_PY_TENSOR_RUNTIME)
            self.emit("")
        if self.checked.uses_store:
            self.lines.append(_PY_STORE_RUNTIME)
            self.emit("")

        self._emit_user_types()

        for fn in self.checked.program.functions:
            self._emit_fn(fn)
            self.emit("")

        self.current_fn_decl = None
        self.emit("def main() -> None:")
        self.indent += 1
        if self.checked.program.body:
            for s in self.checked.program.body:
                self._emit_stmt(s)
        elif "main" in self.checked.fn_sigs:
            self.emit(f"{_ident('main')}()")
        else:
            self.emit("pass")
        self.indent -= 1
        self.emit("")
        self.emit('if __name__ == "__main__":')
        self.emit("    main()")
        return "\n".join(self.lines) + "\n"

    def _fmt_py_val(self, code: str, t: str) -> str:
        if t == FLOAT:
            return f"_nalu_fmt_f64({code})"
        if t == TENSOR or t in self.checked.structs:
            return f"({code}).format()"
        if t == BOOL:
            return f'("true" if ({code}) else "false")'
        return f"str({code})"

    def _emit_user_types(self) -> None:
        for en in self.checked.program.enums:
            ename = _ident(en.name)
            self.emit(f"class {ename}:")
            for v in en.variants:
                self.emit(f"    {v} = {v!r}")
            self.emit("")
        for st in self.checked.program.structs:
            sname = _ident(st.name)
            self.emit("@dataclass")
            self.emit(f"class {sname}:")
            for f in st.fields:
                self.emit(f"    {_ident(f.name)}: {self._pytype(f.type_name)}")
            self.emit("    def clone(self) -> '" + sname + "':")
            cargs = ", ".join(f"{_ident(f.name)}=self.{_ident(f.name)}" for f in st.fields)
            self.emit(f"        return {sname}({cargs})")
            self.emit("    def format(self) -> str:")
            fparts = ", ".join(f"'{f.name}: ' + {self._fmt_py_val('self.' + _ident(f.name), f.type_name)}" for f in st.fields)
            self.emit(f'        return "{st.name} {{ " + ", ".join([{fparts}]) + " }}"')
            self.emit("")

    def _emit_fn(self, fn: FnDecl) -> None:
        self.current_fn_decl = fn
        sig = self.checked.fn_sigs[fn.name]
        params = ", ".join(f"{_ident(p.name)}: {self._pytype(p.type_name)}" for p in fn.params)
        self.emit(f"def {_ident(fn.name)}({params}) -> {self._pytype(sig.return_type)}:")
        self.indent += 1
        for req in fn.requires:
            self.emit(f"if not ({self._emit_expr(req)}):")
            self.emit(f'    _nalu_die("contract error: precondition failed in \'{fn.name}\' (line {req.line}).")')
        if not fn.body and not fn.requires:
            self.emit("pass")
        else:
            for s in fn.body:
                self._emit_stmt(s)
        self.indent -= 1
        self.current_fn_decl = None

    def _emit_block(self, stmts: tuple[Stmt, ...]) -> None:
        if not stmts:
            self.emit("pass")
            return
        for s in stmts:
            self._emit_stmt(s)

    def _emit_stmt(self, stmt: Stmt) -> None:
        if isinstance(stmt, LetStmt):
            t = self.checked.let_types[id(stmt)]
            val = self._emit_expr(stmt.value)
            if (t == TENSOR or t in self.checked.structs) and isinstance(stmt.value, Var):
                val = f"{val}.clone()"
            elif t == FLOAT and self.checked.type_of(stmt.value) == INT:
                val = f"float({val})"
            self.emit(f"{_ident(stmt.name)} = {val}")
            return

        if isinstance(stmt, AssignStmt):
            name = _ident(stmt.name)
            target_t = self.checked.assign_types.get(id(stmt))
            vt = self.checked.type_of(stmt.value)
            val = self._emit_expr(stmt.value)
            if stmt.op == "=":
                if target_t == TENSOR and isinstance(stmt.value, Var):
                    val = f"{val}.clone()"
                self.emit(f"{name} = {val}")
                return
            if target_t == TENSOR:
                if vt == TENSOR:
                    op_fn = {"+=": "_nalu_t_add", "-=": "_nalu_t_sub", "*=": "_nalu_t_mul"}[stmt.op]
                    self.emit(f"{name} = {op_fn}({name}, {val})")
                else:
                    if stmt.op == "*=":
                        self.emit(f"{name} = _nalu_t_scale({name}, {val})")
                    elif stmt.op == "+=":
                        self.emit(f"{name} = _nalu_t_shift({name}, {val})")
                    elif stmt.op == "-=":
                        self.emit(f"{name} = _nalu_t_shift({name}, -({val}))")
                return
            if stmt.op == "/=":
                self.emit(f"{name} = _nalu_fdiv({name}, {val})")
            else:
                self.emit(f"{name} {stmt.op} {val}")
            return

        if isinstance(stmt, FieldAssignStmt):
            name = _ident(stmt.target)
            fld = _ident(stmt.field)
            target_t = self.checked.assign_types.get(id(stmt))
            val = self._emit_expr(stmt.value)
            if target_t == FLOAT and self.checked.type_of(stmt.value) == INT:
                val = f"float({val})"
            if stmt.op == "/=":
                self.emit(f"{name}.{fld} = _nalu_fdiv({name}.{fld}, {val})")
            else:
                self.emit(f"{name}.{fld} {stmt.op} {val}")
            return

        if isinstance(stmt, IndexAssignStmt):
            name = _ident(stmt.target)
            op_s = repr(stmt.op)
            val = f"float({self._emit_expr(stmt.value)})"
            if len(stmt.indices) == 1:
                self.emit(f"{name}.set1({self._emit_expr(stmt.indices[0])}, {op_s}, {val})")
            else:
                self.emit(f"{name}.set2({self._emit_expr(stmt.indices[0])}, {self._emit_expr(stmt.indices[1])}, {op_s}, {val})")
            return

        if isinstance(stmt, IfStmt):
            self.emit(f"if {self._emit_expr(stmt.cond)}:")
            self.indent += 1
            self._emit_block(stmt.then_body)
            self.indent -= 1
            if stmt.else_body:
                self.emit("else:")
                self.indent += 1
                self._emit_block(stmt.else_body)
                self.indent -= 1
            return

        if isinstance(stmt, MatchStmt):
            subj_t = self.checked.type_of(stmt.subject)
            sv = self.fresh("match")
            self.emit(f"{sv} = {self._emit_expr(stmt.subject)}")
            for idx, arm in enumerate(stmt.arms):
                if arm.pattern is None:
                    self.emit("else:" if idx > 0 else "if True:")
                else:
                    pat = self._emit_pattern(arm.pattern, subj_t)
                    kw = "if" if idx == 0 else "elif"
                    self.emit(f"{kw} {sv} == {pat}:")
                self.indent += 1
                self._emit_block(arm.body)
                self.indent -= 1
            return

        if isinstance(stmt, AssertStmt):
            cond = self._emit_expr(stmt.cond)
            self.emit(f"if not ({cond}):")
            if stmt.message is not None:
                m = self._emit_expr(stmt.message)
                self.emit(f'    _nalu_die(f"assertion failed (line {stmt.line}): {{{m}}}")')
            else:
                self.emit(f'    _nalu_die("assertion failed (line {stmt.line}).")')
            return

        if isinstance(stmt, ForStmt):
            var = _ident(stmt.var)
            self.emit(f"for {var} in range({self._emit_expr(stmt.start)}, {self._emit_expr(stmt.end)}):")
            self.indent += 1
            self._emit_block(stmt.body)
            self.indent -= 1
            return

        if isinstance(stmt, WhileStmt):
            self.emit(f"while {self._emit_expr(stmt.cond)}:")
            self.indent += 1
            self._emit_block(stmt.body)
            self.indent -= 1
            return

        if isinstance(stmt, TrainStmt):
            steps_v = self.fresh("steps")
            lr_v = self.fresh("lr")
            self.emit(f"{steps_v} = {self._emit_expr(stmt.steps)}")
            self.emit(f"{lr_v} = float({self._emit_expr(stmt.lr)})")
            self.emit(f"lr = {lr_v}")
            self.emit(f"for step in range({steps_v}):")
            self.indent += 1
            self._emit_block(stmt.body)
            self.indent -= 1
            return

        if isinstance(stmt, ReturnStmt):
            if stmt.value is None:
                self.emit("return")
            else:
                fn_decl = self.current_fn_decl
                val = self._emit_expr(stmt.value)
                if fn_decl and fn_decl.ensures:
                    self.emit(f"result = {val}")
                    for ens in fn_decl.ensures:
                        self.emit(f"if not ({self._emit_expr(ens)}):")
                        self.emit(f'    _nalu_die("contract error: postcondition failed in \'{fn_decl.name}\' (line {ens.line}).")')
                    self.emit("return result")
                else:
                    self.emit(f"return {val}")
            return

        if isinstance(stmt, BreakStmt):
            self.emit("break")
            return

        if isinstance(stmt, ContinueStmt):
            self.emit("continue")
            return

        if isinstance(stmt, PrintStmt):
            parts = [self._fmt_py_val(self._emit_expr(arg), self.checked.type_of(arg)) for arg in stmt.args]
            joined = f'" ".join([{", ".join(parts)}])' if parts else '""'
            self.emit(f"print({joined})")
            return

        if isinstance(stmt, StoreSaveStmt):
            sn = self._emit_expr(stmt.store_name)
            k = self._emit_expr(stmt.key)
            v = self._emit_expr(stmt.value)
            self.emit(f"_nalu_store_save({sn}, {k}, {v})")
            return

        if isinstance(stmt, ExprStmt):
            self.emit(self._emit_expr(stmt.expr))
            return

    def _emit_index(self, target: str, indices: tuple[Expr, ...]) -> str:
        if len(indices) == 1:
            return self._emit_expr(indices[0])
        return f"({self._emit_expr(indices[0])}) * {target}.cols + ({self._emit_expr(indices[1])})"

    def _emit_list_tensor(self, lst: ListLit) -> str:
        if isinstance(lst.items[0], ListLit):
            rows = len(lst.items)
            cols = len(lst.items[0].items)
            flat = [
                f"float({self._emit_expr(item)})"
                for row in lst.items
                if isinstance(row, ListLit)
                for item in row.items
            ]
        else:
            rows = 1
            cols = len(lst.items)
            flat = [f"float({self._emit_expr(item)})" for item in lst.items]
        return f"NaluTensor({rows}, {cols}, [{', '.join(flat)}])"

    def _emit_expr(self, expr: Expr) -> str:
        if isinstance(expr, IntLit):
            return str(expr.value)
        if isinstance(expr, FloatLit):
            return repr(float(expr.value))
        if isinstance(expr, BoolLit):
            return "True" if expr.value else "False"
        if isinstance(expr, StrLit):
            return repr(expr.value)
        if isinstance(expr, ListLit):
            return self._emit_list_tensor(expr)
        if isinstance(expr, StructLit):
            st = self.checked.structs[expr.struct_name]
            by_name = dict(expr.fields)
            fparts = []
            for f in st.fields:
                vcode = self._emit_expr(by_name[f.name])
                if f.type_name == FLOAT and self.checked.type_of(by_name[f.name]) == INT:
                    vcode = f"float({vcode})"
                fparts.append(f"{_ident(f.name)}={vcode}")
            return f"{_ident(st.name)}({', '.join(fparts)})"
        if isinstance(expr, EnumVariantExpr):
            return f"{_ident(expr.enum_name)}.{expr.variant}"
        if isinstance(expr, FieldExpr):
            if isinstance(expr.target, Var) and expr.target.name in self.checked.enums and self.checked.expr_types.get(id(expr)) == expr.target.name:
                return f"{_ident(expr.target.name)}.{expr.field}"
            return f"({self._emit_expr(expr.target)}).{_ident(expr.field)}"
        if isinstance(expr, MatchExpr):
            return self._emit_match_expr(expr)
        if isinstance(expr, Var):
            return _ident(expr.name)

        if isinstance(expr, UnaryOp):
            ot = self.checked.type_of(expr.operand)
            inner = self._emit_expr(expr.operand)
            if expr.op == "not":
                return f"(not ({inner}))"
            if ot == TENSOR:
                return f"_nalu_t_scale({inner}, -1.0)"
            return f"(-({inner}))"

        if isinstance(expr, BinaryOp):
            lt = self.checked.type_of(expr.left)
            rt = self.checked.type_of(expr.right)
            op = expr.op
            l = self._emit_expr(expr.left)
            r = self._emit_expr(expr.right)
            if lt == TENSOR or rt == TENSOR:
                if lt == TENSOR and rt == TENSOR:
                    fn = {"+": "_nalu_t_add", "-": "_nalu_t_sub", "*": "_nalu_t_mul"}[op]
                    return f"{fn}({l}, {r})"
                if lt == TENSOR:
                    if op == "*":
                        return f"_nalu_t_scale({l}, float({r}))"
                    if op == "/":
                        return f"_nalu_t_scale({l}, _nalu_fdiv(1.0, float({r})))"
                    if op == "+":
                        return f"_nalu_t_shift({l}, float({r}))"
                    if op == "-":
                        return f"_nalu_t_shift({l}, -float({r}))"
                else:
                    if op == "*":
                        return f"_nalu_t_scale({r}, float({l}))"
                    if op == "+":
                        return f"_nalu_t_shift({r}, float({l}))"
                    if op == "-":
                        return f"_nalu_t_rsub(float({l}), {r})"
            if op == "/":
                return f"_nalu_fdiv({l}, {r})"
            if op == "//":
                return f"_nalu_idiv({l}, {r})"
            if op == "%":
                return f"_nalu_imod({l}, {r})"
            return f"({l} {op} {r})"

        if isinstance(expr, IndexExpr):
            tc = self._emit_expr(expr.target)
            if len(expr.indices) == 1:
                return f"({tc}).get1({self._emit_expr(expr.indices[0])})"
            return f"({tc}).get2({self._emit_expr(expr.indices[0])}, {self._emit_expr(expr.indices[1])})"

        if isinstance(expr, StoreFindExpr):
            return f"_nalu_store_find({self._emit_expr(expr.store_name)}, {self._emit_expr(expr.query)})"

        if isinstance(expr, Call):
            return self._emit_call(expr)

        raise AssertionError(f"Unhandled expr: {expr}")

    def _emit_pattern(self, pat: Expr, subj_t: str) -> str:
        if subj_t in self.checked.enums and isinstance(pat, Var) and pat.name in self.checked.enums[subj_t].variants:
            return f"{_ident(subj_t)}.{pat.name}"
        return self._emit_expr(pat)

    def _emit_match_expr(self, expr: MatchExpr) -> str:
        subj_t = self.checked.type_of(expr.subject)
        subj = self._emit_expr(expr.subject)
        last = expr.arms[-1]
        assert last.value_expr is not None
        acc = self._emit_expr(last.value_expr)
        for arm in reversed(expr.arms[:-1]):
            assert arm.value_expr is not None
            val = self._emit_expr(arm.value_expr)
            if arm.pattern is None:
                acc = val
            else:
                pat = self._emit_pattern(arm.pattern, subj_t)
                acc = f"(({val}) if ({subj}) == ({pat}) else ({acc}))"
        return acc

    def _emit_call(self, call: Call) -> str:
        name = call.name
        args = call.args
        if name == "zeros":
            if len(args) == 1:
                return f"_nalu_zeros(1, {self._emit_expr(args[0])})"
            return f"_nalu_zeros({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "ones":
            if len(args) == 1:
                return f"_nalu_ones(1, {self._emit_expr(args[0])})"
            return f"_nalu_ones({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name in ("vec", "matrix"):
            return self._emit_expr(args[0])
        if name == "dot":
            return f"_nalu_dot({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "matmul":
            return f"_nalu_matmul({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "_nalu_matmul_relu":
            return f"_nalu_matmul_relu({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "_nalu_matmul_sigmoid":
            return f"_nalu_matmul_sigmoid({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "linear_relu":
            return f"_nalu_linear_relu({self._emit_expr(args[0])}, {self._emit_expr(args[1])}, {self._emit_expr(args[2])})"
        if name == "softmax":
            return f"_nalu_softmax({self._emit_expr(args[0])})"
        if name == "rmsnorm":
            return f"_nalu_rmsnorm({self._emit_expr(args[0])})"
        if name == "quantize":
            return f"_nalu_quantize({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "qmatmul":
            return f"_nalu_qmatmul({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "relu":
            if self.checked.type_of(args[0]) == TENSOR:
                return f"_nalu_relu_t({self._emit_expr(args[0])})"
            return f"_nalu_relu_f64({self._emit_expr(args[0])})"
        if name == "sigmoid":
            if self.checked.type_of(args[0]) == TENSOR:
                return f"_nalu_sigmoid_t({self._emit_expr(args[0])})"
            return f"_nalu_sigmoid_f64({self._emit_expr(args[0])})"
        if name == "mse":
            if self.checked.type_of(args[0]) == TENSOR:
                return f"_nalu_mse_t({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
            return f"_nalu_mse_f64({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "sum":
            return f"sum(({self._emit_expr(args[0])}).data)"
        if name == "mean":
            t = self._emit_expr(args[0])
            return f"(sum(({t}).data) / ({t}).size if ({t}).size else 0.0)"
        if name == "len":
            if self.checked.type_of(args[0]) == STR:
                return f"len({self._emit_expr(args[0])})"
            return f"({self._emit_expr(args[0])}).size"
        if name == "rows":
            return f"({self._emit_expr(args[0])}).rows"
        if name == "cols":
            return f"({self._emit_expr(args[0])}).cols"
        if name == "abs":
            return f"float(abs({self._emit_expr(args[0])}))"
        if name in ("sqrt", "exp", "log"):
            return f"math.{name}({self._emit_expr(args[0])})"
        if name in ("min", "max"):
            return f"{name}({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "float":
            return f"float({self._emit_expr(args[0])})"
        if name == "int":
            return f"int({self._emit_expr(args[0])})"

        rendered = ", ".join(self._emit_expr(a) for a in args)
        return f"{_ident(name)}({rendered})"


def emit_py(checked: CheckResult) -> str:
    """Emit clean Python 3.10+ stdlib-only source from a checked AST."""
    return _PyEmitter(checked).generate()
