"""Pure-Python WebAssembly 1.0 binary (.wasm) + text (.wat) + ESM loader emitter for NaluLang."""
from __future__ import annotations

from dataclasses import dataclass
import json
import struct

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
    MatchExpr,
    MatchStmt,
    NaluLangError,
    PrintStmt,
    ReturnStmt,
    STR,
    Stmt,
    StrLit,
    TENSOR,
    TrainStmt,
    UnaryOp,
    VOID,
    Var,
    WhileStmt,
)

# WebAssembly value types.
W_I32 = 0x7F
W_I64 = 0x7E
W_F64 = 0x7C
W_VOID = 0x40


def _uleb(val: int) -> bytes:
    assert val >= 0
    out = bytearray()
    while True:
        byte = val & 0x7F
        val >>= 7
        if val:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _sleb(val: int) -> bytes:
    out = bytearray()
    while True:
        byte = val & 0x7F
        val >>= 7
        done = (val == 0 and (byte & 0x40) == 0) or (val == -1 and (byte & 0x40) != 0)
        out.append(byte if done else (byte | 0x80))
        if done:
            return bytes(out)


def _vec(items: list[bytes]) -> bytes:
    return _uleb(len(items)) + b"".join(items)


def _section(sec_id: int, payload: bytes) -> bytes:
    return bytes([sec_id]) + _uleb(len(payload)) + payload


def _wstr(text: str) -> bytes:
    raw = text.encode("utf-8")
    return _uleb(len(raw)) + raw


@dataclass
class WasmArtifacts:
    wasm_bytes: bytes
    wat_text: str
    loader_mjs: str


