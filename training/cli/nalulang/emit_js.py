"""Clean ES Module JavaScript (.mjs) and TypeScript (.ts) generator for NaluLang."""
from __future__ import annotations

import json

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

_JS_RESERVED = frozenset({
    "await", "case", "catch", "class", "const", "debugger", "default",
    "delete", "do", "enum", "export", "extends", "finally", "function",
    "import", "instanceof", "new", "null", "super", "switch", "this",
    "throw", "try", "typeof", "var", "void", "with", "yield", "main",
})


def _ident(name: str) -> str:
    return f"naluU_{name}" if name in _JS_RESERVED else name


def _js_str(text: str) -> str:
    return (
        json.dumps(text)
        .replace("\x7f", "\\u007f")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


_JS_PRINT_HELPERS = """
function naluDie(msg) {
  if (typeof process !== "undefined" && process.stderr) {
    process.stderr.write("NaluLang runtime error: " + msg + "\\n");
    process.exit(1);
  }
  throw new Error("NaluLang runtime error: " + msg);
}
function naluDiv(a, b) { if (b === 0) naluDie("cannot divide by zero."); return a / b; }
function naluIdiv(a, b) { if (b === 0) naluDie("cannot divide by zero."); return Math.trunc(a / b); }
function naluMod(a, b) { if (b === 0) naluDie("cannot divide by zero."); return a % b; }
function naluFmtFloat(v) {
  const clean = Object.is(v, -0) || v === 0 ? 0 : v;
  return clean.toFixed(6);
}
""".strip()

_TS_PRINT_HELPERS = """
function naluDie(msg: string): never {
  throw new Error("NaluLang runtime error: " + msg);
}
function naluDiv(a: number, b: number): number { if (b === 0) naluDie("cannot divide by zero."); return a / b; }
function naluIdiv(a: number, b: number): number { if (b === 0) naluDie("cannot divide by zero."); return Math.trunc(a / b); }
function naluMod(a: number, b: number): number { if (b === 0) naluDie("cannot divide by zero."); return a % b; }
function naluFmtFloat(v: number): string {
  const clean = Object.is(v, -0) || v === 0 ? 0 : v;
  return clean.toFixed(6);
}
""".strip()

_JS_TENSOR_RUNTIME = """
export class NaluTensor {
  constructor(rows, cols, data) {
    if (rows < 0 || cols < 0) naluDie("tensor dimensions cannot be negative (" + rows + "x" + cols + ").");
    this.rows = rows;
    this.cols = cols;
    this.size = rows * cols;
    this.data = data instanceof Float64Array ? data : new Float64Array(data);
  }
  get1(idx) {
    if (idx < 0 || idx >= this.size) naluDie("tensor index " + idx + " out of bounds (len " + this.size + ").");
    return this.data[idx];
  }
  get2(r, c) {
    if (r < 0 || r >= this.rows || c < 0 || c >= this.cols) {
      naluDie("tensor index [" + r + ", " + c + "] out of bounds (" + this.rows + "x" + this.cols + ").");
    }
    return this.data[r * this.cols + c];
  }
  set1(idx, op, val) {
    if (idx < 0 || idx >= this.size) naluDie("tensor index " + idx + " out of bounds (len " + this.size + ").");
    if (op === "=") this.data[idx] = val;
    else if (op === "+=") this.data[idx] += val;
    else if (op === "-=") this.data[idx] -= val;
    else if (op === "*=") this.data[idx] *= val;
    else if (op === "/=") this.data[idx] = naluDiv(this.data[idx], val);
  }
  set2(r, c, op, val) {
    if (r < 0 || r >= this.rows || c < 0 || c >= this.cols) {
      naluDie("tensor index [" + r + ", " + c + "] out of bounds (" + this.rows + "x" + this.cols + ").");
    }
    const idx = r * this.cols + c;
    if (op === "=") this.data[idx] = val;
    else if (op === "+=") this.data[idx] += val;
    else if (op === "-=") this.data[idx] -= val;
    else if (op === "*=") this.data[idx] *= val;
    else if (op === "/=") this.data[idx] = naluDiv(this.data[idx], val);
  }
  clone() {
    return new NaluTensor(this.rows, this.cols, new Float64Array(this.data));
  }
  format() {
    if (this.rows <= 1) {
      const items = [];
      for (let i = 0; i < this.size; i++) items.push(naluFmtFloat(this.data[i]));
      return "[" + items.join(", ") + "]";
    }
    const rows = [];
    for (let r = 0; r < this.rows; r++) {
      const items = [];
      for (let c = 0; c < this.cols; c++) items.push(naluFmtFloat(this.data[r * this.cols + c]));
      rows.push("[" + items.join(", ") + "]");
    }
    return "[" + rows.join(", ") + "]";
  }
}

function naluZeros(rows, cols) {
  if (rows < 0 || cols < 0) naluDie("tensor dimensions cannot be negative (" + rows + "x" + cols + ").");
  return new NaluTensor(rows, cols, new Float64Array(rows * cols));
}

function naluOnes(rows, cols) {
  if (rows < 0 || cols < 0) naluDie("tensor dimensions cannot be negative (" + rows + "x" + cols + ").");
  const data = new Float64Array(rows * cols);
  data.fill(1.0);
  return new NaluTensor(rows, cols, data);
}

function naluDot(a, b) {
  if (a.size !== b.size) naluDie("dot tensor length mismatch (" + a.size + " vs " + b.size + ").");
  const n = a.size;
  let acc = 0.0;
  for (let i = 0; i < n; i++) acc += a.data[i] * b.data[i];
  return acc;
}

function naluMatmul(a, b) {
  if (b.rows === 1 && b.cols === a.cols) {
    const out = new Float64Array(a.rows);
    for (let i = 0; i < a.rows; i++) {
      let acc = 0.0;
      const off = i * a.cols;
      for (let k = 0; k < a.cols; k++) acc += a.data[off + k] * b.data[k];
      out[i] = acc;
    }
    return new NaluTensor(1, a.rows, out);
  }
  if (a.cols !== b.rows) {
    naluDie("matmul shape mismatch (" + a.rows + "x" + a.cols + " cannot multiply " + b.rows + "x" + b.cols + ").");
  }
  const out = new Float64Array(a.rows * b.cols);
  for (let i = 0; i < a.rows; i++) {
    const aOff = i * a.cols;
    const cOff = i * b.cols;
    for (let k = 0; k < a.cols; k++) {
      const aik = a.data[aOff + k];
      const bOff = k * b.cols;
      for (let j = 0; j < b.cols; j++) out[cOff + j] += aik * b.data[bOff + j];
    }
  }
  return new NaluTensor(a.rows, b.cols, out);
}

function naluReluT(a) {
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = a.data[i] > 0.0 ? a.data[i] : 0.0;
  return new NaluTensor(a.rows, a.cols, out);
}

function naluSigmoidT(a) {
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = 1.0 / (1.0 + Math.exp(-a.data[i]));
  return new NaluTensor(a.rows, a.cols, out);
}

function naluMseT(a, b) {
  if (a.size !== b.size) naluDie("mse tensor length mismatch (" + a.size + " vs " + b.size + ").");
  const n = a.size;
  if (n === 0) return 0.0;
  let acc = 0.0;
  for (let i = 0; i < n; i++) {
    const d = a.data[i] - b.data[i];
    acc += d * d;
  }
  return acc / n;
}

function naluSum(a) {
  let acc = 0.0;
  for (let i = 0; i < a.size; i++) acc += a.data[i];
  return acc;
}

function naluMean(a) {
  return a.size > 0 ? naluSum(a) / a.size : 0.0;
}

function naluTAdd(a, b) {
  if (a.rows !== b.rows || a.cols !== b.cols) naluDie("tensor shape mismatch (" + a.rows + "x" + a.cols + " vs " + b.rows + "x" + b.cols + ").");
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = a.data[i] + b.data[i];
  return new NaluTensor(a.rows, a.cols, out);
}

function naluTSub(a, b) {
  if (a.rows !== b.rows || a.cols !== b.cols) naluDie("tensor shape mismatch (" + a.rows + "x" + a.cols + " vs " + b.rows + "x" + b.cols + ").");
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = a.data[i] - b.data[i];
  return new NaluTensor(a.rows, a.cols, out);
}

function naluTMul(a, b) {
  if (a.rows !== b.rows || a.cols !== b.cols) naluDie("tensor shape mismatch (" + a.rows + "x" + a.cols + " vs " + b.rows + "x" + b.cols + ").");
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = a.data[i] * b.data[i];
  return new NaluTensor(a.rows, a.cols, out);
}

function naluTScale(a, s) {
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = a.data[i] * s;
  return new NaluTensor(a.rows, a.cols, out);
}

function naluTShift(a, s) {
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = a.data[i] + s;
  return new NaluTensor(a.rows, a.cols, out);
}

function naluTRSub(s, a) {
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = s - a.data[i];
  return new NaluTensor(a.rows, a.cols, out);
}

function naluMatmulRelu(a, b) {
  const out = naluMatmul(a, b);
  for (let i = 0; i < out.size; i++) if (out.data[i] < 0.0) out.data[i] = 0.0;
  return out;
}

function naluMatmulSigmoid(a, b) {
  const out = naluMatmul(a, b);
  for (let i = 0; i < out.size; i++) out.data[i] = 1.0 / (1.0 + Math.exp(-out.data[i]));
  return out;
}

function naluLinearRelu(x, w, bias) {
  const out = naluMatmul(x, w);
  if (bias.size === out.cols) {
    for (let r = 0; r < out.rows; r++) {
      const off = r * out.cols;
      for (let c = 0; c < out.cols; c++) {
        const v = out.data[off + c] + bias.data[c];
        out.data[off + c] = v > 0.0 ? v : 0.0;
      }
    }
  } else if (bias.rows === out.rows && bias.cols === out.cols) {
    for (let i = 0; i < out.size; i++) {
      const v = out.data[i] + bias.data[i];
      out.data[i] = v > 0.0 ? v : 0.0;
    }
  } else {
    naluDie("linear_relu bias shape mismatch (output " + out.rows + "x" + out.cols + ", bias " + bias.rows + "x" + bias.cols + ").");
  }
  return out;
}

function naluSoftmax(a) {
  const out = new Float64Array(a.size);
  for (let r = 0; r < a.rows; r++) {
    const off = r * a.cols;
    let mx = a.data[off];
    for (let c = 1; c < a.cols; c++) if (a.data[off + c] > mx) mx = a.data[off + c];
    let sum = 0.0;
    for (let c = 0; c < a.cols; c++) {
      const e = Math.exp(a.data[off + c] - mx);
      out[off + c] = e;
      sum += e;
    }
    const inv = sum > 0.0 ? 1.0 / sum : 0.0;
    for (let c = 0; c < a.cols; c++) out[off + c] *= inv;
  }
  return new NaluTensor(a.rows, a.cols, out);
}

function naluRmsnorm(a) {
  const out = new Float64Array(a.size);
  for (let r = 0; r < a.rows; r++) {
    const off = r * a.cols;
    let ss = 0.0;
    for (let c = 0; c < a.cols; c++) ss += a.data[off + c] * a.data[off + c];
    const inv = 1.0 / Math.sqrt((a.cols > 0 ? ss / a.cols : 0.0) + 1e-6);
    for (let c = 0; c < a.cols; c++) out[off + c] = a.data[off + c] * inv;
  }
  return new NaluTensor(a.rows, a.cols, out);
}

function naluQuantize(w, mode) {
  if (mode !== "ternary" && mode !== "q4") naluDie("unknown quantize mode '" + mode + "' (expected 'ternary' or 'q4').");
  const out = new Float64Array(w.size);
  if (mode === "q4") {
    const nblk = Math.ceil(w.size / 32);
    for (let b = 0; b < nblk; b++) {
      const s = b * 32;
      const e = Math.min(s + 32, w.size);
      let mx = 0.0;
      for (let i = s; i < e; i++) mx = Math.max(mx, Math.abs(w.data[i]));
      const sc = mx > 1e-12 ? mx / 7.0 : 1.0;
      for (let i = s; i < e; i++) {
        const raw = w.data[i] / sc;
        const r = raw >= 0 ? Math.floor(raw + 0.5) : -Math.floor(-raw + 0.5);
        const q = Math.max(-8, Math.min(7, r));
        out[i] = q * sc;
      }
    }
    return new NaluTensor(w.rows, w.cols, out);
  }
  let absSum = 0.0;
  for (let i = 0; i < w.size; i++) absSum += Math.abs(w.data[i]);
  const sc = w.size > 0 && absSum > 1e-12 ? absSum / w.size : 1.0;
  for (let i = 0; i < w.size; i++) {
    const r = w.data[i] / sc;
    const q = r >= 0.5 ? 1.0 : (r <= -0.5 ? -1.0 : 0.0);
    out[i] = q * sc;
  }
  return new NaluTensor(w.rows, w.cols, out);
}

function naluQmatmul(x, qw) {
  if (x.rows === 1 && x.cols === qw.cols && x.cols !== qw.rows) {
    const out = new Float64Array(qw.rows);
    for (let o = 0; o < qw.rows; o++) {
      let acc = 0.0;
      const off = o * x.cols;
      for (let k = 0; k < x.cols; k++) acc += x.data[k] * qw.data[off + k];
      out[o] = acc;
    }
    return new NaluTensor(1, qw.rows, out);
  }
  if (x.cols !== qw.rows) {
    naluDie("qmatmul shape mismatch (" + x.rows + "x" + x.cols + " cannot multiply " + qw.rows + "x" + qw.cols + ").");
  }
  return naluMatmul(x, qw);
}
""".strip()

_TS_TENSOR_RUNTIME = """
export class NaluTensor {
  rows: number;
  cols: number;
  size: number;
  data: Float64Array;

  constructor(rows: number, cols: number, data: Float64Array | number[]) {
    if (rows < 0 || cols < 0) naluDie("tensor dimensions cannot be negative (" + rows + "x" + cols + ").");
    this.rows = rows;
    this.cols = cols;
    this.size = rows * cols;
    this.data = data instanceof Float64Array ? data : new Float64Array(data);
  }
  get1(idx: number): number {
    if (idx < 0 || idx >= this.size) naluDie("tensor index " + idx + " out of bounds (len " + this.size + ").");
    return this.data[idx];
  }
  get2(r: number, c: number): number {
    if (r < 0 || r >= this.rows || c < 0 || c >= this.cols) {
      naluDie("tensor index [" + r + ", " + c + "] out of bounds (" + this.rows + "x" + this.cols + ").");
    }
    return this.data[r * this.cols + c];
  }
  set1(idx: number, op: string, val: number): void {
    if (idx < 0 || idx >= this.size) naluDie("tensor index " + idx + " out of bounds (len " + this.size + ").");
    if (op === "=") this.data[idx] = val;
    else if (op === "+=") this.data[idx] += val;
    else if (op === "-=") this.data[idx] -= val;
    else if (op === "*=") this.data[idx] *= val;
    else if (op === "/=") this.data[idx] = naluDiv(this.data[idx], val);
  }
  set2(r: number, c: number, op: string, val: number): void {
    if (r < 0 || r >= this.rows || c < 0 || c >= this.cols) {
      naluDie("tensor index [" + r + ", " + c + "] out of bounds (" + this.rows + "x" + this.cols + ").");
    }
    const idx = r * this.cols + c;
    if (op === "=") this.data[idx] = val;
    else if (op === "+=") this.data[idx] += val;
    else if (op === "-=") this.data[idx] -= val;
    else if (op === "*=") this.data[idx] *= val;
    else if (op === "/=") this.data[idx] = naluDiv(this.data[idx], val);
  }
  clone(): NaluTensor {
    return new NaluTensor(this.rows, this.cols, new Float64Array(this.data));
  }
  format(): string {
    if (this.rows <= 1) {
      const items: string[] = [];
      for (let i = 0; i < this.size; i++) items.push(naluFmtFloat(this.data[i]));
      return "[" + items.join(", ") + "]";
    }
    const rows: string[] = [];
    for (let r = 0; r < this.rows; r++) {
      const items: string[] = [];
      for (let c = 0; c < this.cols; c++) items.push(naluFmtFloat(this.data[r * this.cols + c]));
      rows.push("[" + items.join(", ") + "]");
    }
    return "[" + rows.join(", ") + "]";
  }
}

function naluZeros(rows: number, cols: number): NaluTensor {
  if (rows < 0 || cols < 0) naluDie("tensor dimensions cannot be negative (" + rows + "x" + cols + ").");
  return new NaluTensor(rows, cols, new Float64Array(rows * cols));
}

function naluOnes(rows: number, cols: number): NaluTensor {
  if (rows < 0 || cols < 0) naluDie("tensor dimensions cannot be negative (" + rows + "x" + cols + ").");
  const data = new Float64Array(rows * cols);
  data.fill(1.0);
  return new NaluTensor(rows, cols, data);
}

function naluDot(a: NaluTensor, b: NaluTensor): number {
  if (a.size !== b.size) naluDie("dot tensor length mismatch (" + a.size + " vs " + b.size + ").");
  const n = a.size;
  let acc = 0.0;
  for (let i = 0; i < n; i++) acc += a.data[i] * b.data[i];
  return acc;
}

function naluMatmul(a: NaluTensor, b: NaluTensor): NaluTensor {
  if (b.rows === 1 && b.cols === a.cols) {
    const out = new Float64Array(a.rows);
    for (let i = 0; i < a.rows; i++) {
      let acc = 0.0;
      const off = i * a.cols;
      for (let k = 0; k < a.cols; k++) acc += a.data[off + k] * b.data[k];
      out[i] = acc;
    }
    return new NaluTensor(1, a.rows, out);
  }
  if (a.cols !== b.rows) {
    naluDie("matmul shape mismatch (" + a.rows + "x" + a.cols + " cannot multiply " + b.rows + "x" + b.cols + ").");
  }
  const out = new Float64Array(a.rows * b.cols);
  for (let i = 0; i < a.rows; i++) {
    const aOff = i * a.cols;
    const cOff = i * b.cols;
    for (let k = 0; k < a.cols; k++) {
      const aik = a.data[aOff + k];
      const bOff = k * b.cols;
      for (let j = 0; j < b.cols; j++) out[cOff + j] += aik * b.data[bOff + j];
    }
  }
  return new NaluTensor(a.rows, b.cols, out);
}

function naluReluT(a: NaluTensor): NaluTensor {
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = a.data[i] > 0.0 ? a.data[i] : 0.0;
  return new NaluTensor(a.rows, a.cols, out);
}

function naluSigmoidT(a: NaluTensor): NaluTensor {
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = 1.0 / (1.0 + Math.exp(-a.data[i]));
  return new NaluTensor(a.rows, a.cols, out);
}

function naluMseT(a: NaluTensor, b: NaluTensor): number {
  if (a.size !== b.size) naluDie("mse tensor length mismatch (" + a.size + " vs " + b.size + ").");
  const n = a.size;
  if (n === 0) return 0.0;
  let acc = 0.0;
  for (let i = 0; i < n; i++) {
    const d = a.data[i] - b.data[i];
    acc += d * d;
  }
  return acc / n;
}

function naluSum(a: NaluTensor): number {
  let acc = 0.0;
  for (let i = 0; i < a.size; i++) acc += a.data[i];
  return acc;
}

function naluMean(a: NaluTensor): number {
  return a.size > 0 ? naluSum(a) / a.size : 0.0;
}

function naluTAdd(a: NaluTensor, b: NaluTensor): NaluTensor {
  if (a.rows !== b.rows || a.cols !== b.cols) naluDie("tensor shape mismatch (" + a.rows + "x" + a.cols + " vs " + b.rows + "x" + b.cols + ").");
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = a.data[i] + b.data[i];
  return new NaluTensor(a.rows, a.cols, out);
}

function naluTSub(a: NaluTensor, b: NaluTensor): NaluTensor {
  if (a.rows !== b.rows || a.cols !== b.cols) naluDie("tensor shape mismatch (" + a.rows + "x" + a.cols + " vs " + b.rows + "x" + b.cols + ").");
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = a.data[i] - b.data[i];
  return new NaluTensor(a.rows, a.cols, out);
}

function naluTMul(a: NaluTensor, b: NaluTensor): NaluTensor {
  if (a.rows !== b.rows || a.cols !== b.cols) naluDie("tensor shape mismatch (" + a.rows + "x" + a.cols + " vs " + b.rows + "x" + b.cols + ").");
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = a.data[i] * b.data[i];
  return new NaluTensor(a.rows, a.cols, out);
}

function naluTScale(a: NaluTensor, s: number): NaluTensor {
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = a.data[i] * s;
  return new NaluTensor(a.rows, a.cols, out);
}

function naluTShift(a: NaluTensor, s: number): NaluTensor {
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = a.data[i] + s;
  return new NaluTensor(a.rows, a.cols, out);
}

function naluTRSub(s: number, a: NaluTensor): NaluTensor {
  const out = new Float64Array(a.size);
  for (let i = 0; i < a.size; i++) out[i] = s - a.data[i];
  return new NaluTensor(a.rows, a.cols, out);
}

function naluMatmulRelu(a: NaluTensor, b: NaluTensor): NaluTensor {
  const out = naluMatmul(a, b);
  for (let i = 0; i < out.size; i++) if (out.data[i] < 0.0) out.data[i] = 0.0;
  return out;
}

function naluMatmulSigmoid(a: NaluTensor, b: NaluTensor): NaluTensor {
  const out = naluMatmul(a, b);
  for (let i = 0; i < out.size; i++) out.data[i] = 1.0 / (1.0 + Math.exp(-out.data[i]));
  return out;
}

function naluLinearRelu(x: NaluTensor, w: NaluTensor, bias: NaluTensor): NaluTensor {
  const out = naluMatmul(x, w);
  if (bias.size === out.cols) {
    for (let r = 0; r < out.rows; r++) {
      const off = r * out.cols;
      for (let c = 0; c < out.cols; c++) {
        const v = out.data[off + c] + bias.data[c];
        out.data[off + c] = v > 0.0 ? v : 0.0;
      }
    }
  } else if (bias.rows === out.rows && bias.cols === out.cols) {
    for (let i = 0; i < out.size; i++) {
      const v = out.data[i] + bias.data[i];
      out.data[i] = v > 0.0 ? v : 0.0;
    }
  } else {
    naluDie("linear_relu bias shape mismatch (output " + out.rows + "x" + out.cols + ", bias " + bias.rows + "x" + bias.cols + ").");
  }
  return out;
}

function naluSoftmax(a: NaluTensor): NaluTensor {
  const out = new Float64Array(a.size);
  for (let r = 0; r < a.rows; r++) {
    const off = r * a.cols;
    let mx = a.data[off];
    for (let c = 1; c < a.cols; c++) if (a.data[off + c] > mx) mx = a.data[off + c];
    let sum = 0.0;
    for (let c = 0; c < a.cols; c++) {
      const e = Math.exp(a.data[off + c] - mx);
      out[off + c] = e;
      sum += e;
    }
    const inv = sum > 0.0 ? 1.0 / sum : 0.0;
    for (let c = 0; c < a.cols; c++) out[off + c] *= inv;
  }
  return new NaluTensor(a.rows, a.cols, out);
}

function naluRmsnorm(a: NaluTensor): NaluTensor {
  const out = new Float64Array(a.size);
  for (let r = 0; r < a.rows; r++) {
    const off = r * a.cols;
    let ss = 0.0;
    for (let c = 0; c < a.cols; c++) ss += a.data[off + c] * a.data[off + c];
    const inv = 1.0 / Math.sqrt((a.cols > 0 ? ss / a.cols : 0.0) + 1e-6);
    for (let c = 0; c < a.cols; c++) out[off + c] = a.data[off + c] * inv;
  }
  return new NaluTensor(a.rows, a.cols, out);
}

function naluQuantize(w: NaluTensor, mode: string): NaluTensor {
  if (mode !== "ternary" && mode !== "q4") naluDie("unknown quantize mode '" + mode + "' (expected 'ternary' or 'q4').");
  const out = new Float64Array(w.size);
  if (mode === "q4") {
    const nblk = Math.ceil(w.size / 32);
    for (let b = 0; b < nblk; b++) {
      const s = b * 32;
      const e = Math.min(s + 32, w.size);
      let mx = 0.0;
      for (let i = s; i < e; i++) mx = Math.max(mx, Math.abs(w.data[i]));
      const sc = mx > 1e-12 ? mx / 7.0 : 1.0;
      for (let i = s; i < e; i++) {
        const raw = w.data[i] / sc;
        const r = raw >= 0 ? Math.floor(raw + 0.5) : -Math.floor(-raw + 0.5);
        const q = Math.max(-8, Math.min(7, r));
        out[i] = q * sc;
      }
    }
    return new NaluTensor(w.rows, w.cols, out);
  }
  let absSum = 0.0;
  for (let i = 0; i < w.size; i++) absSum += Math.abs(w.data[i]);
  const sc = w.size > 0 && absSum > 1e-12 ? absSum / w.size : 1.0;
  for (let i = 0; i < w.size; i++) {
    const r = w.data[i] / sc;
    const q = r >= 0.5 ? 1.0 : (r <= -0.5 ? -1.0 : 0.0);
    out[i] = q * sc;
  }
  return new NaluTensor(w.rows, w.cols, out);
}

function naluQmatmul(x: NaluTensor, qw: NaluTensor): NaluTensor {
  if (x.rows === 1 && x.cols === qw.cols && x.cols !== qw.rows) {
    const out = new Float64Array(qw.rows);
    for (let o = 0; o < qw.rows; o++) {
      let acc = 0.0;
      const off = o * x.cols;
      for (let k = 0; k < x.cols; k++) acc += x.data[k] * qw.data[off + k];
      out[o] = acc;
    }
    return new NaluTensor(1, qw.rows, out);
  }
  if (x.cols !== qw.rows) {
    naluDie("qmatmul shape mismatch (" + x.rows + "x" + x.cols + " cannot multiply " + qw.rows + "x" + qw.cols + ").");
  }
  return naluMatmul(x, qw);
}
""".strip()

# Works in Node.js (persists locally to NALU_STORE_DIR/.nalu_store) AND in browsers/edge workers (in-memory fallback).
_JS_STORE_RUNTIME = """
const _naluMemStores = new Map();
let _naluFs = null;
let _naluPath = null;
if (typeof process !== "undefined" && process.versions && process.versions.node) {
  try {
    _naluFs = await import("node:fs");
    _naluPath = await import("node:path");
  } catch {
    _naluFs = null;
  }
}

function _naluStoreFile(name) {
  const dir = (typeof process !== "undefined" && process.env && process.env.NALU_STORE_DIR) || ".nalu_store";
  const safe = name.replace(/[^a-zA-Z0-9_-]/g, "_") || "db";
  return { dir, file: _naluPath ? _naluPath.join(dir, safe + ".json") : safe + ".json" };
}

function _naluReadStore(name) {
  if (_naluFs) {
    const { file } = _naluStoreFile(name);
    if (_naluFs.existsSync(file)) {
      try {
        return JSON.parse(_naluFs.readFileSync(file, "utf8"));
      } catch {
        return {};
      }
    }
    return {};
  }
  return _naluMemStores.get(name) || {};
}

export function naluStoreSave(name, key, val) {
  const data = _naluReadStore(name);
  data[key] = val;
  if (_naluFs) {
    const { dir, file } = _naluStoreFile(name);
    _naluFs.mkdirSync(dir, { recursive: true });
    _naluFs.writeFileSync(file, JSON.stringify(data, null, 2), "utf8");
  } else {
    _naluMemStores.set(name, data);
  }
}

export function naluStoreFind(name, query) {
  const data = _naluReadStore(name);
  const ql = query.toLowerCase();
  const tokens = ql.split(/[^a-z0-9]+/).filter((t) => t.length >= 2);
  let best = "";
  let bestScore = 0;
  for (const [k, v] of Object.entries(data)) {
    const kl = k.toLowerCase();
    const vl = String(v).toLowerCase();
    let sc = 0;
    if (kl === ql) sc += 1000;
    if (ql && (kl.includes(ql) || vl.includes(ql))) sc += 100;
    for (const tok of tokens) {
      if (kl.includes(tok)) sc += 15;
      else if (vl.includes(tok)) sc += 10;
    }
    if (sc > bestScore) {
      bestScore = sc;
      best = String(v);
    }
  }
  return best;
}
""".strip()

_TS_STORE_RUNTIME = """
const _naluMemStores: Map<string, Record<string, string>> = new Map();

export function naluStoreSave(name: string, key: string, val: string): void {
  const data = _naluMemStores.get(name) ?? {};
  data[key] = val;
  _naluMemStores.set(name, data);
}

export function naluStoreFind(name: string, query: string): string {
  const data = _naluMemStores.get(name) ?? {};
  const ql = query.toLowerCase();
  const tokens = ql.split(/[^a-z0-9]+/).filter((t) => t.length >= 2);
  let best = "";
  let bestScore = 0;
  for (const [k, v] of Object.entries(data)) {
    const kl = k.toLowerCase();
    const vl = v.toLowerCase();
    let sc = 0;
    if (kl === ql) sc += 1000;
    if (ql && (kl.includes(ql) || vl.includes(ql))) sc += 100;
    for (const tok of tokens) {
      if (kl.includes(tok)) sc += 15;
      else if (vl.includes(tok)) sc += 10;
    }
    if (sc > bestScore) {
      bestScore = sc;
      best = v;
    }
  }
  return best;
}
""".strip()


class _JSEmitter:
    def __init__(self, checked: CheckResult, *, typescript: bool, auto_run: bool) -> None:
        self.checked = checked
        self.ts = typescript
        self.auto_run = auto_run
        self.lines: list[str] = []
        self.indent = 0
        self.tmp_id = 0
        self.current_fn_decl: FnDecl | None = None

    def _tstype(self, t: str) -> str:
        base = {INT: "number", FLOAT: "number", BOOL: "boolean", STR: "string", TENSOR: "NaluTensor", VOID: "void"}
        return base.get(t, _ident(t))

    def emit(self, text: str = "") -> None:
        pad = "  " * self.indent if text else ""
        self.lines.append(f"{pad}{text}")

    def fresh(self, prefix: str) -> str:
        self.tmp_id += 1
        return f"_nalu_{prefix}_{self.tmp_id}"

    def generate(self) -> str:
        label = "TypeScript" if self.ts else "JavaScript ESM"
        self.emit(f"// Generated by NaluLang ({label})")
        self.emit("")
        self.lines.append(_TS_PRINT_HELPERS if self.ts else _JS_PRINT_HELPERS)
        if self.ts:
            self.emit("function naluReluF64(x: number): number { return x > 0.0 ? x : 0.0; }")
            self.emit("function naluSigmoidF64(x: number): number { return 1.0 / (1.0 + Math.exp(-x)); }")
            self.emit("function naluMseF64(a: number, b: number): number { const d = a - b; return d * d; }")
        else:
            self.emit("function naluReluF64(x) { return x > 0.0 ? x : 0.0; }")
            self.emit("function naluSigmoidF64(x) { return 1.0 / (1.0 + Math.exp(-x)); }")
            self.emit("function naluMseF64(a, b) { const d = a - b; return d * d; }")
        self.emit("")
        if self.checked.uses_tensor:
            self.lines.append(_TS_TENSOR_RUNTIME if self.ts else _JS_TENSOR_RUNTIME)
            self.emit("")
        if self.checked.uses_store:
            self.lines.append(_TS_STORE_RUNTIME if self.ts else _JS_STORE_RUNTIME)
            self.emit("")

        self._emit_user_types()

        for fn in self.checked.program.functions:
            self._emit_fn(fn)
            self.emit("")

        self.current_fn_decl = None
        if self.ts:
            self.emit("export function run(sink: (line: string) => void = console.log): void {")
        else:
            self.emit("export function run(sink = console.log) {")
        self.indent += 1
        if self.checked.program.body:
            for s in self.checked.program.body:
                self._emit_stmt(s, in_run=True)
        elif "main" in self.checked.fn_sigs:
            self.emit(f"{_ident('main')}();")
        self.indent -= 1
        self.emit("}")
        if self.auto_run:
            self.emit("")
            self.emit("run();")
        return "\n".join(self.lines) + "\n"

    def _fmt_js_val(self, code: str, t: str) -> str:
        if t == FLOAT:
            return f"naluFmtFloat({code})"
        if t == TENSOR:
            return f"({code}).format()"
        if t == BOOL:
            return f'(({code}) ? "true" : "false")'
        if t in self.checked.structs:
            return f"naluFmt_{_ident(t)}({code})"
        return f"String({code})"

    def _emit_user_types(self) -> None:
        for en in self.checked.program.enums:
            ename = _ident(en.name)
            members = ", ".join(f"{v}: {_js_str(v)}" for v in en.variants)
            if self.ts:
                self.emit(f"export const {ename} = {{ {members} }} as const;")
                self.emit(f"export type {ename} = (typeof {ename})[keyof typeof {ename}];")
            else:
                self.emit(f"export const {ename} = Object.freeze({{ {members} }});")
            self.emit("")
        for st in self.checked.program.structs:
            sname = _ident(st.name)
            if self.ts:
                self.emit(f"export interface {sname} {{")
                for f in st.fields:
                    self.emit(f"  {_ident(f.name)}: {self._tstype(f.type_name)};")
                self.emit("}")
                sig = f"function naluFmt_{sname}(v: {sname}): string {{"
            else:
                sig = f"function naluFmt_{sname}(v) {{"
            self.emit(sig)
            parts = " + \", \" + ".join(
                f'{_js_str(f.name + ": ")} + {self._fmt_js_val("v." + _ident(f.name), f.type_name)}'
                for f in st.fields
            )
            self.emit(f'  return "{st.name} {{ " + {parts} + " }}";')
            self.emit("}")
            self.emit("")

    def _emit_fn(self, fn: FnDecl) -> None:
        self.current_fn_decl = fn
        sig = self.checked.fn_sigs[fn.name]
        if self.ts:
            params = ", ".join(f"{_ident(p.name)}: {self._tstype(p.type_name)}" for p in fn.params)
            ret = f": {self._tstype(sig.return_type)}"
        else:
            params = ", ".join(_ident(p.name) for p in fn.params)
            ret = ""
        self.emit(f"export function {_ident(fn.name)}({params}){ret} {{")
        self.indent += 1
        for req in fn.requires:
            self.emit(f'if (!({self._emit_expr(req)})) naluDie("contract error: precondition failed in \'{fn.name}\' (line {req.line}).");')
        for s in fn.body:
            self._emit_stmt(s, in_run=False)
        self.indent -= 1
        self.emit("}")
        self.current_fn_decl = None

    def _emit_stmt(self, stmt: Stmt, *, in_run: bool) -> None:
        if isinstance(stmt, LetStmt):
            t = self.checked.let_types[id(stmt)]
            val = self._emit_expr(stmt.value)
            if t == TENSOR and isinstance(stmt.value, Var):
                val = f"{val}.clone()"
            elif t in self.checked.structs and isinstance(stmt.value, Var):
                val = f"{{ ...{val} }}"
            ann = f": {self._tstype(t)}" if self.ts else ""
            self.emit(f"let {_ident(stmt.name)}{ann} = {val};")
            return

        if isinstance(stmt, AssignStmt):
            name = _ident(stmt.name)
            target_t = self.checked.assign_types.get(id(stmt))
            vt = self.checked.type_of(stmt.value)
            val = self._emit_expr(stmt.value)
            if stmt.op == "=":
                if target_t == TENSOR and isinstance(stmt.value, Var):
                    val = f"{val}.clone()"
                self.emit(f"{name} = {val};")
                return
            if target_t == TENSOR:
                if vt == TENSOR:
                    op_fn = {"+=": "naluTAdd", "-=": "naluTSub", "*=": "naluTMul"}[stmt.op]
                    self.emit(f"{name} = {op_fn}({name}, {val});")
                else:
                    if stmt.op == "*=":
                        self.emit(f"{name} = naluTScale({name}, {val});")
                    elif stmt.op == "+=":
                        self.emit(f"{name} = naluTShift({name}, {val});")
                    elif stmt.op == "-=":
                        self.emit(f"{name} = naluTShift({name}, -({val}));")
                return
            if stmt.op == "/=":
                self.emit(f"{name} = naluDiv({name}, {val});")
            else:
                self.emit(f"{name} {stmt.op} {val};")
            return

        if isinstance(stmt, FieldAssignStmt):
            name = _ident(stmt.target)
            fld = _ident(stmt.field)
            val = self._emit_expr(stmt.value)
            if stmt.op == "/=":
                self.emit(f"{name}.{fld} = naluDiv({name}.{fld}, {val});")
            else:
                self.emit(f"{name}.{fld} {stmt.op} {val};")
            return

        if isinstance(stmt, IndexAssignStmt):
            name = _ident(stmt.target)
            op_s = _js_str(stmt.op)
            val = self._emit_expr(stmt.value)
            if len(stmt.indices) == 1:
                self.emit(f"{name}.set1({self._emit_expr(stmt.indices[0])}, {op_s}, {val});")
            else:
                self.emit(f"{name}.set2({self._emit_expr(stmt.indices[0])}, {self._emit_expr(stmt.indices[1])}, {op_s}, {val});")
            return

        if isinstance(stmt, IfStmt):
            self.emit(f"if ({self._emit_expr(stmt.cond)}) {{")
            self.indent += 1
            for s in stmt.then_body:
                self._emit_stmt(s, in_run=in_run)
            self.indent -= 1
            if stmt.else_body:
                self.emit("} else {")
                self.indent += 1
                for s in stmt.else_body:
                    self._emit_stmt(s, in_run=in_run)
                self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, MatchStmt):
            subj_t = self.checked.type_of(stmt.subject)
            sv = self.fresh("match")
            self.emit("{")
            self.indent += 1
            self.emit(f"const {sv} = {self._emit_expr(stmt.subject)};")
            for idx, arm in enumerate(stmt.arms):
                if arm.pattern is None:
                    self.emit("else {" if idx > 0 else "{")
                else:
                    pat = self._emit_pattern(arm.pattern, subj_t)
                    kw = "if" if idx == 0 else "else if"
                    self.emit(f"{kw} ({sv} === {pat}) {{")
                self.indent += 1
                for s in arm.body:
                    self._emit_stmt(s, in_run=in_run)
                self.indent -= 1
                self.emit("}")
            self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, AssertStmt):
            cond = self._emit_expr(stmt.cond)
            if stmt.message is not None:
                m = self._emit_expr(stmt.message)
                self.emit(f'if (!({cond})) naluDie("assertion failed (line {stmt.line}): " + ({m}));')
            else:
                self.emit(f'if (!({cond})) naluDie("assertion failed (line {stmt.line}).");')
            return

        if isinstance(stmt, ForStmt):
            var = _ident(stmt.var)
            end_v = self.fresh("end")
            self.emit("{")
            self.indent += 1
            self.emit(f"const {end_v} = {self._emit_expr(stmt.end)};")
            self.emit(f"for (let {var} = {self._emit_expr(stmt.start)}; {var} < {end_v}; {var}++) {{")
            self.indent += 1
            for s in stmt.body:
                self._emit_stmt(s, in_run=in_run)
            self.indent -= 1
            self.emit("}")
            self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, WhileStmt):
            self.emit(f"while ({self._emit_expr(stmt.cond)}) {{")
            self.indent += 1
            for s in stmt.body:
                self._emit_stmt(s, in_run=in_run)
            self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, TrainStmt):
            steps_v = self.fresh("steps")
            lr_v = self.fresh("lr")
            self.emit("{")
            self.indent += 1
            self.emit(f"const {steps_v} = {self._emit_expr(stmt.steps)};")
            self.emit(f"const {lr_v} = {self._emit_expr(stmt.lr)};")
            self.emit(f"const lr = {lr_v};")
            self.emit(f"for (let step = 0; step < {steps_v}; step++) {{")
            self.indent += 1
            for s in stmt.body:
                self._emit_stmt(s, in_run=in_run)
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
                val = self._emit_expr(stmt.value)
                if fn_decl and fn_decl.ensures:
                    self.emit("{")
                    self.indent += 1
                    self.emit(f"const result = {val};")
                    for ens in fn_decl.ensures:
                        self.emit(f'if (!({self._emit_expr(ens)})) naluDie("contract error: postcondition failed in \'{fn_decl.name}\' (line {ens.line}).");')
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
            parts: list[str] = [self._fmt_js_val(self._emit_expr(arg), self.checked.type_of(arg)) for arg in stmt.args]
            joined = f"[{', '.join(parts)}].join(\" \")" if parts else '""'
            sink = "sink" if in_run else "console.log"
            self.emit(f"{sink}({joined});")
            return

        if isinstance(stmt, StoreSaveStmt):
            sn = self._emit_expr(stmt.store_name)
            k = self._emit_expr(stmt.key)
            v = self._emit_expr(stmt.value)
            self.emit(f"naluStoreSave({sn}, {k}, {v});")
            return

        if isinstance(stmt, ExprStmt):
            self.emit(f"{self._emit_expr(stmt.expr)};")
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
                self._emit_expr(item)
                for row in lst.items
                if isinstance(row, ListLit)
                for item in row.items
            ]
        else:
            rows = 1
            cols = len(lst.items)
            flat = [self._emit_expr(item) for item in lst.items]
        return f"new NaluTensor({rows}, {cols}, [{', '.join(flat)}])"

    def _emit_expr(self, expr: Expr) -> str:
        if isinstance(expr, IntLit):
            return str(expr.value)
        if isinstance(expr, FloatLit):
            return repr(float(expr.value))
        if isinstance(expr, BoolLit):
            return "true" if expr.value else "false"
        if isinstance(expr, StrLit):
            return _js_str(expr.value)
        if isinstance(expr, ListLit):
            return self._emit_list_tensor(expr)
        if isinstance(expr, StructLit):
            st = self.checked.structs[expr.struct_name]
            by_name = dict(expr.fields)
            fparts = [f"{_ident(f.name)}: {self._emit_expr(by_name[f.name])}" for f in st.fields]
            return f"({{ {', '.join(fparts)} }})"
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
                return f"(!({inner}))"
            if ot == TENSOR:
                return f"naluTScale({inner}, -1.0)"
            return f"(-({inner}))"

        if isinstance(expr, BinaryOp):
            lt = self.checked.type_of(expr.left)
            rt = self.checked.type_of(expr.right)
            op = expr.op
            l = self._emit_expr(expr.left)
            r = self._emit_expr(expr.right)
            if op == "and":
                return f"({l} && {r})"
            if op == "or":
                return f"({l} || {r})"
            if op == "==":
                return f"({l} === {r})"
            if op == "!=":
                return f"({l} !== {r})"
            if lt == TENSOR or rt == TENSOR:
                if lt == TENSOR and rt == TENSOR:
                    fn = {"+": "naluTAdd", "-": "naluTSub", "*": "naluTMul"}[op]
                    return f"{fn}({l}, {r})"
                if lt == TENSOR:
                    if op == "*":
                        return f"naluTScale({l}, {r})"
                    if op == "/":
                        return f"naluTScale({l}, naluDiv(1.0, {r}))"
                    if op == "+":
                        return f"naluTShift({l}, {r})"
                    if op == "-":
                        return f"naluTShift({l}, -({r}))"
                else:
                    if op == "*":
                        return f"naluTScale({r}, {l})"
                    if op == "+":
                        return f"naluTShift({r}, {l})"
                    if op == "-":
                        return f"naluTRSub({l}, {r})"
            if op == "/":
                return f"naluDiv({l}, {r})"
            if op == "//":
                return f"naluIdiv({l}, {r})"
            if op == "%":
                return f"naluMod({l}, {r})"
            return f"({l} {op} {r})"

        if isinstance(expr, IndexExpr):
            tc = self._emit_expr(expr.target)
            if len(expr.indices) == 1:
                return f"({tc}).get1({self._emit_expr(expr.indices[0])})"
            return f"({tc}).get2({self._emit_expr(expr.indices[0])}, {self._emit_expr(expr.indices[1])})"

        if isinstance(expr, StoreFindExpr):
            return f"naluStoreFind({self._emit_expr(expr.store_name)}, {self._emit_expr(expr.query)})"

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
                acc = f"(({subj}) === ({pat}) ? ({val}) : ({acc}))"
        return acc

    def _emit_call(self, call: Call) -> str:
        name = call.name
        args = call.args
        if name == "zeros":
            if len(args) == 1:
                return f"naluZeros(1, {self._emit_expr(args[0])})"
            return f"naluZeros({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "ones":
            if len(args) == 1:
                return f"naluOnes(1, {self._emit_expr(args[0])})"
            return f"naluOnes({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name in ("vec", "matrix"):
            return self._emit_expr(args[0])
        if name == "dot":
            return f"naluDot({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "matmul":
            return f"naluMatmul({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "_nalu_matmul_relu":
            return f"naluMatmulRelu({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "_nalu_matmul_sigmoid":
            return f"naluMatmulSigmoid({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "linear_relu":
            return f"naluLinearRelu({self._emit_expr(args[0])}, {self._emit_expr(args[1])}, {self._emit_expr(args[2])})"
        if name == "softmax":
            return f"naluSoftmax({self._emit_expr(args[0])})"
        if name == "rmsnorm":
            return f"naluRmsnorm({self._emit_expr(args[0])})"
        if name == "quantize":
            return f"naluQuantize({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "qmatmul":
            return f"naluQmatmul({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "relu":
            if self.checked.type_of(args[0]) == TENSOR:
                return f"naluReluT({self._emit_expr(args[0])})"
            return f"naluReluF64({self._emit_expr(args[0])})"
        if name == "sigmoid":
            if self.checked.type_of(args[0]) == TENSOR:
                return f"naluSigmoidT({self._emit_expr(args[0])})"
            return f"naluSigmoidF64({self._emit_expr(args[0])})"
        if name == "mse":
            if self.checked.type_of(args[0]) == TENSOR:
                return f"naluMseT({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
            return f"naluMseF64({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "sum":
            return f"naluSum({self._emit_expr(args[0])})"
        if name == "mean":
            return f"naluMean({self._emit_expr(args[0])})"
        if name == "len":
            if self.checked.type_of(args[0]) == STR:
                return f"({self._emit_expr(args[0])}).length"
            return f"({self._emit_expr(args[0])}).size"
        if name == "rows":
            return f"({self._emit_expr(args[0])}).rows"
        if name == "cols":
            return f"({self._emit_expr(args[0])}).cols"
        if name in ("abs", "sqrt", "exp", "log", "min", "max"):
            rendered = ", ".join(self._emit_expr(a) for a in args)
            return f"Math.{name}({rendered})"
        if name == "float":
            return f"Number({self._emit_expr(args[0])})"
        if name == "int":
            return f"Math.trunc({self._emit_expr(args[0])})"

        rendered = ", ".join(self._emit_expr(a) for a in args)
        return f"{_ident(name)}({rendered})"


def emit_js(checked: CheckResult, *, typescript: bool = False, auto_run: bool = True) -> str:
    """Emit clean ES module JavaScript (.mjs) or TypeScript (.ts) from a checked AST."""
    return _JSEmitter(checked, typescript=typescript, auto_run=auto_run).generate()
