"""Clean, idiomatic Rust code generator for NaluLang."""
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

_RUST_RESERVED = frozenset({
    "as", "async", "await", "const", "crate", "dyn", "enum", "extern",
    "impl", "loop", "match", "mod", "move", "mut", "pub", "ref", "Self",
    "self", "static", "struct", "super", "trait", "type", "unsafe", "use",
    "where", "main",
})


def _ident(name: str) -> str:
    return f"nalu_u_{name}" if name in _RUST_RESERVED else name


def _rs_str(text: str) -> str:
    out: list[str] = ['"']
    for ch in text:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            out.append(f"\\u{{{code:04x}}}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _rs_float(val: float) -> str:
    s = repr(float(val))
    if "." not in s and "e" not in s and "E" not in s:
        s += ".0"
    return f"{s}_f64"


_RUST_PRINT_HELPERS = """
fn nalu_fmt_f64(v: f64) -> String {
    let clean = if v == 0.0 { 0.0 } else { v };
    format!("{:.6}", clean)
}
""".strip()

_RUST_TENSOR_RUNTIME = """
#[derive(Clone)]
struct NaluTensor {
    rows: usize,
    cols: usize,
    data: Vec<f64>,
}

impl NaluTensor {
    fn zeros(rows: i64, cols: i64) -> Self {
        if rows < 0 || cols < 0 {
            eprintln!("NaluLang runtime error: tensor dimensions cannot be negative ({}x{}).", rows, cols);
            std::process::exit(1);
        }
        let (r, c) = (rows as usize, cols as usize);
        Self { rows: r, cols: c, data: vec![0.0; r * c] }
    }
    fn ones(rows: i64, cols: i64) -> Self {
        if rows < 0 || cols < 0 {
            eprintln!("NaluLang runtime error: tensor dimensions cannot be negative ({}x{}).", rows, cols);
            std::process::exit(1);
        }
        let (r, c) = (rows as usize, cols as usize);
        Self { rows: r, cols: c, data: vec![1.0; r * c] }
    }
    fn from_vec(rows: usize, cols: usize, data: Vec<f64>) -> Self {
        Self { rows, cols, data }
    }
    fn get1(&self, idx: i64) -> f64 {
        if idx < 0 || (idx as usize) >= self.data.len() {
            eprintln!("NaluLang runtime error: tensor index {} out of bounds (len {}).", idx, self.data.len());
            std::process::exit(1);
        }
        self.data[idx as usize]
    }
    fn get2(&self, r: i64, c: i64) -> f64 {
        if r < 0 || (r as usize) >= self.rows || c < 0 || (c as usize) >= self.cols {
            eprintln!("NaluLang runtime error: tensor index [{}, {}] out of bounds ({}x{}).", r, c, self.rows, self.cols);
            std::process::exit(1);
        }
        self.data[(r as usize) * self.cols + (c as usize)]
    }
    fn at1_mut(&mut self, idx: i64) -> &mut f64 {
        if idx < 0 || (idx as usize) >= self.data.len() {
            eprintln!("NaluLang runtime error: tensor index {} out of bounds (len {}).", idx, self.data.len());
            std::process::exit(1);
        }
        &mut self.data[idx as usize]
    }
    fn at2_mut(&mut self, r: i64, c: i64) -> &mut f64 {
        if r < 0 || (r as usize) >= self.rows || c < 0 || (c as usize) >= self.cols {
            eprintln!("NaluLang runtime error: tensor index [{}, {}] out of bounds ({}x{}).", r, c, self.rows, self.cols);
            std::process::exit(1);
        }
        let cols = self.cols;
        &mut self.data[(r as usize) * cols + (c as usize)]
    }
    fn fmt_str(&self) -> String {
        if self.rows <= 1 {
            let parts: Vec<String> = self.data.iter().map(|&x| nalu_fmt_f64(x)).collect();
            return format!("[{}]", parts.join(", "));
        }
        let mut row_strs = Vec::with_capacity(self.rows);
        for r in 0..self.rows {
            let slice = &self.data[r * self.cols..(r + 1) * self.cols];
            let parts: Vec<String> = slice.iter().map(|&x| nalu_fmt_f64(x)).collect();
            row_strs.push(format!("[{}]", parts.join(", ")));
        }
        format!("[{}]", row_strs.join(", "))
    }
}

fn nalu_dot(a: &NaluTensor, b: &NaluTensor) -> f64 {
    if a.data.len() != b.data.len() {
        eprintln!("NaluLang runtime error: dot tensor length mismatch ({} vs {}).", a.data.len(), b.data.len());
        std::process::exit(1);
    }
    a.data.iter().zip(b.data.iter()).map(|(x, y)| x * y).sum()
}

fn nalu_matmul(a: &NaluTensor, b: &NaluTensor) -> NaluTensor {
    if b.rows == 1 && b.cols == a.cols {
        let mut out = NaluTensor::zeros(1, a.rows as i64);
        for i in 0..a.rows {
            let row = &a.data[i * a.cols..(i + 1) * a.cols];
            let mut acc = 0.0;
            for k in 0..a.cols {
                acc += row[k] * b.data[k];
            }
            out.data[i] = acc;
        }
        return out;
    }
    if a.cols != b.rows {
        eprintln!("NaluLang runtime error: matmul shape mismatch ({}x{} cannot multiply {}x{}).", a.rows, a.cols, b.rows, b.cols);
        std::process::exit(1);
    }
    let mut out = NaluTensor::zeros(a.rows as i64, b.cols as i64);
    for i in 0..a.rows {
        for k in 0..a.cols {
            let aik = a.data[i * a.cols + k];
            let bk = &b.data[k * b.cols..(k + 1) * b.cols];
            let ci = &mut out.data[i * b.cols..(i + 1) * b.cols];
            for j in 0..b.cols {
                ci[j] += aik * bk[j];
            }
        }
    }
    out
}

fn nalu_relu_t(a: &NaluTensor) -> NaluTensor {
    let data = a.data.iter().map(|&x| if x > 0.0 { x } else { 0.0 }).collect();
    NaluTensor::from_vec(a.rows, a.cols, data)
}

fn nalu_sigmoid_t(a: &NaluTensor) -> NaluTensor {
    let data = a.data.iter().map(|&x| 1.0 / (1.0 + (-x).exp())).collect();
    NaluTensor::from_vec(a.rows, a.cols, data)
}

fn nalu_mse_t(a: &NaluTensor, b: &NaluTensor) -> f64 {
    if a.data.len() != b.data.len() {
        eprintln!("NaluLang runtime error: mse tensor length mismatch ({} vs {}).", a.data.len(), b.data.len());
        std::process::exit(1);
    }
    let n = a.data.len();
    if n == 0 { return 0.0; }
    let sum: f64 = a.data.iter().zip(b.data.iter()).map(|(x, y)| {
        let d = x - y;
        d * d
    }).sum();
    sum / (n as f64)
}

fn nalu_sum(a: &NaluTensor) -> f64 { a.data.iter().sum() }

fn nalu_mean(a: &NaluTensor) -> f64 {
    if a.data.is_empty() { 0.0 } else { nalu_sum(a) / (a.data.len() as f64) }
}

fn nalu_t_add(a: &NaluTensor, b: &NaluTensor) -> NaluTensor {
    if a.rows != b.rows || a.cols != b.cols {
        eprintln!("NaluLang runtime error: tensor shape mismatch ({}x{} vs {}x{}).", a.rows, a.cols, b.rows, b.cols);
        std::process::exit(1);
    }
    let data = a.data.iter().zip(b.data.iter()).map(|(x, y)| x + y).collect();
    NaluTensor::from_vec(a.rows, a.cols, data)
}

fn nalu_t_sub(a: &NaluTensor, b: &NaluTensor) -> NaluTensor {
    if a.rows != b.rows || a.cols != b.cols {
        eprintln!("NaluLang runtime error: tensor shape mismatch ({}x{} vs {}x{}).", a.rows, a.cols, b.rows, b.cols);
        std::process::exit(1);
    }
    let data = a.data.iter().zip(b.data.iter()).map(|(x, y)| x - y).collect();
    NaluTensor::from_vec(a.rows, a.cols, data)
}

fn nalu_t_mul(a: &NaluTensor, b: &NaluTensor) -> NaluTensor {
    if a.rows != b.rows || a.cols != b.cols {
        eprintln!("NaluLang runtime error: tensor shape mismatch ({}x{} vs {}x{}).", a.rows, a.cols, b.rows, b.cols);
        std::process::exit(1);
    }
    let data = a.data.iter().zip(b.data.iter()).map(|(x, y)| x * y).collect();
    NaluTensor::from_vec(a.rows, a.cols, data)
}

fn nalu_t_scale(a: &NaluTensor, s: f64) -> NaluTensor {
    let data = a.data.iter().map(|&x| x * s).collect();
    NaluTensor::from_vec(a.rows, a.cols, data)
}

fn nalu_t_shift(a: &NaluTensor, s: f64) -> NaluTensor {
    let data = a.data.iter().map(|&x| x + s).collect();
    NaluTensor::from_vec(a.rows, a.cols, data)
}

fn nalu_t_rsub(s: f64, a: &NaluTensor) -> NaluTensor {
    let data = a.data.iter().map(|&x| s - x).collect();
    NaluTensor::from_vec(a.rows, a.cols, data)
}

fn nalu_matmul_relu(a: &NaluTensor, b: &NaluTensor) -> NaluTensor {
    let mut out = nalu_matmul(a, b);
    for v in &mut out.data { if *v < 0.0 { *v = 0.0; } }
    out
}

fn nalu_matmul_sigmoid(a: &NaluTensor, b: &NaluTensor) -> NaluTensor {
    let mut out = nalu_matmul(a, b);
    for v in &mut out.data { *v = 1.0 / (1.0 + (-*v).exp()); }
    out
}

fn nalu_linear_relu(x: &NaluTensor, w: &NaluTensor, bias: &NaluTensor) -> NaluTensor {
    let mut out = nalu_matmul(x, w);
    if bias.data.len() == out.cols {
        for r in 0..out.rows {
            for c in 0..out.cols {
                let v = out.data[r * out.cols + c] + bias.data[c];
                out.data[r * out.cols + c] = if v > 0.0 { v } else { 0.0 };
            }
        }
    } else if bias.rows == out.rows && bias.cols == out.cols {
        for i in 0..out.data.len() {
            let v = out.data[i] + bias.data[i];
            out.data[i] = if v > 0.0 { v } else { 0.0 };
        }
    } else {
        eprintln!("NaluLang runtime error: linear_relu bias shape mismatch (output {}x{}, bias {}x{}).", out.rows, out.cols, bias.rows, bias.cols);
        std::process::exit(1);
    }
    out
}

fn nalu_softmax(a: &NaluTensor) -> NaluTensor {
    let mut out = NaluTensor::zeros(a.rows as i64, a.cols as i64);
    for r in 0..a.rows {
        let row = &a.data[r * a.cols..(r + 1) * a.cols];
        let mx = row.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        let mut sum = 0.0;
        for c in 0..a.cols {
            let e = (row[c] - mx).exp();
            out.data[r * a.cols + c] = e;
            sum += e;
        }
        let inv = if sum > 0.0 { 1.0 / sum } else { 0.0 };
        for c in 0..a.cols { out.data[r * a.cols + c] *= inv; }
    }
    out
}

fn nalu_rmsnorm(a: &NaluTensor) -> NaluTensor {
    let mut out = NaluTensor::zeros(a.rows as i64, a.cols as i64);
    for r in 0..a.rows {
        let row = &a.data[r * a.cols..(r + 1) * a.cols];
        let ss: f64 = row.iter().map(|&x| x * x).sum();
        let inv = 1.0 / ((if a.cols > 0 { ss / (a.cols as f64) } else { 0.0 }) + 1e-6).sqrt();
        for c in 0..a.cols { out.data[r * a.cols + c] = row[c] * inv; }
    }
    out
}

fn nalu_quantize(w: &NaluTensor, mode: &str) -> NaluTensor {
    if mode != "ternary" && mode != "q4" {
        eprintln!("NaluLang runtime error: unknown quantize mode '{}' (expected 'ternary' or 'q4').", mode);
        std::process::exit(1);
    }
    let mut data = vec![0.0; w.data.len()];
    if mode == "q4" {
        let nblk = (w.data.len() + 31) / 32;
        for b in 0..nblk {
            let s = b * 32;
            let e = (s + 32).min(w.data.len());
            let mx = w.data[s..e].iter().map(|x| x.abs()).fold(0.0_f64, f64::max);
            let sc = if mx > 1e-12 { mx / 7.0 } else { 1.0 };
            for i in s..e {
                let q = (w.data[i] / sc).round().clamp(-8.0, 7.0);
                data[i] = q * sc;
            }
        }
        return NaluTensor::from_vec(w.rows, w.cols, data);
    }
    let abs_sum: f64 = w.data.iter().map(|x| x.abs()).sum();
    let sc = if !w.data.is_empty() && abs_sum > 1e-12 { abs_sum / (w.data.len() as f64) } else { 1.0 };
    for i in 0..w.data.len() {
        let r = w.data[i] / sc;
        let q = if r >= 0.5 { 1.0 } else if r <= -0.5 { -1.0 } else { 0.0 };
        data[i] = q * sc;
    }
    NaluTensor::from_vec(w.rows, w.cols, data)
}

fn nalu_qmatmul(x: &NaluTensor, qw: &NaluTensor) -> NaluTensor {
    if x.rows == 1 && x.cols == qw.cols && x.cols != qw.rows {
        let mut out = NaluTensor::zeros(1, qw.rows as i64);
        for o in 0..qw.rows {
            let mut acc = 0.0;
            for k in 0..x.cols { acc += x.data[k] * qw.data[o * x.cols + k]; }
            out.data[o] = acc;
        }
        return out;
    }
    if x.cols != qw.rows {
        eprintln!("NaluLang runtime error: qmatmul shape mismatch ({}x{} cannot multiply {}x{}).", x.rows, x.cols, qw.rows, qw.cols);
        std::process::exit(1);
    }
    nalu_matmul(x, qw)
}
""".strip()

_RUST_STORE_RUNTIME = """
fn nalu_store_path(name: &str) -> std::path::PathBuf {
    let dir = std::env::var("NALU_STORE_DIR").ok()
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| ".nalu_store".to_string());
    let _ = std::fs::create_dir_all(&dir);
    let safe: String = name.chars()
        .map(|c| if c.is_ascii_alphanumeric() || c == '_' || c == '-' { c } else { '_' })
        .collect();
    let stem = if safe.is_empty() { "db".to_string() } else { safe };
    std::path::PathBuf::from(dir).join(format!("{}.naludb", stem))
}

fn nalu_esc(s: &str) -> String {
    s.replace('\\\\', "\\\\\\\\")
        .replace('\\t', "\\\\t")
        .replace('\\n', "\\\\n")
        .replace('\\r', "\\\\r")
}

fn nalu_unesc(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut chars = s.chars();
    while let Some(c) = chars.next() {
        if c == '\\\\' {
            match chars.next() {
                Some('t') => out.push('\\t'),
                Some('n') => out.push('\\n'),
                Some('r') => out.push('\\r'),
                Some(other) => out.push(other),
                None => out.push('\\\\'),
            }
        } else {
            out.push(c);
        }
    }
    out
}

fn nalu_store_save(name: &str, key: &str, val: &str) {
    let path = nalu_store_path(name);
    let mut kept: Vec<String> = Vec::new();
    if let Ok(content) = std::fs::read_to_string(&path) {
        for line in content.lines() {
            if let Some((k, _)) = line.split_once('\\t') {
                if nalu_unesc(k) != key {
                    kept.push(line.to_string());
                }
            }
        }
    }
    kept.push(format!("{}\\t{}", nalu_esc(key), nalu_esc(val)));
    let _ = std::fs::write(&path, kept.join("\\n") + "\\n");
}

fn nalu_store_find(name: &str, query: &str) -> String {
    let path = nalu_store_path(name);
    let content = match std::fs::read_to_string(&path) {
        Ok(c) => c,
        Err(_) => return String::new(),
    };
    let ql = query.to_lowercase();
    let tokens: Vec<&str> = ql.split(|c: char| !c.is_ascii_alphanumeric())
        .filter(|t| t.len() >= 2)
        .collect();
    let mut best = String::new();
    let mut best_score = 0;
    for line in content.lines() {
        if let Some((ek, ev)) = line.split_once('\\t') {
            let k = nalu_unesc(ek);
            let v = nalu_unesc(ev);
            let kl = k.to_lowercase();
            let vl = v.to_lowercase();
            let mut sc = 0;
            if kl == ql { sc += 1000; }
            if !ql.is_empty() && (kl.contains(&ql) || vl.contains(&ql)) { sc += 100; }
            for tok in &tokens {
                if kl.contains(tok) { sc += 15; }
                else if vl.contains(tok) { sc += 10; }
            }
            if sc > best_score {
                best_score = sc;
                best = v;
            }
        }
    }
    best
}
""".strip()


class _RustEmitter:
    def __init__(self, checked: CheckResult) -> None:
        self.checked = checked
        self.lines: list[str] = []
        self.indent = 0
        self.current_fn = "__main__"
        self.current_fn_decl: FnDecl | None = None
        self.tmp_id = 0

    def _rtype(self, t: str) -> str:
        base = {INT: "i64", FLOAT: "f64", BOOL: "bool", STR: "String", TENSOR: "NaluTensor", VOID: "()"}
        return base.get(t, _ident(t))

    def emit(self, text: str = "") -> None:
        pad = "    " * self.indent if text else ""
        self.lines.append(f"{pad}{text}")

    def fresh(self, prefix: str) -> str:
        self.tmp_id += 1
        return f"_nalu_{prefix}_{self.tmp_id}"

    def _is_mut(self, name: str) -> bool:
        return name in self.checked.mutated_vars.get(self.current_fn, set())

    def generate(self) -> str:
        self.emit("// Generated by NaluLang (Rust)")
        self.emit("#![allow(dead_code, unused_variables, unused_parens)]")
        self.emit("")
        self.lines.append(_RUST_PRINT_HELPERS)
        self.emit("fn nalu_relu_f64(x: f64) -> f64 { if x > 0.0 { x } else { 0.0 } }")
        self.emit("fn nalu_sigmoid_f64(x: f64) -> f64 { 1.0 / (1.0 + (-x).exp()) }")
        self.emit("fn nalu_mse_f64(a: f64, b: f64) -> f64 { let d = a - b; d * d }")
        self.emit('fn nalu_fdiv(a: f64, b: f64) -> f64 { if b == 0.0 { eprintln!("NaluLang runtime error: cannot divide by zero."); std::process::exit(1); } a / b }')
        self.emit('fn nalu_idiv(a: i64, b: i64) -> i64 { if b == 0 { eprintln!("NaluLang runtime error: cannot divide by zero."); std::process::exit(1); } a / b }')
        self.emit('fn nalu_imod(a: i64, b: i64) -> i64 { if b == 0 { eprintln!("NaluLang runtime error: cannot divide by zero."); std::process::exit(1); } a % b }')
        self.emit("")
        if self.checked.uses_tensor:
            self.lines.append(_RUST_TENSOR_RUNTIME)
            self.emit("")
        if self.checked.uses_store:
            self.lines.append(_RUST_STORE_RUNTIME)
            self.emit("")

        self._emit_user_types()

        for fn in self.checked.program.functions:
            self._emit_fn(fn)
            self.emit("")

        self.current_fn = "__main__"
        self.current_fn_decl = None
        self.emit("fn main() {")
        self.indent += 1
        if self.checked.program.body:
            for s in self.checked.program.body:
                self._emit_stmt(s)
        elif "main" in self.checked.fn_sigs:
            self.emit(f"{_ident('main')}();")
        self.indent -= 1
        self.emit("}")
        return "\n".join(self.lines) + "\n"

    def _fmt_rust_val(self, expr_code: str, t: str) -> str:
        if t == FLOAT:
            return f"nalu_fmt_f64({expr_code})"
        if t == TENSOR or t in self.checked.structs or t in self.checked.enums:
            return f"({expr_code}).fmt_str()"
        return f"format!(\"{{}}\", {expr_code})"

    def _emit_user_types(self) -> None:
        for en in self.checked.program.enums:
            ename = _ident(en.name)
            self.emit("#[derive(Clone, Copy, PartialEq, Eq)]")
            self.emit(f"enum {ename} {{ {', '.join(en.variants)} }}")
            self.emit(f"impl {ename} {{")
            self.emit("    fn fmt_str(&self) -> String {")
            arms = ", ".join(f'{ename}::{v} => "{v}"' for v in en.variants)
            self.emit(f"        match self {{ {arms} }}.to_string()")
            self.emit("    }")
            self.emit("}")
            self.emit("")
        for st in self.checked.program.structs:
            sname = _ident(st.name)
            self.emit("#[derive(Clone)]")
            self.emit(f"struct {sname} {{")
            for f in st.fields:
                self.emit(f"    {_ident(f.name)}: {self._rtype(f.type_name)},")
            self.emit("}")
            self.emit(f"impl {sname} {{")
            self.emit("    fn fmt_str(&self) -> String {")
            fmt_parts = ", ".join(f"{f.name}: {{}}" for f in st.fields)
            val_parts = ", ".join(self._fmt_rust_val(f"self.{_ident(f.name)}", f.type_name) for f in st.fields)
            self.emit(f'        format!("{st.name} {{{{ {fmt_parts} }}}}", {val_parts})')
            self.emit("    }")
            self.emit("}")
            self.emit("")

    def _emit_fn(self, fn: FnDecl) -> None:
        self.current_fn = fn.name
        self.current_fn_decl = fn
        sig = self.checked.fn_sigs[fn.name]
        mut_set = self.checked.mutated_vars.get(fn.name, set())
        params = []
        for p in fn.params:
            mut_kw = "mut " if p.name in mut_set else ""
            params.append(f"{mut_kw}{_ident(p.name)}: {self._rtype(p.type_name)}")
        ret = "" if sig.return_type == VOID else f" -> {self._rtype(sig.return_type)}"
        self.emit(f"fn {_ident(fn.name)}({', '.join(params)}){ret} {{")
        self.indent += 1
        for req in fn.requires:
            self.emit(
                f'if !({self._emit_expr(req)}) {{ eprintln!("NaluLang contract error: precondition failed in \'{fn.name}\' (line {req.line})."); std::process::exit(1); }}'
            )
        for s in fn.body:
            self._emit_stmt(s)
        self.indent -= 1
        self.emit("}")
        self.current_fn_decl = None

    def _emit_stmt(self, stmt: Stmt) -> None:
        if isinstance(stmt, LetStmt):
            t = self.checked.let_types[id(stmt)]
            mut_kw = "mut " if self._is_mut(stmt.name) else ""
            val = self._emit_expr(stmt.value, want_type=t, owned=True)
            self.emit(f"let {mut_kw}{_ident(stmt.name)}: {self._rtype(t)} = {val};")
            return

        if isinstance(stmt, AssignStmt):
            name = _ident(stmt.name)
            target_t = self.checked.assign_types.get(id(stmt))
            vt = self.checked.type_of(stmt.value)
            if stmt.op == "=":
                val = self._emit_expr(stmt.value, want_type=target_t, owned=True)
                self.emit(f"{name} = {val};")
                return
            if stmt.op == "+=" and vt == STR:
                val = self._emit_expr(stmt.value)
                self.emit(f"{name}.push_str(&{val});")
                return
            if target_t == TENSOR:
                if vt == TENSOR:
                    rhs = self._emit_expr(stmt.value)
                    op_fn = {"+=": "nalu_t_add", "-=": "nalu_t_sub", "*=": "nalu_t_mul"}[stmt.op]
                    self.emit(f"{name} = {op_fn}(&{name}, &{rhs});")
                else:
                    rhs = self._emit_expr(stmt.value, want_type=FLOAT)
                    if stmt.op == "*=":
                        self.emit(f"{name} = nalu_t_scale(&{name}, {rhs});")
                    elif stmt.op == "+=":
                        self.emit(f"{name} = nalu_t_shift(&{name}, {rhs});")
                    elif stmt.op == "-=":
                        self.emit(f"{name} = nalu_t_shift(&{name}, -({rhs}));")
                return
            val = self._emit_expr(stmt.value, want_type=target_t)
            if stmt.op == "/=":
                self.emit(f"{name} = nalu_fdiv({name}, {val});")
            else:
                self.emit(f"{name} {stmt.op} {val};")
            return

        if isinstance(stmt, FieldAssignStmt):
            name = _ident(stmt.target)
            fld = _ident(stmt.field)
            target_t = self.checked.assign_types.get(id(stmt))
            val = self._emit_expr(stmt.value, want_type=target_t, owned=True)
            if stmt.op == "/=":
                self.emit(f"{name}.{fld} = nalu_fdiv({name}.{fld}, {val});")
            elif stmt.op == "+=" and target_t == STR:
                self.emit(f"{name}.{fld}.push_str(&{self._emit_expr(stmt.value)});")
            else:
                self.emit(f"{name}.{fld} {stmt.op} {val};")
            return

        if isinstance(stmt, IndexAssignStmt):
            name = _ident(stmt.target)
            if len(stmt.indices) == 1:
                ref = f"{name}.at1_mut({self._emit_expr(stmt.indices[0])})"
            else:
                ref = f"{name}.at2_mut({self._emit_expr(stmt.indices[0])}, {self._emit_expr(stmt.indices[1])})"
            val = self._emit_expr(stmt.value, want_type=FLOAT)
            if stmt.op == "/=":
                rvar = self.fresh("el")
                self.emit(f"{{ let {rvar} = {ref}; *{rvar} = nalu_fdiv(*{rvar}, {val}); }}")
            else:
                self.emit(f"*({ref}) {stmt.op} {val};")
            return

        if isinstance(stmt, IfStmt):
            self.emit(f"if {self._emit_expr(stmt.cond)} {{")
            self.indent += 1
            for s in stmt.then_body:
                self._emit_stmt(s)
            self.indent -= 1
            if stmt.else_body:
                self.emit("} else {")
                self.indent += 1
                for s in stmt.else_body:
                    self._emit_stmt(s)
                self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, MatchStmt):
            subj_t = self.checked.type_of(stmt.subject)
            sv = self.fresh("match")
            self.emit("{")
            self.indent += 1
            self.emit(f"let {sv} = {self._emit_expr(stmt.subject, owned=True)};")
            for idx, arm in enumerate(stmt.arms):
                if arm.pattern is None:
                    self.emit("else {" if idx > 0 else "{")
                else:
                    pat = self._emit_pattern(arm.pattern, subj_t)
                    kw = "if" if idx == 0 else "else if"
                    self.emit(f"{kw} {sv} == {pat} {{")
                self.indent += 1
                for s in arm.body:
                    self._emit_stmt(s)
                self.indent -= 1
                self.emit("}")
            self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, AssertStmt):
            cond = self._emit_expr(stmt.cond)
            if stmt.message is not None:
                m = self._emit_expr(stmt.message)
                self.emit(f'if !({cond}) {{ eprintln!("NaluLang assertion failed (line {stmt.line}): {{}}", {m}); std::process::exit(1); }}')
            else:
                self.emit(f'if !({cond}) {{ eprintln!("NaluLang assertion failed (line {stmt.line})."); std::process::exit(1); }}')
            return

        if isinstance(stmt, ForStmt):
            var = _ident(stmt.var)
            start = self._emit_expr(stmt.start)
            end = self._emit_expr(stmt.end)
            self.emit(f"for {var} in ({start})..({end}) {{")
            self.indent += 1
            for s in stmt.body:
                self._emit_stmt(s)
            self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, WhileStmt):
            self.emit(f"while {self._emit_expr(stmt.cond)} {{")
            self.indent += 1
            for s in stmt.body:
                self._emit_stmt(s)
            self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, TrainStmt):
            steps_v = self.fresh("steps")
            lr_v = self.fresh("lr")
            self.emit("{")
            self.indent += 1
            self.emit(f"let {steps_v}: i64 = {self._emit_expr(stmt.steps)};")
            self.emit(f"let {lr_v}: f64 = {self._emit_expr(stmt.lr, want_type=FLOAT)};")
            self.emit(f"let lr: f64 = {lr_v};")
            self.emit(f"for step in 0..{steps_v} {{")
            self.indent += 1
            for s in stmt.body:
                self._emit_stmt(s)
            self.indent -= 1
            self.emit("}")
            self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, ReturnStmt):
            if stmt.value is None:
                self.emit("return;")
            else:
                fn_decl = self.current_fn_decl
                want = self.checked.fn_sigs[self.current_fn].return_type if self.current_fn in self.checked.fn_sigs else None
                val = self._emit_expr(stmt.value, want_type=want, owned=True)
                if fn_decl and fn_decl.ensures and want:
                    self.emit("{")
                    self.indent += 1
                    self.emit(f"let result: {self._rtype(want)} = {val};")
                    for ens in fn_decl.ensures:
                        self.emit(
                            f'if !({self._emit_expr(ens)}) {{ eprintln!("NaluLang contract error: postcondition failed in \'{fn_decl.name}\' (line {ens.line})."); std::process::exit(1); }}'
                        )
                    self.emit("return result;")
                    self.indent -= 1
                    self.emit("}")
                else:
                    self.emit(f"return {val};")
            return

        if isinstance(stmt, BreakStmt):
            self.emit("break;")
            return

        if isinstance(stmt, ContinueStmt):
            self.emit("continue;")
            return

        if isinstance(stmt, PrintStmt):
            if not stmt.args:
                self.emit('println!("");')
                return
            fmt_parts = ["{}" for _ in stmt.args]
            vals: list[str] = []
            for arg in stmt.args:
                at = self.checked.type_of(arg)
                ac = self._emit_expr(arg)
                if at == FLOAT:
                    vals.append(f"nalu_fmt_f64({ac})")
                elif at == TENSOR or at in self.checked.structs or at in self.checked.enums:
                    vals.append(f"({ac}).fmt_str()")
                else:
                    vals.append(ac)
            self.emit(f'println!("{ " ".join(fmt_parts) }", {", ".join(vals)});')
            return

        if isinstance(stmt, StoreSaveStmt):
            sn = self._emit_expr(stmt.store_name)
            k = self._emit_expr(stmt.key)
            v = self._emit_expr(stmt.value)
            self.emit(f"nalu_store_save(&{sn}, &{k}, &{v});")
            return

        if isinstance(stmt, ExprStmt):
            self.emit(f"{self._emit_expr(stmt.expr)};")
            return

    def _emit_index(self, name: str, indices: tuple[Expr, ...]) -> str:
        if len(indices) == 1:
            return f"({self._emit_expr(indices[0])}) as usize"
        r = self._emit_expr(indices[0])
        c = self._emit_expr(indices[1])
        return f"(({r}) as usize) * {name}.cols + (({c}) as usize)"

    def _emit_list_tensor(self, lst: ListLit) -> str:
        if isinstance(lst.items[0], ListLit):
            rows = len(lst.items)
            cols = len(lst.items[0].items)
            flat = [
                self._emit_expr(item, want_type=FLOAT)
                for row in lst.items
                if isinstance(row, ListLit)
                for item in row.items
            ]
        else:
            rows = 1
            cols = len(lst.items)
            flat = [self._emit_expr(item, want_type=FLOAT) for item in lst.items]
        return f"NaluTensor::from_vec({rows}, {cols}, vec![{', '.join(flat)}])"

    def _emit_expr(self, expr: Expr, *, want_type: str | None = None, owned: bool = False) -> str:
        t = self.checked.type_of(expr)
        code = self._emit_expr_raw(expr, owned=owned)
        if want_type == FLOAT and t == INT:
            return f"(({code}) as f64)"
        return code

    def _emit_expr_raw(self, expr: Expr, *, owned: bool = False) -> str:
        if isinstance(expr, IntLit):
            return f"{expr.value}_i64"
        if isinstance(expr, FloatLit):
            return _rs_float(expr.value)
        if isinstance(expr, BoolLit):
            return "true" if expr.value else "false"
        if isinstance(expr, StrLit):
            return f"String::from({_rs_str(expr.value)})"
        if isinstance(expr, ListLit):
            return self._emit_list_tensor(expr)
        if isinstance(expr, StructLit):
            st = self.checked.structs[expr.struct_name]
            by_name = dict(expr.fields)
            fparts = [f"{_ident(f.name)}: {self._emit_expr(by_name[f.name], want_type=f.type_name, owned=True)}" for f in st.fields]
            return f"{_ident(st.name)} {{ {', '.join(fparts)} }}"
        if isinstance(expr, EnumVariantExpr):
            return f"{_ident(expr.enum_name)}::{expr.variant}"
        if isinstance(expr, FieldExpr):
            if isinstance(expr.target, Var) and expr.target.name in self.checked.enums and self.checked.expr_types.get(id(expr)) == expr.target.name:
                return f"{_ident(expr.target.name)}::{expr.field}"
            t = self.checked.type_of(expr)
            code = f"({self._emit_expr(expr.target)}).{_ident(expr.field)}"
            if owned and (t in (STR, TENSOR) or t in self.checked.structs):
                return f"{code}.clone()"
            return code
        if isinstance(expr, MatchExpr):
            return self._emit_match_expr(expr)
        if isinstance(expr, Var):
            t = self.checked.type_of(expr)
            ident = _ident(expr.name)
            if owned and (t in (STR, TENSOR) or t in self.checked.structs):
                return f"{ident}.clone()"
            return ident

        if isinstance(expr, UnaryOp):
            ot = self.checked.type_of(expr.operand)
            inner = self._emit_expr(expr.operand)
            if expr.op == "not":
                return f"(!({inner}))"
            if ot == TENSOR:
                return f"nalu_t_scale(&{inner}, -1.0)"
            return f"(-({inner}))"

        if isinstance(expr, BinaryOp):
            lt = self.checked.type_of(expr.left)
            rt = self.checked.type_of(expr.right)
            op = expr.op
            if op == "and":
                return f"({self._emit_expr(expr.left)} && {self._emit_expr(expr.right)})"
            if op == "or":
                return f"({self._emit_expr(expr.left)} || {self._emit_expr(expr.right)})"
            if op == "+" and lt == STR and rt == STR:
                return f'format!("{{}}{{}}", {self._emit_expr(expr.left)}, {self._emit_expr(expr.right)})'
            if lt == TENSOR or rt == TENSOR:
                l = self._emit_expr(expr.left)
                r = self._emit_expr(expr.right)
                if lt == TENSOR and rt == TENSOR:
                    fn = {"+": "nalu_t_add", "-": "nalu_t_sub", "*": "nalu_t_mul"}[op]
                    return f"{fn}(&{l}, &{r})"
                if lt == TENSOR:
                    rf = self._emit_expr(expr.right, want_type=FLOAT)
                    if op == "*":
                        return f"nalu_t_scale(&{l}, {rf})"
                    if op == "/":
                        return f"nalu_t_scale(&{l}, nalu_fdiv(1.0, {rf}))"
                    if op == "+":
                        return f"nalu_t_shift(&{l}, {rf})"
                    if op == "-":
                        return f"nalu_t_shift(&{l}, -({rf}))"
                else:
                    lf = self._emit_expr(expr.left, want_type=FLOAT)
                    if op == "*":
                        return f"nalu_t_scale(&{r}, {lf})"
                    if op == "+":
                        return f"nalu_t_shift(&{r}, {lf})"
                    if op == "-":
                        return f"nalu_t_rsub({lf}, &{r})"
            if op == "/":
                l = self._emit_expr(expr.left, want_type=FLOAT)
                r = self._emit_expr(expr.right, want_type=FLOAT)
                return f"nalu_fdiv({l}, {r})"
            if op == "//":
                return f"nalu_idiv({self._emit_expr(expr.left)}, {self._emit_expr(expr.right)})"
            if op == "%":
                return f"nalu_imod({self._emit_expr(expr.left)}, {self._emit_expr(expr.right)})"
            if (lt == FLOAT or rt == FLOAT) and op in ("+", "-", "*", "==", "!=", "<", "<=", ">", ">="):
                l = self._emit_expr(expr.left, want_type=FLOAT)
                r = self._emit_expr(expr.right, want_type=FLOAT)
                return f"({l} {op} {r})"
            return f"({self._emit_expr(expr.left)} {op} {self._emit_expr(expr.right)})"

        if isinstance(expr, IndexExpr):
            tc = self._emit_expr(expr.target)
            if len(expr.indices) == 1:
                return f"({tc}).get1({self._emit_expr(expr.indices[0])})"
            return f"({tc}).get2({self._emit_expr(expr.indices[0])}, {self._emit_expr(expr.indices[1])})"

        if isinstance(expr, StoreFindExpr):
            sn = self._emit_expr(expr.store_name)
            q = self._emit_expr(expr.query)
            return f"nalu_store_find(&{sn}, &{q})"

        if isinstance(expr, Call):
            return self._emit_call(expr)

        raise AssertionError(f"Unhandled expr: {expr}")

    def _emit_pattern(self, pat: Expr, subj_t: str) -> str:
        if subj_t in self.checked.enums and isinstance(pat, Var) and pat.name in self.checked.enums[subj_t].variants:
            return f"{_ident(subj_t)}::{pat.name}"
        return self._emit_expr(pat)

    def _emit_match_expr(self, expr: MatchExpr) -> str:
        subj_t = self.checked.type_of(expr.subject)
        res_t = self.checked.type_of(expr)
        sv = self.fresh("m")
        subj = self._emit_expr(expr.subject, owned=True)
        last = expr.arms[-1]
        assert last.value_expr is not None
        acc = self._emit_expr(last.value_expr, want_type=res_t, owned=True)
        for arm in reversed(expr.arms[:-1]):
            assert arm.value_expr is not None
            val = self._emit_expr(arm.value_expr, want_type=res_t, owned=True)
            if arm.pattern is None:
                acc = val
            else:
                pat = self._emit_pattern(arm.pattern, subj_t)
                acc = f"if {sv} == {pat} {{ {val} }} else {{ {acc} }}"
        return f"{{ let {sv} = {subj}; {acc} }}"

    def _emit_call(self, call: Call) -> str:
        name = call.name
        args = call.args
        if name in ("zeros", "ones"):
            if len(args) == 1:
                return f"NaluTensor::{name}(1, {self._emit_expr(args[0])})"
            return f"NaluTensor::{name}({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name in ("vec", "matrix"):
            return self._emit_expr(args[0], owned=True)
        if name == "dot":
            return f"nalu_dot(&{self._emit_expr(args[0])}, &{self._emit_expr(args[1])})"
        if name == "matmul":
            return f"nalu_matmul(&{self._emit_expr(args[0])}, &{self._emit_expr(args[1])})"
        if name == "_nalu_matmul_relu":
            return f"nalu_matmul_relu(&{self._emit_expr(args[0])}, &{self._emit_expr(args[1])})"
        if name == "_nalu_matmul_sigmoid":
            return f"nalu_matmul_sigmoid(&{self._emit_expr(args[0])}, &{self._emit_expr(args[1])})"
        if name == "linear_relu":
            return f"nalu_linear_relu(&{self._emit_expr(args[0])}, &{self._emit_expr(args[1])}, &{self._emit_expr(args[2])})"
        if name == "softmax":
            return f"nalu_softmax(&{self._emit_expr(args[0])})"
        if name == "rmsnorm":
            return f"nalu_rmsnorm(&{self._emit_expr(args[0])})"
        if name == "quantize":
            return f"nalu_quantize(&{self._emit_expr(args[0])}, &{self._emit_expr(args[1])})"
        if name == "qmatmul":
            return f"nalu_qmatmul(&{self._emit_expr(args[0])}, &{self._emit_expr(args[1])})"
        if name == "relu":
            if self.checked.type_of(args[0]) == TENSOR:
                return f"nalu_relu_t(&{self._emit_expr(args[0])})"
            return f"nalu_relu_f64({self._emit_expr(args[0], want_type=FLOAT)})"
        if name == "sigmoid":
            if self.checked.type_of(args[0]) == TENSOR:
                return f"nalu_sigmoid_t(&{self._emit_expr(args[0])})"
            return f"nalu_sigmoid_f64({self._emit_expr(args[0], want_type=FLOAT)})"
        if name == "mse":
            if self.checked.type_of(args[0]) == TENSOR:
                return f"nalu_mse_t(&{self._emit_expr(args[0])}, &{self._emit_expr(args[1])})"
            return f"nalu_mse_f64({self._emit_expr(args[0], want_type=FLOAT)}, {self._emit_expr(args[1], want_type=FLOAT)})"
        if name in ("sum", "mean"):
            return f"nalu_{name}(&{self._emit_expr(args[0])})"
        if name == "len":
            if self.checked.type_of(args[0]) == STR:
                return f"(({self._emit_expr(args[0])}).len() as i64)"
            return f"(({self._emit_expr(args[0])}).data.len() as i64)"
        if name == "rows":
            return f"(({self._emit_expr(args[0])}).rows as i64)"
        if name == "cols":
            return f"(({self._emit_expr(args[0])}).cols as i64)"
        if name == "abs":
            return f"({self._emit_expr(args[0], want_type=FLOAT)}).abs()"
        if name == "sqrt":
            return f"({self._emit_expr(args[0], want_type=FLOAT)}).sqrt()"
        if name == "exp":
            return f"({self._emit_expr(args[0], want_type=FLOAT)}).exp()"
        if name == "log":
            return f"({self._emit_expr(args[0], want_type=FLOAT)}).ln()"
        if name in ("min", "max"):
            rt = self.checked.type_of(call)
            a = self._emit_expr(args[0], want_type=rt)
            b = self._emit_expr(args[1], want_type=rt)
            return f"({a}).{name}({b})"
        if name == "float":
            return self._emit_expr(args[0], want_type=FLOAT)
        if name == "int":
            return f"(({self._emit_expr(args[0])}) as i64)"

        sig = self.checked.fn_sigs[name]
        rendered = [
            self._emit_expr(arg, want_type=pt, owned=True)
            for arg, pt in zip(args, sig.param_types)
        ]
        return f"{_ident(name)}({', '.join(rendered)})"


def emit_rust(checked: CheckResult) -> str:
    """Emit clean, idiomatic Rust source from a checked AST."""
    return _RustEmitter(checked).generate()


def emit_cargo_toml(name: str = "nalu_app") -> str:
    """Emit a minimal zero-dependency Cargo.toml for a Rust target build."""
    safe = "".join(c if (c.isalnum() or c in "_-") else "_" for c in name) or "nalu_app"
    return (
        f'[package]\n'
        f'name = "{safe}"\n'
        f'version = "0.1.0"\n'
        f'edition = "2021"\n\n'
        f'[profile.release]\n'
        f'opt-level = 3\n'
    )