class _WasmEmitter:
    # Fixed host import indices.
    IMP_PRINT_I64 = 0
    IMP_PRINT_F64 = 1
    IMP_PRINT_BOOL = 2
    IMP_PRINT_STR = 3
    IMP_PRINT_SPACE = 4
    IMP_PRINT_NL = 5
    IMP_EXP = 6
    IMP_LOG = 7
    IMP_TRAP = 8
    NUM_IMPORTS = 9

    def __init__(self, checked: CheckResult) -> None:
        self.checked = checked
        self.data_buf = bytearray()
        self.data_base = 16
        self.str_offsets: dict[str, int] = {}
        self.fn_indices: dict[str, int] = {}
        self.types: list[tuple[tuple[int, ...], tuple[int, ...]]] = []
        self.type_map: dict[tuple[tuple[int, ...], tuple[int, ...]], int] = {}

        # Per-function compile state.
        self.code = bytearray()
        self.locals_types: list[int] = []
        self.param_count = 0
        self.scopes: list[dict[str, tuple[int, str]]] = []
        self.block_depth = 0
        self.loop_stack: list[tuple[int, int]] = []  # (break_depth, continue_depth)
        self.current_fn_decl: FnDecl | None = None
        self.cur_ret_wtype: int | None = None

    def _wtype(self, t: str) -> int:
        if t == INT:
            return W_I64
        if t == FLOAT:
            return W_F64
        if t in (BOOL, STR, TENSOR) or t in self.checked.enums:
            return W_I32
        raise NaluLangError(
            f"Type '{t}' is not yet supported on --target wasm.",
            hint="Use --target c, cpp, rust, js, or python for structs or local store.",
            phase="WASM",
        )

    def _intern_type(self, params: tuple[int, ...], results: tuple[int, ...]) -> int:
        key = (params, results)
        if key not in self.type_map:
            self.type_map[key] = len(self.types)
            self.types.append(key)
        return self.type_map[key]

    def _intern_str(self, text: str) -> int:
        if text in self.str_offsets:
            return self.str_offsets[text]
        # Align to 4 bytes for clean i32 length header.
        while (self.data_base + len(self.data_buf)) % 4 != 0:
            self.data_buf.append(0)
        ptr = self.data_base + len(self.data_buf)
        raw = text.encode("utf-8")
        self.data_buf.extend(struct.pack("<I", len(raw)))
        self.data_buf.extend(raw)
        self.str_offsets[text] = ptr
        return ptr

    def _alloc_local(self, wtype: int) -> int:
        idx = self.param_count + len(self.locals_types)
        self.locals_types.append(wtype)
        return idx

    def _lookup_local(self, name: str) -> tuple[int, str]:
        for sc in reversed(self.scopes):
            if name in sc:
                return sc[name]
        raise NaluLangError(f"Unknown local '{name}' in WASM emitter.", phase="WASM")

    def _emit_op(self, *ops: int) -> None:
        self.code.extend(ops)

    def _emit_trap(self, msg: str) -> None:
        ptr = self._intern_str(msg)
        self._emit_op(0x41)
        self.code.extend(_sleb(ptr))
        self._emit_op(0x10)
        self.code.extend(_uleb(self.IMP_TRAP))
        self._emit_op(0x00)  # unreachable

    def generate(self, name: str = "app") -> WasmArtifacts:
        if self.checked.uses_store:
            raise NaluLangError(
                "Local filesystem 'store' is not available inside sandboxed WebAssembly.",
                hint="Compile store apps with --target c, js, rust, or python.",
                phase="WASM",
            )
        if self.checked.program.structs:
            raise NaluLangError(
                "Structs are not yet supported on --target wasm.",
                hint="Use --target c, cpp, rust, js, ts, or python for struct programs.",
                phase="WASM",
            )

        # Register host import signatures.
        imp_specs = [
            ("print_i64", (W_I64,), ()),
            ("print_f64", (W_F64,), ()),
            ("print_bool", (W_I32,), ()),
            ("print_str", (W_I32,), ()),
            ("print_space", (), ()),
            ("print_nl", (), ()),
            ("math_exp", (W_F64,), (W_F64,)),
            ("math_log", (W_F64,), (W_F64,)),
            ("trap", (W_I32,), ()),
        ]
        imp_type_idxs = [self._intern_type(p, r) for _, p, r in imp_specs]

        # Pre-assign function indices: imports -> user fns -> main.
        idx = self.NUM_IMPORTS
        for fn in self.checked.program.functions:
            self.fn_indices[fn.name] = idx
            idx += 1
        main_idx = idx

        # Register user function + main signatures.
        fn_type_idxs: list[int] = []
        for fn in self.checked.program.functions:
            sig = self.checked.fn_sigs[fn.name]
            ptypes = tuple(self._wtype(p) for p in sig.param_types)
            rtypes = () if sig.return_type == VOID else (self._wtype(sig.return_type),)
            fn_type_idxs.append(self._intern_type(ptypes, rtypes))
        main_type_idx = self._intern_type((), ())
        fn_type_idxs.append(main_type_idx)

        # Compile each user function body + main body.
        bodies: list[bytes] = []
        for fn in self.checked.program.functions:
            bodies.append(self._compile_fn(fn))
        bodies.append(self._compile_main())

        # Assemble binary WebAssembly 1.0 module.
        out = bytearray(b"\x00asm\x01\x00\x00\x00")

        # 1. Type section.
        t_entries = []
        for params, results in self.types:
            t_entries.append(bytes([0x60]) + _uleb(len(params)) + bytes(params) + _uleb(len(results)) + bytes(results))
        out.extend(_section(1, _vec(t_entries)))

        # 2. Import section.
        i_entries = []
        for (iname, _, _), tidx in zip(imp_specs, imp_type_idxs):
            i_entries.append(_wstr("env") + _wstr(iname) + bytes([0x00]) + _uleb(tidx))
        out.extend(_section(2, _vec(i_entries)))

        # 3. Function section.
        out.extend(_section(3, _uleb(len(fn_type_idxs)) + b"".join(_uleb(t) for t in fn_type_idxs)))

        # 5. Memory section (min 8 pages = 512 KB linear memory).
        out.extend(_section(5, _vec([bytes([0x00]) + _uleb(8)])))

        # 6. Global section (heap bump pointer initialized past data segment).
        heap_start = ((self.data_base + len(self.data_buf) + 15) // 16) * 16
        # Global 0: (mut i32) = heap_start
        g_entry = bytes([W_I32, 0x01, 0x41]) + _sleb(heap_start) + bytes([0x0B])
        out.extend(_section(6, _vec([g_entry])))

        # 7. Export section: memory, main, and scalar user functions.
        e_entries = [_wstr("memory") + bytes([0x02]) + _uleb(0)]
        e_entries.append(_wstr("main") + bytes([0x00]) + _uleb(main_idx))
        for fn in self.checked.program.functions:
            if fn.name != "main":
                e_entries.append(_wstr(fn.name) + bytes([0x00]) + _uleb(self.fn_indices[fn.name]))
        out.extend(_section(7, _vec(e_entries)))

        # 10. Code section.
        out.extend(_section(10, _vec(bodies)))

        # 11. Data section (string literals starting at offset 16).
        if self.data_buf:
            seg = bytes([0x00, 0x41]) + _sleb(self.data_base) + bytes([0x0B]) + _uleb(len(self.data_buf)) + bytes(self.data_buf)
            out.extend(_section(11, _vec([seg])))

        wat = self._render_wat(imp_specs)
        loader = _render_wasm_loader(f"{name}.wasm")
        return WasmArtifacts(wasm_bytes=bytes(out), wat_text=wat, loader_mjs=loader)

    def _finish_body(self) -> bytes:
        # Group consecutive locals of identical type for compact encoding.
        groups: list[bytes] = []
        for wt in self.locals_types:
            groups.append(_uleb(1) + bytes([wt]))
        payload = _vec(groups) + bytes(self.code) + bytes([0x0B])
        return _uleb(len(payload)) + payload

    def _compile_fn(self, fn: FnDecl) -> bytes:
        sig = self.checked.fn_sigs[fn.name]
        self.code = bytearray()
        self.locals_types = []
        self.param_count = len(fn.params)
        self.block_depth = 0
        self.loop_stack = []
        self.current_fn_decl = fn
        self.cur_ret_wtype = None if sig.return_type == VOID else self._wtype(sig.return_type)
        scope = {p.name: (idx, p.type_name) for idx, p in enumerate(fn.params)}
        self.scopes = [scope]

        for req in fn.requires:
            self._emit_expr(req)
            self._emit_op(0x45)  # i32.eqz
            self._emit_op(0x04, W_VOID)
            self.block_depth += 1
            self._emit_trap(f"contract error: precondition failed in '{fn.name}' (line {req.line}).")
            self._emit_op(0x0B)
            self.block_depth -= 1

        for s in fn.body:
            self._emit_stmt(s)

        # Ensure non-void functions end cleanly for WASM validator even after explicit returns.
        if self.cur_ret_wtype is not None:
            if self.cur_ret_wtype == W_I64:
                self._emit_op(0x42)
                self.code.extend(_sleb(0))
            elif self.cur_ret_wtype == W_F64:
                self._emit_op(0x44)
                self.code.extend(struct.pack("<d", 0.0))
            else:
                self._emit_op(0x41)
                self.code.extend(_sleb(0))

        self.current_fn_decl = None
        return self._finish_body()

    def _compile_main(self) -> bytes:
        self.code = bytearray()
        self.locals_types = []
        self.param_count = 0
        self.block_depth = 0
        self.loop_stack = []
        self.current_fn_decl = None
        self.cur_ret_wtype = None
        self.scopes = [{}]

        if self.checked.program.body:
            for s in self.checked.program.body:
                self._emit_stmt(s)
        elif "main" in self.fn_indices:
            self._emit_op(0x10)
            self.code.extend(_uleb(self.fn_indices["main"]))
        return self._finish_body()

    def _emit_alloc_tensor(self, rows_idx: int, cols_idx: int, fill_one: bool) -> int:
        # Allocate [i32 rows, i32 cols, f64 data[rows*cols]] from global 0 bump pointer.
        ptr = self._alloc_local(W_I32)
        n = self._alloc_local(W_I32)
        i = self._alloc_local(W_I32)
        new_end = self._alloc_local(W_I32)
        cur_bytes = self._alloc_local(W_I32)
        # Validate non-negative dims.
        self._emit_op(0x20)
        self.code.extend(_uleb(rows_idx))
        self._emit_op(0x42)
        self.code.extend(_sleb(0))
        self._emit_op(0x53)  # i64.lt_s
        self._emit_op(0x20)
        self.code.extend(_uleb(cols_idx))
        self._emit_op(0x42)
        self.code.extend(_sleb(0))
        self._emit_op(0x53)
        self._emit_op(0x72)  # i32.or
        self._emit_op(0x04, W_VOID)
        self.block_depth += 1
        self._emit_trap("tensor dimensions cannot be negative.")
        self._emit_op(0x0B)
        self.block_depth -= 1

        # ptr = global.get 0
        self._emit_op(0x23)
        self.code.extend(_uleb(0))
        self._emit_op(0x21)
        self.code.extend(_uleb(ptr))
        # n = i32(rows) * i32(cols)
        self._emit_op(0x20)
        self.code.extend(_uleb(rows_idx))
        self._emit_op(0xA7)
        self._emit_op(0x20)
        self.code.extend(_uleb(cols_idx))
        self._emit_op(0xA7)
        self._emit_op(0x6C)
        self._emit_op(0x21)
        self.code.extend(_uleb(n))
        # new_end = ptr + 8 + n * 8
        self._emit_op(0x20)
        self.code.extend(_uleb(ptr))
        self._emit_op(0x41)
        self.code.extend(_sleb(8))
        self._emit_op(0x6A)
        self._emit_op(0x20)
        self.code.extend(_uleb(n))
        self._emit_op(0x41)
        self.code.extend(_sleb(8))
        self._emit_op(0x6C)
        self._emit_op(0x6A)
        self._emit_op(0x21)
        self.code.extend(_uleb(new_end))

        # Auto-grow linear memory when allocation exceeds current pages.
        self._emit_op(0x3F, 0x00)  # memory.size
        self._emit_op(0x41)
        self.code.extend(_sleb(65536))
        self._emit_op(0x6C)
        self._emit_op(0x21)
        self.code.extend(_uleb(cur_bytes))
        self._emit_op(0x20)
        self.code.extend(_uleb(new_end))
        self._emit_op(0x20)
        self.code.extend(_uleb(cur_bytes))
        self._emit_op(0x4B)  # i32.gt_u
        self._emit_op(0x04, W_VOID)
        self.block_depth += 1
        # pages = (new_end - cur_bytes + 65535) / 65536
        self._emit_op(0x20)
        self.code.extend(_uleb(new_end))
        self._emit_op(0x20)
        self.code.extend(_uleb(cur_bytes))
        self._emit_op(0x6B)  # i32.sub
        self._emit_op(0x41)
        self.code.extend(_sleb(65535))
        self._emit_op(0x6A)
        self._emit_op(0x41)
        self.code.extend(_sleb(65536))
        self._emit_op(0x6E)  # i32.div_u
        self._emit_op(0x40, 0x00)  # memory.grow
        self._emit_op(0x41)
        self.code.extend(_sleb(-1))
        self._emit_op(0x46)  # i32.eq (grow failed)
        self._emit_op(0x04, W_VOID)
        self.block_depth += 1
        self._emit_trap("out of WebAssembly memory.")
        self._emit_op(0x0B)
        self.block_depth -= 1
        self._emit_op(0x0B)
        self.block_depth -= 1

        # global 0 = new_end
        self._emit_op(0x20)
        self.code.extend(_uleb(new_end))
        self._emit_op(0x24)
        self.code.extend(_uleb(0))
        # store rows at ptr+0, cols at ptr+4
        self._emit_op(0x20)
        self.code.extend(_uleb(ptr))
        self._emit_op(0x20)
        self.code.extend(_uleb(rows_idx))
        self._emit_op(0xA7)
        self._emit_op(0x36, 0x02, 0x00)
        self._emit_op(0x20)
        self.code.extend(_uleb(ptr))
        self._emit_op(0x20)
        self.code.extend(_uleb(cols_idx))
        self._emit_op(0xA7)
        self._emit_op(0x36, 0x02, 0x04)

        # Fill elements with 1.0 or 0.0.
        self._emit_op(0x41)
        self.code.extend(_sleb(0))
        self._emit_op(0x21)
        self.code.extend(_uleb(i))
        self._emit_op(0x02, W_VOID)
        self._emit_op(0x03, W_VOID)
        self._emit_op(0x20)
        self.code.extend(_uleb(i))
        self._emit_op(0x20)
        self.code.extend(_uleb(n))
        self._emit_op(0x4E)  # i32.ge_s
        self._emit_op(0x0D)
        self.code.extend(_uleb(1))
        # f64.store(ptr + 8 + i*8, fill)
        self._emit_op(0x20)
        self.code.extend(_uleb(ptr))
        self._emit_op(0x20)
        self.code.extend(_uleb(i))
        self._emit_op(0x41)
        self.code.extend(_sleb(8))
        self._emit_op(0x6C)
        self._emit_op(0x6A)
        self._emit_op(0x44)
        self.code.extend(struct.pack("<d", 1.0 if fill_one else 0.0))
        self._emit_op(0x39, 0x03, 0x08)
        self._emit_op(0x20)
        self.code.extend(_uleb(i))
        self._emit_op(0x41)
        self.code.extend(_sleb(1))
        self._emit_op(0x6A)
        self._emit_op(0x21)
        self.code.extend(_uleb(i))
        self._emit_op(0x0C)
        self.code.extend(_uleb(0))
        self._emit_op(0x0B, 0x0B)
        return ptr

    def _emit_clone_tensor(self, src_ptr: int) -> int:
        """Allocate a fresh tensor copy so `let b = a` preserves value semantics."""
        rl = self._alloc_local(W_I64)
        cl = self._alloc_local(W_I64)
        n = self._alloc_local(W_I32)
        i = self._alloc_local(W_I32)
        # Load rows/cols as i64 (i64.extend_i32_s = 0xAC).
        self._emit_op(0x20)
        self.code.extend(_uleb(src_ptr))
        self._emit_op(0x28, 0x02, 0x00)
        self._emit_op(0xAC)
        self._emit_op(0x21)
        self.code.extend(_uleb(rl))
        self._emit_op(0x20)
        self.code.extend(_uleb(src_ptr))
        self._emit_op(0x28, 0x02, 0x04)
        self._emit_op(0xAC)
        self._emit_op(0x21)
        self.code.extend(_uleb(cl))
        dst = self._emit_alloc_tensor(rl, cl, fill_one=False)
        self._emit_op(0x20)
        self.code.extend(_uleb(rl))
        self._emit_op(0xA7)
        self._emit_op(0x20)
        self.code.extend(_uleb(cl))
        self._emit_op(0xA7)
        self._emit_op(0x6C)
        self._emit_op(0x21)
        self.code.extend(_uleb(n))
        self._emit_op(0x41)
        self.code.extend(_sleb(0))
        self._emit_op(0x21)
        self.code.extend(_uleb(i))
        self._emit_op(0x02, W_VOID)
        self._emit_op(0x03, W_VOID)
        self._emit_op(0x20)
        self.code.extend(_uleb(i))
        self._emit_op(0x20)
        self.code.extend(_uleb(n))
        self._emit_op(0x4E)
        self._emit_op(0x0D)
        self.code.extend(_uleb(1))
        # dst[i] = src[i]
        self._emit_op(0x20)
        self.code.extend(_uleb(dst))
        self._emit_op(0x20)
        self.code.extend(_uleb(i))
        self._emit_op(0x41)
        self.code.extend(_sleb(8))
        self._emit_op(0x6C)
        self._emit_op(0x6A)
        self._emit_op(0x20)
        self.code.extend(_uleb(src_ptr))
        self._emit_op(0x20)
        self.code.extend(_uleb(i))
        self._emit_op(0x41)
        self.code.extend(_sleb(8))
        self._emit_op(0x6C)
        self._emit_op(0x6A)
        self._emit_op(0x2B, 0x03, 0x08)
        self._emit_op(0x39, 0x03, 0x08)
        self._emit_op(0x20)
        self.code.extend(_uleb(i))
        self._emit_op(0x41)
        self.code.extend(_sleb(1))
        self._emit_op(0x6A)
        self._emit_op(0x21)
        self.code.extend(_uleb(i))
        self._emit_op(0x0C)
        self.code.extend(_uleb(0))
        self._emit_op(0x0B, 0x0B)
        return dst

    def _emit_stmt(self, stmt: Stmt) -> None:
        if isinstance(stmt, LetStmt):
            t = self.checked.let_types[id(stmt)]
            lidx = self._alloc_local(self._wtype(t))
            if t == TENSOR and isinstance(stmt.value, Var):
                src_idx, _ = self._lookup_local(stmt.value.name)
                cloned = self._emit_clone_tensor(src_idx)
                self._emit_op(0x20)
                self.code.extend(_uleb(cloned))
            else:
                self._emit_expr(stmt.value, want_type=t)
            self._emit_op(0x21)
            self.code.extend(_uleb(lidx))
            self.scopes[-1][stmt.name] = (lidx, t)
            return

        if isinstance(stmt, AssignStmt):
            lidx, target_t = self._lookup_local(stmt.name)
            if stmt.op == "=":
                if target_t == TENSOR and isinstance(stmt.value, Var):
                    src_idx, _ = self._lookup_local(stmt.value.name)
                    cloned = self._emit_clone_tensor(src_idx)
                    self._emit_op(0x20)
                    self.code.extend(_uleb(cloned))
                else:
                    self._emit_expr(stmt.value, want_type=target_t)
                self._emit_op(0x21)
                self.code.extend(_uleb(lidx))
                return
            if target_t in (STR, TENSOR):
                raise NaluLangError(
                    f"Compound assignment '{stmt.op}' on {target_t} is not supported on --target wasm yet.",
                    hint="Use --target c, cpp, rust, js, or python.",
                    phase="WASM",
                )
            self._emit_op(0x20)
            self.code.extend(_uleb(lidx))
            self._emit_expr(stmt.value, want_type=target_t)
            self._emit_arith(stmt.op[0], target_t)
            self._emit_op(0x21)
            self.code.extend(_uleb(lidx))
            return

        if isinstance(stmt, IndexAssignStmt):
            lidx, _ = self._lookup_local(stmt.target)
            addr = self._emit_tensor_elem_addr(lidx, stmt.indices)
            if stmt.op == "=":
                self._emit_op(0x20)
                self.code.extend(_uleb(addr))
                self._emit_expr(stmt.value, want_type=FLOAT)
                self._emit_op(0x39, 0x03, 0x00)
            else:
                self._emit_op(0x20)
                self.code.extend(_uleb(addr))
                self._emit_op(0x20)
                self.code.extend(_uleb(addr))
                self._emit_op(0x2B, 0x03, 0x00)
                self._emit_expr(stmt.value, want_type=FLOAT)
                self._emit_arith(stmt.op[0], FLOAT)
                self._emit_op(0x39, 0x03, 0x00)
            return

        if isinstance(stmt, IfStmt):
            self._emit_expr(stmt.cond)
            self._emit_op(0x04, W_VOID)
            self.block_depth += 1
            self.scopes.append({})
            for s in stmt.then_body:
                self._emit_stmt(s)
            self.scopes.pop()
            if stmt.else_body:
                self._emit_op(0x05)
                self.scopes.append({})
                for s in stmt.else_body:
                    self._emit_stmt(s)
                self.scopes.pop()
            self._emit_op(0x0B)
            self.block_depth -= 1
            return

        if isinstance(stmt, MatchStmt):
            subj_t = self.checked.type_of(stmt.subject)
            sv = self._alloc_local(self._wtype(subj_t))
            self._emit_expr(stmt.subject)
            self._emit_op(0x21)
            self.code.extend(_uleb(sv))
            self._emit_match_arms_stmt(sv, subj_t, stmt.arms, 0)
            return

        if isinstance(stmt, ForStmt):
            iv = self._alloc_local(W_I64)
            ev = self._alloc_local(W_I64)
            self._emit_expr(stmt.start)
            self._emit_op(0x21)
            self.code.extend(_uleb(iv))
            self._emit_expr(stmt.end)
            self._emit_op(0x21)
            self.code.extend(_uleb(ev))
            self._emit_counted_loop(stmt.var, iv, ev, stmt.body)
            return

        if isinstance(stmt, TrainStmt):
            steps_v = self._alloc_local(W_I64)
            step_v = self._alloc_local(W_I64)
            lr_v = self._alloc_local(W_F64)
            self._emit_expr(stmt.steps)
            self._emit_op(0x21)
            self.code.extend(_uleb(steps_v))
            self._emit_expr(stmt.lr, want_type=FLOAT)
            self._emit_op(0x21)
            self.code.extend(_uleb(lr_v))
            self._emit_op(0x42)
            self.code.extend(_sleb(0))
            self._emit_op(0x21)
            self.code.extend(_uleb(step_v))
            self.scopes.append({"lr": (lr_v, FLOAT)})
            self._emit_counted_loop("step", step_v, steps_v, stmt.body)
            self.scopes.pop()
            return

        if isinstance(stmt, WhileStmt):
            self._emit_op(0x02, W_VOID)  # block $exit
            self._emit_op(0x03, W_VOID)  # loop $head
            self.block_depth += 2
            exit_d = self.block_depth - 2
            cont_d = self.block_depth - 1
            self.loop_stack.append((exit_d, cont_d))
            self._emit_expr(stmt.cond)
            self._emit_op(0x45)  # eqz
            self._emit_op(0x0D)
            self.code.extend(_uleb(1))
            self.scopes.append({})
            for s in stmt.body:
                self._emit_stmt(s)
            self.scopes.pop()
            self._emit_op(0x0C)
            self.code.extend(_uleb(0))
            self.loop_stack.pop()
            self._emit_op(0x0B, 0x0B)
            self.block_depth -= 2
            return

        if isinstance(stmt, BreakStmt):
            exit_d, _ = self.loop_stack[-1]
            self._emit_op(0x0C)
            self.code.extend(_uleb(self.block_depth - exit_d - 1))
            return

        if isinstance(stmt, ContinueStmt):
            _, cont_d = self.loop_stack[-1]
            self._emit_op(0x0C)
            self.code.extend(_uleb(self.block_depth - cont_d - 1))
            return

        if isinstance(stmt, ReturnStmt):
            if stmt.value is not None:
                fn_decl = self.current_fn_decl
                want = self.checked.fn_sigs[fn_decl.name].return_type if fn_decl else None
                self._emit_expr(stmt.value, want_type=want)
                if fn_decl and fn_decl.ensures and want:
                    rv = self._alloc_local(self._wtype(want))
                    self._emit_op(0x21)
                    self.code.extend(_uleb(rv))
                    self.scopes.append({"result": (rv, want)})
                    for ens in fn_decl.ensures:
                        self._emit_expr(ens)
                        self._emit_op(0x45)
                        self._emit_op(0x04, W_VOID)
                        self.block_depth += 1
                        self._emit_trap(f"contract error: postcondition failed in '{fn_decl.name}' (line {ens.line}).")
                        self._emit_op(0x0B)
                        self.block_depth -= 1
                    self.scopes.pop()
                    self._emit_op(0x20)
                    self.code.extend(_uleb(rv))
            self._emit_op(0x0F)
            return

        if isinstance(stmt, AssertStmt):
            self._emit_expr(stmt.cond)
            self._emit_op(0x45)
            self._emit_op(0x04, W_VOID)
            self.block_depth += 1
            msg = stmt.message.value if isinstance(stmt.message, StrLit) else f"assertion failed (line {stmt.line})."
            self._emit_trap(msg)
            self._emit_op(0x0B)
            self.block_depth -= 1
            return

        if isinstance(stmt, PrintStmt):
            for idx, arg in enumerate(stmt.args):
                if idx > 0:
                    self._emit_op(0x10)
                    self.code.extend(_uleb(self.IMP_PRINT_SPACE))
                at = self.checked.type_of(arg)
                if at in self.checked.enums:
                    ev = self._alloc_local(W_I32)
                    self._emit_expr(arg)
                    self._emit_op(0x21)
                    self.code.extend(_uleb(ev))
                    en = self.checked.enums[at]
                    for v_idx, vname in enumerate(en.variants):
                        self._emit_op(0x20)
                        self.code.extend(_uleb(ev))
                        self._emit_op(0x41)
                        self.code.extend(_sleb(v_idx))
                        self._emit_op(0x46)
                        self._emit_op(0x04, W_VOID)
                        self.block_depth += 1
                        ptr = self._intern_str(vname)
                        self._emit_op(0x41)
                        self.code.extend(_sleb(ptr))
                        self._emit_op(0x10)
                        self.code.extend(_uleb(self.IMP_PRINT_STR))
                        self._emit_op(0x0B)
                        self.block_depth -= 1
                else:
                    self._emit_expr(arg)
                    imp = {INT: self.IMP_PRINT_I64, FLOAT: self.IMP_PRINT_F64, BOOL: self.IMP_PRINT_BOOL, STR: self.IMP_PRINT_STR}.get(at)
                    if imp is None:
                        raise NaluLangError(f"Printing type '{at}' is not supported on --target wasm.", phase="WASM")
                    self._emit_op(0x10)
                    self.code.extend(_uleb(imp))
            self._emit_op(0x10)
            self.code.extend(_uleb(self.IMP_PRINT_NL))
            return

        if isinstance(stmt, ExprStmt):
            rt = self.checked.type_of(stmt.expr)
            self._emit_expr(stmt.expr)
            if rt != VOID:
                self._emit_op(0x1A)  # drop
            return

    def _emit_counted_loop(self, var_name: str, iv: int, ev: int, body: tuple[Stmt, ...]) -> None:
        self._emit_op(0x02, W_VOID)  # block $exit
        self._emit_op(0x03, W_VOID)  # loop $head
        self.block_depth += 2
        exit_d = self.block_depth - 2
        self._emit_op(0x20)
        self.code.extend(_uleb(iv))
        self._emit_op(0x20)
        self.code.extend(_uleb(ev))
        self._emit_op(0x59)  # i64.ge_s
        self._emit_op(0x0D)
        self.code.extend(_uleb(1))
        self._emit_op(0x02, W_VOID)  # block $cont
        self.block_depth += 1
        cont_d = self.block_depth - 1
        self.loop_stack.append((exit_d, cont_d))
        self.scopes.append({var_name: (iv, INT)})
        for s in body:
            self._emit_stmt(s)
        self.scopes.pop()
        self.loop_stack.pop()
        self._emit_op(0x0B)  # end $cont
        self.block_depth -= 1
        # iv = iv + 1
        self._emit_op(0x20)
        self.code.extend(_uleb(iv))
        self._emit_op(0x42)
        self.code.extend(_sleb(1))
        self._emit_op(0x7C)
        self._emit_op(0x21)
        self.code.extend(_uleb(iv))
        self._emit_op(0x0C)
        self.code.extend(_uleb(0))
        self._emit_op(0x0B, 0x0B)
        self.block_depth -= 2

    def _emit_match_arms_stmt(self, sv: int, subj_t: str, arms: tuple, idx: int) -> None:
        if idx >= len(arms):
            return
        arm = arms[idx]
        if arm.pattern is None:
            self.scopes.append({})
            for s in arm.body:
                self._emit_stmt(s)
            self.scopes.pop()
            return
        self._emit_op(0x20)
        self.code.extend(_uleb(sv))
        self._emit_pattern(arm.pattern, subj_t)
        self._emit_cmp("==", subj_t)
        self._emit_op(0x04, W_VOID)
        self.block_depth += 1
        self.scopes.append({})
        for s in arm.body:
            self._emit_stmt(s)
        self.scopes.pop()
        if idx + 1 < len(arms):
            self._emit_op(0x05)
            self._emit_match_arms_stmt(sv, subj_t, arms, idx + 1)
        self._emit_op(0x0B)
        self.block_depth -= 1

    def _emit_pattern(self, pat: Expr, subj_t: str) -> None:
        if subj_t in self.checked.enums and isinstance(pat, Var) and pat.name in self.checked.enums[subj_t].variants:
            vidx = self.checked.enums[subj_t].variants.index(pat.name)
            self._emit_op(0x41)
            self.code.extend(_sleb(vidx))
            return
        self._emit_expr(pat)

    def _emit_tensor_elem_addr(self, ptr_local: int, indices: tuple[Expr, ...]) -> int:
        addr = self._alloc_local(W_I32)
        idx_l = self._alloc_local(W_I32)
        rows = self._alloc_local(W_I32)
        cols = self._alloc_local(W_I32)
        # Load rows and cols.
        self._emit_op(0x20)
        self.code.extend(_uleb(ptr_local))
        self._emit_op(0x28, 0x02, 0x00)
        self._emit_op(0x21)
        self.code.extend(_uleb(rows))
        self._emit_op(0x20)
        self.code.extend(_uleb(ptr_local))
        self._emit_op(0x28, 0x02, 0x04)
        self._emit_op(0x21)
        self.code.extend(_uleb(cols))
        if len(indices) == 1:
            self._emit_expr(indices[0])
            self._emit_op(0xA7)
            self._emit_op(0x21)
            self.code.extend(_uleb(idx_l))
            # Check idx < 0 || idx >= rows*cols
            self._emit_op(0x20)
            self.code.extend(_uleb(idx_l))
            self._emit_op(0x41)
            self.code.extend(_sleb(0))
            self._emit_op(0x48)  # i32.lt_s
            self._emit_op(0x20)
            self.code.extend(_uleb(idx_l))
            self._emit_op(0x20)
            self.code.extend(_uleb(rows))
            self._emit_op(0x20)
            self.code.extend(_uleb(cols))
            self._emit_op(0x6C)
            self._emit_op(0x4E)  # i32.ge_s
            self._emit_op(0x72)
            self._emit_op(0x04, W_VOID)
            self.block_depth += 1
            self._emit_trap("tensor index out of bounds.")
            self._emit_op(0x0B)
            self.block_depth -= 1
        else:
            rl = self._alloc_local(W_I32)
            cl = self._alloc_local(W_I32)
            self._emit_expr(indices[0])
            self._emit_op(0xA7)
            self._emit_op(0x21)
            self.code.extend(_uleb(rl))
            self._emit_expr(indices[1])
            self._emit_op(0xA7)
            self._emit_op(0x21)
            self.code.extend(_uleb(cl))
            # Check r < 0 || r >= rows || c < 0 || c >= cols.
            self._emit_op(0x20)
            self.code.extend(_uleb(rl))
            self._emit_op(0x41)
            self.code.extend(_sleb(0))
            self._emit_op(0x48)
            self._emit_op(0x20)
            self.code.extend(_uleb(rl))
            self._emit_op(0x20)
            self.code.extend(_uleb(rows))
            self._emit_op(0x4E)
            self._emit_op(0x72)
            self._emit_op(0x20)
            self.code.extend(_uleb(cl))
            self._emit_op(0x41)
            self.code.extend(_sleb(0))
            self._emit_op(0x48)
            self._emit_op(0x72)
            self._emit_op(0x20)
            self.code.extend(_uleb(cl))
            self._emit_op(0x20)
            self.code.extend(_uleb(cols))
            self._emit_op(0x4E)
            self._emit_op(0x72)
            self._emit_op(0x04, W_VOID)
            self.block_depth += 1
            self._emit_trap("tensor index out of bounds.")
            self._emit_op(0x0B)
            self.block_depth -= 1
            # idx = rl * cols + cl
            self._emit_op(0x20)
            self.code.extend(_uleb(rl))
            self._emit_op(0x20)
            self.code.extend(_uleb(cols))
            self._emit_op(0x6C)
            self._emit_op(0x20)
            self.code.extend(_uleb(cl))
            self._emit_op(0x6A)
            self._emit_op(0x21)
            self.code.extend(_uleb(idx_l))
        # addr = ptr + 8 + idx * 8
        self._emit_op(0x20)
        self.code.extend(_uleb(ptr_local))
        self._emit_op(0x41)
        self.code.extend(_sleb(8))
        self._emit_op(0x6A)
        self._emit_op(0x20)
        self.code.extend(_uleb(idx_l))
        self._emit_op(0x41)
        self.code.extend(_sleb(8))
        self._emit_op(0x6C)
        self._emit_op(0x6A)
        self._emit_op(0x21)
        self.code.extend(_uleb(addr))
        return addr

    def _emit_arith(self, op: str, t: str) -> None:
        if t == INT:
            if op == "+":
                self._emit_op(0x7C)
            elif op == "-":
                self._emit_op(0x7D)
            elif op == "*":
                self._emit_op(0x7E)
            elif op in ("//", "%"):
                rhs = self._alloc_local(W_I64)
                self._emit_op(0x22)  # local.tee
                self.code.extend(_uleb(rhs))
                self._emit_op(0x50)  # i64.eqz
                self._emit_op(0x04, W_VOID)
                self.block_depth += 1
                self._emit_trap("cannot divide by zero.")
                self._emit_op(0x0B)
                self.block_depth -= 1
                self._emit_op(0x20)
                self.code.extend(_uleb(rhs))
                self._emit_op(0x7F if op == "//" else 0x81)
        else:
            if op == "+":
                self._emit_op(0xA0)
            elif op == "-":
                self._emit_op(0xA1)
            elif op == "*":
                self._emit_op(0xA2)
            elif op == "/":
                rhs = self._alloc_local(W_F64)
                self._emit_op(0x22)
                self.code.extend(_uleb(rhs))
                self._emit_op(0x44)
                self.code.extend(struct.pack("<d", 0.0))
                self._emit_op(0x61)  # f64.eq
                self._emit_op(0x04, W_VOID)
                self.block_depth += 1
                self._emit_trap("cannot divide by zero.")
                self._emit_op(0x0B)
                self.block_depth -= 1
                self._emit_op(0x20)
                self.code.extend(_uleb(rhs))
                self._emit_op(0xA3)

    def _emit_cmp(self, op: str, t: str) -> None:
        if t == FLOAT:
            self._emit_op({"==": 0x61, "!=": 0x62, "<": 0x63, ">": 0x64, "<=": 0x65, ">=": 0x66}[op])
        elif t == INT:
            self._emit_op({"==": 0x51, "!=": 0x52, "<": 0x53, ">": 0x55, "<=": 0x57, ">=": 0x59}[op])
        else:
            self._emit_op({"==": 0x46, "!=": 0x47}[op])

    def _emit_expr(self, expr: Expr, *, want_type: str | None = None) -> None:
        t = self.checked.type_of(expr)
        self._emit_expr_raw(expr)
        if want_type == FLOAT and t == INT:
            self._emit_op(0xB9)  # f64.convert_i64_s

    def _emit_expr_raw(self, expr: Expr) -> None:
        if isinstance(expr, IntLit):
            self._emit_op(0x42)
            self.code.extend(_sleb(expr.value))
            return
        if isinstance(expr, FloatLit):
            self._emit_op(0x44)
            self.code.extend(struct.pack("<d", float(expr.value)))
            return
        if isinstance(expr, BoolLit):
            self._emit_op(0x41)
            self.code.extend(_sleb(1 if expr.value else 0))
            return
        if isinstance(expr, StrLit):
            ptr = self._intern_str(expr.value)
            self._emit_op(0x41)
            self.code.extend(_sleb(ptr))
            return
        if isinstance(expr, EnumVariantExpr):
            vidx = self.checked.enums[expr.enum_name].variants.index(expr.variant)
            self._emit_op(0x41)
            self.code.extend(_sleb(vidx))
            return
        if isinstance(expr, FieldExpr):
            if isinstance(expr.target, Var) and expr.target.name in self.checked.enums:
                vidx = self.checked.enums[expr.target.name].variants.index(expr.field)
                self._emit_op(0x41)
                self.code.extend(_sleb(vidx))
                return
            raise NaluLangError("Field access on structs is not supported on --target wasm.", phase="WASM")
        if isinstance(expr, MatchExpr):
            subj_t = self.checked.type_of(expr.subject)
            res_t = self.checked.type_of(expr)
            sv = self._alloc_local(self._wtype(subj_t))
            rv = self._alloc_local(self._wtype(res_t))
            self._emit_expr(expr.subject)
            self._emit_op(0x21)
            self.code.extend(_uleb(sv))
            self._emit_match_arms_expr(sv, rv, subj_t, res_t, expr.arms, 0)
            self._emit_op(0x20)
            self.code.extend(_uleb(rv))
            return
        if isinstance(expr, ListLit):
            rows_l = self._alloc_local(W_I64)
            cols_l = self._alloc_local(W_I64)
            if isinstance(expr.items[0], ListLit):
                rows = len(expr.items)
                cols = len(expr.items[0].items)
                flat = [c for row in expr.items if isinstance(row, ListLit) for c in row.items]
            else:
                rows = 1
                cols = len(expr.items)
                flat = list(expr.items)
            self._emit_op(0x42)
            self.code.extend(_sleb(rows))
            self._emit_op(0x21)
            self.code.extend(_uleb(rows_l))
            self._emit_op(0x42)
            self.code.extend(_sleb(cols))
            self._emit_op(0x21)
            self.code.extend(_uleb(cols_l))
            ptr = self._emit_alloc_tensor(rows_l, cols_l, fill_one=False)
            for idx, item in enumerate(flat):
                self._emit_op(0x20)
                self.code.extend(_uleb(ptr))
                self._emit_expr(item, want_type=FLOAT)
                self._emit_op(0x39, 0x03)
                self.code.extend(_uleb(8 + idx * 8))
            self._emit_op(0x20)
            self.code.extend(_uleb(ptr))
            return
        if isinstance(expr, Var):
            lidx, _ = self._lookup_local(expr.name)
            self._emit_op(0x20)
            self.code.extend(_uleb(lidx))
            return
        if isinstance(expr, UnaryOp):
            ot = self.checked.type_of(expr.operand)
            if expr.op == "not":
                self._emit_expr(expr.operand)
                self._emit_op(0x45)
                return
            if ot == TENSOR:
                raise NaluLangError(
                    "Unary tensor negation is not supported on --target wasm yet.",
                    hint="Use --target c, cpp, rust, js, or python.",
                    phase="WASM",
                )
            if ot == INT:
                self._emit_op(0x42)
                self.code.extend(_sleb(0))
                self._emit_expr(expr.operand)
                self._emit_op(0x7D)
                return
            self._emit_expr(expr.operand)
            self._emit_op(0x9A)  # f64.neg
            return
        if isinstance(expr, BinaryOp):
            lt = self.checked.type_of(expr.left)
            rt = self.checked.type_of(expr.right)
            op = expr.op
            if lt == STR or rt == STR:
                raise NaluLangError(
                    f"String operator '{op}' is not supported on --target wasm yet.",
                    hint="Use --target c, cpp, rust, js, or python for string ops.",
                    phase="WASM",
                )
            if lt == TENSOR or rt == TENSOR:
                raise NaluLangError(
                    f"Elementwise tensor operator '{op}' is not supported on --target wasm yet.",
                    hint="Use --target c, cpp, rust, js, or python for tensor arithmetic.",
                    phase="WASM",
                )
            if op == "and":
                self._emit_expr(expr.left)
                self._emit_expr(expr.right)
                self._emit_op(0x71)
                return
            if op == "or":
                self._emit_expr(expr.left)
                self._emit_expr(expr.right)
                self._emit_op(0x72)
                return
            if op in ("==", "!=", "<", "<=", ">", ">="):
                ct = FLOAT if (lt == FLOAT or rt == FLOAT) else lt
                self._emit_expr(expr.left, want_type=ct)
                self._emit_expr(expr.right, want_type=ct)
                self._emit_cmp(op, ct)
                return
            if op == "/":
                self._emit_expr(expr.left, want_type=FLOAT)
                self._emit_expr(expr.right, want_type=FLOAT)
                self._emit_arith("/", FLOAT)
                return
            if op in ("//", "%"):
                self._emit_expr(expr.left)
                self._emit_expr(expr.right)
                self._emit_arith(op, INT)
                return
            res_t = FLOAT if (lt == FLOAT or rt == FLOAT) else INT
            self._emit_expr(expr.left, want_type=res_t)
            self._emit_expr(expr.right, want_type=res_t)
            self._emit_arith(op, res_t)
            return
        if isinstance(expr, IndexExpr):
            pt = self._alloc_local(W_I32)
            self._emit_expr(expr.target)
            self._emit_op(0x21)
            self.code.extend(_uleb(pt))
            addr = self._emit_tensor_elem_addr(pt, expr.indices)
            self._emit_op(0x20)
            self.code.extend(_uleb(addr))
            self._emit_op(0x2B, 0x03, 0x00)
            return
        if isinstance(expr, Call):
            self._emit_call(expr)
            return
        raise NaluLangError(f"Expression {type(expr).__name__} is not yet supported on --target wasm.", phase="WASM")

    def _emit_match_arms_expr(self, sv: int, rv: int, subj_t: str, res_t: str, arms: tuple, idx: int) -> None:
        if idx >= len(arms):
            return
        arm = arms[idx]
        assert arm.value_expr is not None
        if arm.pattern is None or idx == len(arms) - 1:
            self._emit_expr(arm.value_expr, want_type=res_t)
            self._emit_op(0x21)
            self.code.extend(_uleb(rv))
            return
        self._emit_op(0x20)
        self.code.extend(_uleb(sv))
        self._emit_pattern(arm.pattern, subj_t)
        self._emit_cmp("==", subj_t)
        self._emit_op(0x04, W_VOID)
        self.block_depth += 1
        self._emit_expr(arm.value_expr, want_type=res_t)
        self._emit_op(0x21)
        self.code.extend(_uleb(rv))
        self._emit_op(0x05)
        self._emit_match_arms_expr(sv, rv, subj_t, res_t, arms, idx + 1)
        self._emit_op(0x0B)
        self.block_depth -= 1

    def _emit_call(self, call: Call) -> None:
        name = call.name
        args = call.args
        if name in ("zeros", "ones"):
            rl = self._alloc_local(W_I64)
            cl = self._alloc_local(W_I64)
            if len(args) == 1:
                self._emit_op(0x42)
                self.code.extend(_sleb(1))
                self._emit_op(0x21)
                self.code.extend(_uleb(rl))
                self._emit_expr(args[0])
                self._emit_op(0x21)
                self.code.extend(_uleb(cl))
            else:
                self._emit_expr(args[0])
                self._emit_op(0x21)
                self.code.extend(_uleb(rl))
                self._emit_expr(args[1])
                self._emit_op(0x21)
                self.code.extend(_uleb(cl))
            ptr = self._emit_alloc_tensor(rl, cl, fill_one=(name == "ones"))
            self._emit_op(0x20)
            self.code.extend(_uleb(ptr))
            return
        if name in ("vec", "matrix"):
            self._emit_expr(args[0])
            return
        if name == "dot":
            pa = self._alloc_local(W_I32)
            pb = self._alloc_local(W_I32)
            na = self._alloc_local(W_I32)
            nb = self._alloc_local(W_I32)
            i = self._alloc_local(W_I32)
            acc = self._alloc_local(W_F64)
            self._emit_expr(args[0])
            self._emit_op(0x21)
            self.code.extend(_uleb(pa))
            self._emit_expr(args[1])
            self._emit_op(0x21)
            self.code.extend(_uleb(pb))
            # na = a.rows * a.cols; nb = b.rows * b.cols
            self._emit_op(0x20)
            self.code.extend(_uleb(pa))
            self._emit_op(0x28, 0x02, 0x00)
            self._emit_op(0x20)
            self.code.extend(_uleb(pa))
            self._emit_op(0x28, 0x02, 0x04)
            self._emit_op(0x6C)
            self._emit_op(0x21)
            self.code.extend(_uleb(na))
            self._emit_op(0x20)
            self.code.extend(_uleb(pb))
            self._emit_op(0x28, 0x02, 0x00)
            self._emit_op(0x20)
            self.code.extend(_uleb(pb))
            self._emit_op(0x28, 0x02, 0x04)
            self._emit_op(0x6C)
            self._emit_op(0x21)
            self.code.extend(_uleb(nb))
            # Guard length mismatch before looping.
            self._emit_op(0x20)
            self.code.extend(_uleb(na))
            self._emit_op(0x20)
            self.code.extend(_uleb(nb))
            self._emit_op(0x47)  # i32.ne
            self._emit_op(0x04, W_VOID)
            self.block_depth += 1
            self._emit_trap("dot tensor length mismatch.")
            self._emit_op(0x0B)
            self.block_depth -= 1
            self._emit_op(0x44)
            self.code.extend(struct.pack("<d", 0.0))
            self._emit_op(0x21)
            self.code.extend(_uleb(acc))
            self._emit_op(0x41)
            self.code.extend(_sleb(0))
            self._emit_op(0x21)
            self.code.extend(_uleb(i))
            self._emit_op(0x02, W_VOID)
            self._emit_op(0x03, W_VOID)
            self._emit_op(0x20)
            self.code.extend(_uleb(i))
            self._emit_op(0x20)
            self.code.extend(_uleb(na))
            self._emit_op(0x4E)
            self._emit_op(0x0D)
            self.code.extend(_uleb(1))
            # acc += a[i] * b[i]
            self._emit_op(0x20)
            self.code.extend(_uleb(acc))
            self._emit_op(0x20)
            self.code.extend(_uleb(pa))
            self._emit_op(0x20)
            self.code.extend(_uleb(i))
            self._emit_op(0x41)
            self.code.extend(_sleb(8))
            self._emit_op(0x6C)
            self._emit_op(0x6A)
            self._emit_op(0x2B, 0x03, 0x08)
            self._emit_op(0x20)
            self.code.extend(_uleb(pb))
            self._emit_op(0x20)
            self.code.extend(_uleb(i))
            self._emit_op(0x41)
            self.code.extend(_sleb(8))
            self._emit_op(0x6C)
            self._emit_op(0x6A)
            self._emit_op(0x2B, 0x03, 0x08)
            self._emit_op(0xA2)
            self._emit_op(0xA0)
            self._emit_op(0x21)
            self.code.extend(_uleb(acc))
            self._emit_op(0x20)
            self.code.extend(_uleb(i))
            self._emit_op(0x41)
            self.code.extend(_sleb(1))
            self._emit_op(0x6A)
            self._emit_op(0x21)
            self.code.extend(_uleb(i))
            self._emit_op(0x0C)
            self.code.extend(_uleb(0))
            self._emit_op(0x0B, 0x0B)
            self._emit_op(0x20)
            self.code.extend(_uleb(acc))
            return
        if name == "relu":
            if self.checked.type_of(args[0]) == TENSOR:
                raise NaluLangError("relu(tensor) is not supported on --target wasm yet.", hint="Use --target c, cpp, rust, js, or python.", phase="WASM")
            self._emit_expr(args[0], want_type=FLOAT)
            self._emit_op(0x44)
            self.code.extend(struct.pack("<d", 0.0))
            self._emit_op(0xA5)  # f64.max
            return
        if name == "sigmoid":
            if self.checked.type_of(args[0]) == TENSOR:
                raise NaluLangError("sigmoid(tensor) is not supported on --target wasm yet.", hint="Use --target c, cpp, rust, js, or python.", phase="WASM")
            self._emit_op(0x44)
            self.code.extend(struct.pack("<d", 1.0))
            self._emit_op(0x44)
            self.code.extend(struct.pack("<d", 1.0))
            self._emit_expr(args[0], want_type=FLOAT)
            self._emit_op(0x9A)
            self._emit_op(0x10)
            self.code.extend(_uleb(self.IMP_EXP))
            self._emit_op(0xA0)
            self._emit_op(0xA3)
            return
        if name == "mse":
            if self.checked.type_of(args[0]) == TENSOR:
                raise NaluLangError("mse(tensor, tensor) is not supported on --target wasm yet.", hint="Use --target c, cpp, rust, js, or python.", phase="WASM")
            d = self._alloc_local(W_F64)
            self._emit_expr(args[0], want_type=FLOAT)
            self._emit_expr(args[1], want_type=FLOAT)
            self._emit_op(0xA1)
            self._emit_op(0x22)
            self.code.extend(_uleb(d))
            self._emit_op(0x20)
            self.code.extend(_uleb(d))
            self._emit_op(0xA2)
            return
        if name == "abs":
            self._emit_expr(args[0], want_type=FLOAT)
            self._emit_op(0x99)
            return
        if name == "sqrt":
            self._emit_expr(args[0], want_type=FLOAT)
            self._emit_op(0x9F)
            return
        if name == "exp":
            self._emit_expr(args[0], want_type=FLOAT)
            self._emit_op(0x10)
            self.code.extend(_uleb(self.IMP_EXP))
            return
        if name == "log":
            self._emit_expr(args[0], want_type=FLOAT)
            self._emit_op(0x10)
            self.code.extend(_uleb(self.IMP_LOG))
            return
        if name in ("min", "max"):
            rt = self.checked.type_of(call)
            self._emit_expr(args[0], want_type=FLOAT)
            self._emit_expr(args[1], want_type=FLOAT)
            self._emit_op(0xA4 if name == "min" else 0xA5)
            if rt == INT:
                self._emit_op(0xB0)
            return
        if name == "float":
            self._emit_expr(args[0], want_type=FLOAT)
            return
        if name == "int":
            if self.checked.type_of(args[0]) == INT:
                self._emit_expr(args[0])
            else:
                self._emit_expr(args[0], want_type=FLOAT)
                self._emit_op(0xB0)  # i64.trunc_f64_s
            return

        if name in self.fn_indices:
            sig = self.checked.fn_sigs[name]
            for arg, pt in zip(args, sig.param_types):
                self._emit_expr(arg, want_type=pt)
            self._emit_op(0x10)
            self.code.extend(_uleb(self.fn_indices[name]))
            return

        raise NaluLangError(
            f"Built-in '{name}' is not supported on --target wasm yet.",
            hint="Use --target c, cpp, rust, js, or python for full tensor/store ops.",
            phase="WASM",
        )

    def _render_wat(self, imp_specs: list[tuple[str, tuple[int, ...], tuple[int, ...]]]) -> str:
        tname = {W_I32: "i32", W_I64: "i64", W_F64: "f64"}
        lines = ["(module ;; Generated by NaluLang v3 (WebAssembly 1.0)"]
        for iname, params, results in imp_specs:
            ps = " ".join(f"(param {tname[p]})" for p in params)
            rs = " ".join(f"(result {tname[r]})" for r in results)
            sig = " ".join(x for x in (ps, rs) if x)
            lines.append(f'  (import "env" "{iname}" (func ${iname} {sig}))')
        lines.append('  (memory (export "memory") 8)')
        for fn in self.checked.program.functions:
            sig = self.checked.fn_sigs[fn.name]
            ps = " ".join(f"(param ${p.name} {tname[self._wtype(p.type_name)]})" for p in fn.params)
            rs = "" if sig.return_type == VOID else f" (result {tname[self._wtype(sig.return_type)]})"
            if fn.name == "main":
                lines.append(f"  (func $nalu_u_main {ps}{rs} ;; compiled to binary .wasm)")
            else:
                lines.append(f'  (func ${fn.name} (export "{fn.name}") {ps}{rs} ;; compiled to binary .wasm)')
        lines.append('  (func $main (export "main") ;; entry point compiled to binary .wasm)')
        lines.append(")")
        return "\n".join(lines) + "\n"


def _render_wasm_loader(wasm_filename: str) -> str:
    return f"""// Generated by NaluLang v3 (WebAssembly ESM Runner)
import {{ readFileSync }} from "node:fs";
import {{ fileURLToPath }} from "node:url";
import {{ dirname, join }} from "node:path";

const wasmPath = join(dirname(fileURLToPath(import.meta.url)), {json.dumps(wasm_filename)});
const wasmBytes = readFileSync(wasmPath);

let memory = null;
let lineBuf = "";

function readWasmStr(ptr) {{
  const view = new DataView(memory.buffer);
  const len = view.getUint32(ptr, true);
  return new TextDecoder().decode(new Uint8Array(memory.buffer, ptr + 4, len));
}}

function fmtFloat(v) {{
  const clean = Object.is(v, -0) || v === 0 ? 0 : v;
  return clean.toFixed(6);
}}

const imports = {{
  env: {{
    print_i64(v) {{ lineBuf += String(v); }},
    print_f64(v) {{ lineBuf += fmtFloat(v); }},
    print_bool(v) {{ lineBuf += v ? "true" : "false"; }},
    print_str(ptr) {{ lineBuf += readWasmStr(ptr); }},
    print_space() {{ lineBuf += " "; }},
    print_nl() {{ console.log(lineBuf); lineBuf = ""; }},
    math_exp(x) {{ return Math.exp(x); }},
    math_log(x) {{ return Math.log(x); }},
    trap(ptr) {{
      process.stderr.write("NaluLang runtime error: " + readWasmStr(ptr) + "\\n");
      process.exit(1);
    }},
  }},
}};

const {{ instance }} = await WebAssembly.instantiate(wasmBytes, imports);
memory = instance.exports.memory;
if (typeof instance.exports.main === "function") {{
  instance.exports.main();
}}
"""


def emit_wasm(checked: CheckResult, *, name: str = "app") -> WasmArtifacts:
    """Compile a checked NaluLang program into real binary .wasm, .wat, and ESM loader."""
    return _WasmEmitter(checked).generate(name=name)
