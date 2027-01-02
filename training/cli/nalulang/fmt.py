"""Canonical zero-slop formatter for NaluLang (.nalu) preserving short human comments."""
from __future__ import annotations

from pathlib import Path
import re

from .ast_nodes import (
    AssertStmt,
    AssignStmt,
    BinaryOp,
    BoolLit,
    BreakStmt,
    Call,
    ContinueStmt,
    EnumDecl,
    EnumVariantExpr,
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
    NaluLangError,
    PrintStmt,
    Program,
    ReturnStmt,
    Stmt,
    StoreFindExpr,
    StoreSaveStmt,
    StrLit,
    StructDecl,
    StructLit,
    TENSOR,
    TrainStmt,
    UnaryOp,
    Var,
    WhileStmt,
)
from .parser import parse


def _split_comment(line: str) -> tuple[str, str]:
    """Split a line into (code_part, comment_part) without touching quotes."""
    in_q: str | None = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_q:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_q = ch
            i += 1
            continue
        if ch == "#":
            return line[:i].rstrip(), line[i:].rstrip()
        if ch == "/" and i + 1 < n and line[i + 1] == "/":
            before = line[:i].rstrip()
            if not before or not (before[-1].isalnum() or before[-1] in ")]_"):
                return before, line[i:].rstrip()
        i += 1
    return line.rstrip(), ""


def format_source(source: str) -> str:
    """Format valid .nalu source with clean 4-space indentation while keeping comments intact."""
    # Validate syntax first so fmt never corrupts broken files.
    parse(source)

    out: list[str] = []
    indent = 0
    blank_run = 0
    in_block_comment = False

    for raw in source.splitlines():
        stripped = raw.strip()
        if in_block_comment:
            out.append(("    " * indent) + stripped if stripped else "")
            if "*/" in stripped:
                after = stripped.split("*/", 1)[1].strip()
                in_block_comment = False
                if after:
                    opens, closes, _ = _scan_braces_outside_comments(after)
                    indent = max(0, indent + opens - closes)
            continue

        if not stripped:
            if out and blank_run == 0:
                out.append("")
                blank_run = 1
            continue
        blank_run = 0

        # Whole-line block comment start `/* ...`
        if stripped.startswith("/*"):
            out.append(("    " * indent) + stripped)
            if "*/" not in stripped[2:]:
                in_block_comment = True
            else:
                after = stripped.split("*/", 1)[1].strip()
                if after:
                    opens, closes, entered = _scan_braces_outside_comments(after)
                    indent = max(0, indent + opens - closes)
                    in_block_comment = entered
            continue

        code, comment = _split_comment(stripped)
        if not code:
            out.append(("    " * indent) + comment)
            continue

        # Dedent lines starting with `}`.
        leading_close = 0
        for ch in code:
            if ch == "}":
                leading_close += 1
            else:
                break
        line_indent = max(0, indent - leading_close)

        # Normalize internal spacing cleanly without touching strings or inline /*...*/.
        cleaned = _normalize_code_spacing(code)
        rendered = ("    " * line_indent) + cleaned
        if comment:
            rendered += "  " + comment
        out.append(rendered)

        opens, closes, entered = _scan_braces_outside_comments(code)
        indent = max(0, indent + opens - closes)
        in_block_comment = entered

    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + ("\n" if out else "")


def _scan_braces_outside_comments(code: str) -> tuple[int, int, bool]:
    """Count { and } ignoring strings and /* ... */ comments; returns (opens, closes, unclosed_block)."""
    opens = closes = 0
    in_q: str | None = None
    in_blk = False
    i = 0
    n = len(code)
    while i < n:
        ch = code[i]
        if in_blk:
            if ch == "*" and i + 1 < n and code[i + 1] == "/":
                in_blk = False
                i += 2
                continue
            i += 1
            continue
        if in_q:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = None
            i += 1
            continue
        if ch == "/" and i + 1 < n and code[i + 1] == "*":
            in_blk = True
            i += 2
            continue
        if ch in ('"', "'"):
            in_q = ch
        elif ch == "{":
            opens += 1
        elif ch == "}":
            closes += 1
        i += 1
    return opens, closes, in_blk


def _normalize_code_spacing(code: str) -> str:
    # Split out string literals and inline /* ... */ comments so neither is ever altered.
    parts = re.split(r'("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|/\*.*?\*/)', code)
    for idx in range(0, len(parts), 2):
        seg = parts[idx]
        seg = re.sub(r"[ \t]+", " ", seg)
        seg = re.sub(r"\s*,\s*", ", ", seg)
        seg = re.sub(r"\s*->\s*", " -> ", seg)
        seg = re.sub(r"\s*=>\s*", " => ", seg)
        seg = re.sub(r"\s+\{", " {", seg)
        seg = re.sub(r"\}\s*else", "} else", seg)
        parts[idx] = seg
    return "".join(parts).strip()


def format_file(path: str | Path, *, write: bool = False, check: bool = False) -> tuple[bool, str]:
    """Format a .nalu file; returns (changed, formatted_text)."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise NaluLangError(f"Could not find file '{path}'.", phase="Format")
    original = p.read_text(encoding="utf-8")
    formatted = format_source(original)
    changed = formatted != original
    if write and changed and not check:
        p.write_text(formatted, encoding="utf-8")
    return changed, formatted


# --- Clean AST pretty-printer for declarations (used by verifier & test_runner) ---


def _fmt_str(text: str) -> str:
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
        elif ch == "\0":
            out.append("\\0")
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\x{code:02x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _fmt_expr(e: Expr) -> str:
    if isinstance(e, IntLit):
        return str(e.value)
    if isinstance(e, FloatLit):
        s = repr(float(e.value))
        return s if ("." in s or "e" in s or "E" in s) else f"{s}.0"
    if isinstance(e, BoolLit):
        return "true" if e.value else "false"
    if isinstance(e, StrLit):
        return _fmt_str(e.value)
    if isinstance(e, Var):
        return e.name
    if isinstance(e, ListLit):
        return "[" + ", ".join(_fmt_expr(i) for i in e.items) + "]"
    if isinstance(e, StructLit):
        fs = ", ".join(f"{k}: {_fmt_expr(v)}" for k, v in e.fields)
        return f"{e.struct_name} {{ {fs} }}"
    if isinstance(e, EnumVariantExpr):
        return f"{e.enum_name}.{e.variant}"
    if isinstance(e, FieldExpr):
        return f"{_fmt_expr(e.target)}.{e.field}"
    if isinstance(e, IndexExpr):
        idxs = ", ".join(_fmt_expr(i) for i in e.indices)
        return f"{_fmt_expr(e.target)}[{idxs}]"
    if isinstance(e, UnaryOp):
        return f"(not {_fmt_expr(e.operand)})" if e.op == "not" else f"(-{_fmt_expr(e.operand)})"
    if isinstance(e, BinaryOp):
        return f"({_fmt_expr(e.left)} {e.op} {_fmt_expr(e.right)})"
    if isinstance(e, Call):
        return f"{e.name}({', '.join(_fmt_expr(a) for a in e.args)})"
    if isinstance(e, StoreFindExpr):
        return f"store {_fmt_expr(e.store_name)} find({_fmt_expr(e.query)})"
    if isinstance(e, MatchExpr):
        arms = ", ".join(
            f"{'_' if a.pattern is None else _fmt_expr(a.pattern)} => {_fmt_expr(a.value_expr)}"
            for a in e.arms
            if a.value_expr is not None
        )
        return f"match {_fmt_expr(e.subject)} {{ {arms} }}"
    return ""


def _fmt_stmts(stmts: tuple[Stmt, ...], indent: int = 1) -> list[str]:
    pad = "    " * indent
    lines: list[str] = []
    for s in stmts:
        if isinstance(s, LetStmt):
            if s.type_name == TENSOR:
                lines.append(f"{pad}tensor {s.name} = {_fmt_expr(s.value)}")
            elif s.type_name:
                lines.append(f"{pad}let {s.name}: {s.type_name} = {_fmt_expr(s.value)}")
            else:
                lines.append(f"{pad}let {s.name} = {_fmt_expr(s.value)}")
        elif isinstance(s, AssignStmt):
            lines.append(f"{pad}{s.name} {s.op} {_fmt_expr(s.value)}")
        elif isinstance(s, FieldAssignStmt):
            lines.append(f"{pad}{s.target}.{s.field} {s.op} {_fmt_expr(s.value)}")
        elif isinstance(s, IndexAssignStmt):
            idxs = ", ".join(_fmt_expr(i) for i in s.indices)
            lines.append(f"{pad}{s.target}[{idxs}] {s.op} {_fmt_expr(s.value)}")
        elif isinstance(s, IfStmt):
            lines.append(f"{pad}if {_fmt_expr(s.cond)} {{")
            lines.extend(_fmt_stmts(s.then_body, indent + 1))
            if s.else_body:
                lines.append(f"{pad}}} else {{")
                lines.extend(_fmt_stmts(s.else_body, indent + 1))
            lines.append(f"{pad}}}")
        elif isinstance(s, MatchStmt):
            lines.append(f"{pad}match {_fmt_expr(s.subject)} {{")
            for arm in s.arms:
                pat = "_" if arm.pattern is None else _fmt_expr(arm.pattern)
                lines.append(f"{pad}    {pat} => {{")
                lines.extend(_fmt_stmts(arm.body, indent + 2))
                lines.append(f"{pad}    }}")
            lines.append(f"{pad}}}")
        elif isinstance(s, ForStmt):
            lines.append(f"{pad}for {s.var} in {_fmt_expr(s.start)}..{_fmt_expr(s.end)} {{")
            lines.extend(_fmt_stmts(s.body, indent + 1))
            lines.append(f"{pad}}}")
        elif isinstance(s, WhileStmt):
            lines.append(f"{pad}while {_fmt_expr(s.cond)} {{")
            lines.extend(_fmt_stmts(s.body, indent + 1))
            lines.append(f"{pad}}}")
        elif isinstance(s, TrainStmt):
            lines.append(f"{pad}train {_fmt_expr(s.steps)} lr {_fmt_expr(s.lr)} {{")
            lines.extend(_fmt_stmts(s.body, indent + 1))
            lines.append(f"{pad}}}")
        elif isinstance(s, ReturnStmt):
            lines.append(f"{pad}return {_fmt_expr(s.value)}" if s.value is not None else f"{pad}return")
        elif isinstance(s, BreakStmt):
            lines.append(f"{pad}break")
        elif isinstance(s, ContinueStmt):
            lines.append(f"{pad}continue")
        elif isinstance(s, AssertStmt):
            if s.message is not None:
                lines.append(f"{pad}assert {_fmt_expr(s.cond)}, {_fmt_expr(s.message)}")
            else:
                lines.append(f"{pad}assert {_fmt_expr(s.cond)}")
        elif isinstance(s, PrintStmt):
            lines.append(f"{pad}print({', '.join(_fmt_expr(a) for a in s.args)})")
        elif isinstance(s, StoreSaveStmt):
            lines.append(f"{pad}store {_fmt_expr(s.store_name)} save({_fmt_expr(s.key)}, {_fmt_expr(s.value)})")
        elif isinstance(s, ExprStmt):
            lines.append(f"{pad}{_fmt_expr(s.expr)}")
    return lines


def format_program_decls(prog: Program) -> str:
    """Serialize all struct, enum, and function declarations from a Program AST."""
    lines: list[str] = []
    for en in prog.enums:
        lines.append(f"enum {en.name} {{ {', '.join(en.variants)} }}")
        lines.append("")
    for st in prog.structs:
        fs = ", ".join(f"{f.name}: {f.type_name}" for f in st.fields)
        lines.append(f"struct {st.name} {{ {fs} }}")
        lines.append("")
    for fn in prog.functions:
        prefix = "pure fn" if fn.is_pure else "fn"
        params = ", ".join(f"{p.name}: {p.type_name}" for p in fn.params)
        ret = f" -> {fn.return_type}" if fn.return_type else ""
        uses = f" uses [{', '.join(sorted(fn.effects))}]" if (not fn.is_pure and fn.effects is not None) else ""
        lines.append(f"{prefix} {fn.name}({params}){ret}{uses}")
        for req in fn.requires:
            lines.append(f"    requires {_fmt_expr(req)}")
        for ens in fn.ensures:
            lines.append(f"    ensures {_fmt_expr(ens)}")
        lines.append("{")
        lines.extend(_fmt_stmts(fn.body, 1))
        lines.append("}")
        lines.append("")
    return "\n".join(lines)
