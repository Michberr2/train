"""Recursive-descent parser for NaluLang v3 (.nalu)."""
from __future__ import annotations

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
    FieldDecl,
    FieldExpr,
    FloatLit,
    FnDecl,
    ForStmt,
    IfStmt,
    ImportDecl,
    IndexAssignStmt,
    IndexExpr,
    IntLit,
    LetStmt,
    ListLit,
    MatchArm,
    MatchExpr,
    MatchStmt,
    NaluLangError,
    Param,
    PrintStmt,
    Program,
    PropertyDecl,
    PropertyParam,
    ReturnStmt,
    Stmt,
    StoreFindExpr,
    StoreSaveStmt,
    StrLit,
    StructDecl,
    StructLit,
    TENSOR,
    TestDecl,
    TrainStmt,
    UnaryOp,
    VALID_EFFECTS,
    Var,
    WhileStmt,
)
from .lexer import Token, tokenize

_ASSIGN_OPS = {
    "ASSIGN": "=",
    "PLUSEQ": "+=",
    "MINUSEQ": "-=",
    "STAREQ": "*=",
    "SLASHEQ": "/=",
}


class _Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.pos = 0

    def cur(self) -> Token:
        return self.tokens[self.pos]

    def peek(self, offset: int = 1) -> Token:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def peek_non_nl(self, offset: int = 1) -> Token:
        idx = self.pos
        seen = 0
        while idx + 1 < len(self.tokens):
            idx += 1
            if self.tokens[idx].kind == "NEWLINE":
                continue
            seen += 1
            if seen == offset:
                return self.tokens[idx]
        return self.tokens[-1]

    def advance(self) -> Token:
        tok = self.tokens[self.pos]
        if self.pos < len(self.tokens) - 1:
            self.pos += 1
        return tok

    def skip_seps(self) -> None:
        while self.cur().kind in ("NEWLINE", "SEMI"):
            self.advance()

    def skip_newlines(self) -> None:
        while self.cur().kind == "NEWLINE":
            self.advance()

    def expect(self, kind: str, desc: str, hint: str = "") -> Token:
        tok = self.cur()
        if tok.kind != kind:
            got = "end of file" if tok.kind == "EOF" else f"'{tok.value}'"
            raise NaluLangError(
                f"Expected {desc}, but found {got}.",
                line=tok.line,
                col=tok.col,
                hint=hint,
                phase="Syntax",
            )
        return self.advance()

    def parse_program(self) -> Program:
        imports: list[ImportDecl] = []
        structs: list[StructDecl] = []
        enums: list[EnumDecl] = []
        functions: list[FnDecl] = []
        tests: list[TestDecl] = []
        properties: list[PropertyDecl] = []
        body: list[Stmt] = []
        self.skip_seps()
        while self.cur().kind != "EOF":
            tok = self.cur()
            if tok.kind == "FN":
                functions.append(self.parse_fn(is_pure=False))
            elif tok.kind == "IDENT" and tok.value == "pure" and self.peek().kind == "FN":
                self.advance()
                functions.append(self.parse_fn(is_pure=True))
            elif tok.kind == "IDENT" and tok.value == "import" and self.peek().kind == "STR":
                imports.append(self.parse_import())
            elif tok.kind == "IDENT" and tok.value == "struct" and self.peek().kind == "IDENT":
                structs.append(self.parse_struct())
            elif tok.kind == "IDENT" and tok.value == "enum" and self.peek().kind == "IDENT":
                enums.append(self.parse_enum())
            elif tok.kind == "IDENT" and tok.value == "test" and self.peek().kind == "STR":
                tests.append(self.parse_test())
            elif tok.kind == "IDENT" and tok.value == "property" and self.peek().kind == "STR":
                properties.append(self.parse_property())
            else:
                body.append(self.parse_stmt())
            self.skip_seps()
        return Program(
            functions=tuple(functions),
            body=tuple(body),
            imports=tuple(imports),
            structs=tuple(structs),
            enums=tuple(enums),
            tests=tuple(tests),
            properties=tuple(properties),
        )

    def parse_type_name(self) -> str:
        tok = self.cur()
        if tok.kind == "TENSOR":
            self.advance()
            return TENSOR
        if tok.kind == "IDENT":
            self.advance()
            return tok.value
        raise NaluLangError(
            f"Expected a type name, found '{tok.value}'.",
            line=tok.line,
            col=tok.col,
            hint="Use int, float, bool, str, tensor, or a declared struct/enum name.",
            phase="Syntax",
        )

    def parse_import(self) -> ImportDecl:
        tok = self.advance()
        path_tok = self.expect("STR", "a module path string", 'Example: import "math_utils.nalu"')
        return ImportDecl(tok.line, tok.col, path_tok.value)

    def parse_struct(self) -> StructDecl:
        tok = self.advance()
        name_tok = self.expect("IDENT", "a struct name", "Example: struct Point { x: float, y: float }")
        self.skip_newlines()
        self.expect("LBRACE", "'{' to start struct fields")
        fields: list[FieldDecl] = []
        self.skip_seps()
        while self.cur().kind not in ("RBRACE", "EOF"):
            f_tok = self.expect("IDENT", "a field name")
            self.expect("COLON", "':' before field type")
            t_name = self.parse_type_name()
            fields.append(FieldDecl(f_tok.line, f_tok.col, f_tok.value, t_name))
            if self.cur().kind == "COMMA":
                self.advance()
            self.skip_seps()
        self.expect("RBRACE", "'}' to close struct")
        return StructDecl(tok.line, tok.col, name_tok.value, tuple(fields))

    def parse_enum(self) -> EnumDecl:
        tok = self.advance()
        name_tok = self.expect("IDENT", "an enum name", "Example: enum Mode { Fast, Safe }")
        self.skip_newlines()
        self.expect("LBRACE", "'{' to start enum variants")
        variants: list[str] = []
        self.skip_seps()
        while self.cur().kind not in ("RBRACE", "EOF"):
            v_tok = self.expect("IDENT", "an enum variant name")
            variants.append(v_tok.value)
            if self.cur().kind == "COMMA":
                self.advance()
            self.skip_seps()
        self.expect("RBRACE", "'}' to close enum")
        return EnumDecl(tok.line, tok.col, name_tok.value, tuple(variants))

    def parse_test(self) -> TestDecl:
        tok = self.advance()
        name_tok = self.expect("STR", "a test name string", 'Example: test "math works" { assert 1 + 1 == 2 }')
        body = self.parse_block()
        return TestDecl(tok.line, tok.col, name_tok.value, body)

    def parse_property(self) -> PropertyDecl:
        tok = self.advance()
        name_tok = self.expect("STR", "a property name string")
        self.expect("LPAREN", "'(' before property parameters", 'Example: property "pos" (x: int in 0..100) { ... }')
        params: list[PropertyParam] = []
        self.skip_newlines()
        while self.cur().kind != "RPAREN":
            p_tok = self.expect("IDENT", "a property variable name")
            self.expect("COLON", "':' before parameter type")
            t_name = self.parse_type_name()
            self.expect("IN", "'in' followed by start..end range")
            start = self.parse_expr()
            self.expect("DOTDOT", "'..' in property range")
            end = self.parse_expr()
            params.append(PropertyParam(p_tok.line, p_tok.col, p_tok.value, t_name, start, end))
            self.skip_newlines()
            if self.cur().kind == "COMMA":
                self.advance()
                self.skip_newlines()
            else:
                break
        self.expect("RPAREN", "')'")
        body = self.parse_block()
        return PropertyDecl(tok.line, tok.col, name_tok.value, tuple(params), body)

    def parse_fn(self, *, is_pure: bool = False) -> FnDecl:
        fn_tok = self.expect("FN", "'fn'")
        name_tok = self.expect("IDENT", "a function name", "Example: fn predict(w: float, x: float) -> float { ... }")
        self.expect("LPAREN", "'('")
        params: list[Param] = []
        self.skip_newlines()
        while self.cur().kind != "RPAREN":
            p_tok = self.expect("IDENT", "a parameter name")
            self.expect("COLON", "':' before parameter type", "Example: x: float")
            t_name = self.parse_type_name()
            params.append(Param(p_tok.line, p_tok.col, p_tok.value, t_name))
            self.skip_newlines()
            if self.cur().kind == "COMMA":
                self.advance()
                self.skip_newlines()
            else:
                break
        self.expect("RPAREN", "')'")
        ret_type: str | None = None
        if self.cur().kind == "ARROW":
            self.advance()
            ret_type = self.parse_type_name()

        effects: frozenset[str] | None = frozenset() if is_pure else None
        requires: list[Expr] = []
        ensures: list[Expr] = []

        # Parse optional `uses [...]`, `requires <expr>`, `ensures <expr>` clauses.
        while True:
            self.skip_newlines()
            cur = self.cur()
            if cur.kind == "IDENT" and cur.value == "uses":
                if is_pure:
                    raise NaluLangError(
                        "A 'pure fn' cannot also declare 'uses [...]'.",
                        line=cur.line,
                        col=cur.col,
                        hint="Remove 'pure' if this function performs side effects.",
                        phase="Syntax",
                    )
                self.advance()
                self.expect("LBRACKET", "'[' after 'uses'", "Example: uses [io, store]")
                eff_list: set[str] = set()
                self.skip_newlines()
                while self.cur().kind != "RBRACKET":
                    etok = self.cur()
                    if etok.kind in ("IDENT", "STORE"):
                        self.advance()
                        ename = etok.value
                    else:
                        raise NaluLangError(
                            f"Expected an effect name inside uses [...], found '{etok.value}'.",
                            line=etok.line,
                            col=etok.col,
                            hint=f"Valid effects: {', '.join(sorted(VALID_EFFECTS))}.",
                            phase="Syntax",
                        )
                    if ename not in VALID_EFFECTS:
                        raise NaluLangError(
                            f"Unknown effect '{ename}'.",
                            line=etok.line,
                            col=etok.col,
                            hint=f"Valid effects: {', '.join(sorted(VALID_EFFECTS))}.",
                            phase="Syntax",
                        )
                    eff_list.add(ename)
                    self.skip_newlines()
                    if self.cur().kind == "COMMA":
                        self.advance()
                        self.skip_newlines()
                    else:
                        break
                self.expect("RBRACKET", "']'")
                effects = frozenset(eff_list)
                continue
            if cur.kind == "IDENT" and cur.value == "requires":
                self.advance()
                requires.append(self.parse_expr())
                continue
            if cur.kind == "IDENT" and cur.value == "ensures":
                self.advance()
                ensures.append(self.parse_expr())
                continue
            break

        body = self.parse_block()
        return FnDecl(
            fn_tok.line,
            fn_tok.col,
            name_tok.value,
            tuple(params),
            ret_type,
            body,
            is_pure=is_pure,
            effects=effects,
            requires=tuple(requires),
            ensures=tuple(ensures),
        )

    def parse_block(self) -> tuple[Stmt, ...]:
        self.skip_newlines()
        self.expect("LBRACE", "'{' to start a block")
        stmts: list[Stmt] = []
        self.skip_seps()
        while self.cur().kind not in ("RBRACE", "EOF"):
            if self.cur().kind == "FN":
                tok = self.cur()
                raise NaluLangError(
                    "Functions must be written at the top level, not inside another block.",
                    line=tok.line,
                    col=tok.col,
                    hint="Move this 'fn ...' definition outside the curly braces.",
                    phase="Syntax",
                )
            stmts.append(self.parse_stmt())
            self.skip_seps()
        self.expect("RBRACE", "'}' to close the block")
        return tuple(stmts)

    def parse_stmt(self) -> Stmt:
        tok = self.cur()
        kind = tok.kind
        if kind == "LET":
            return self.parse_let()
        if kind == "TENSOR":
            return self.parse_tensor_decl()
        if kind == "IF":
            return self.parse_if()
        if kind == "MATCH":
            return self.parse_match_stmt()
        if kind == "FOR":
            return self.parse_for()
        if kind == "WHILE":
            return self.parse_while()
        if kind == "TRAIN":
            return self.parse_train()
        if kind == "RETURN":
            return self.parse_return()
        if kind == "BREAK":
            self.advance()
            return BreakStmt(tok.line, tok.col)
        if kind == "CONTINUE":
            self.advance()
            return ContinueStmt(tok.line, tok.col)
        if kind == "ASSERT":
            return self.parse_assert()
        if kind == "PRINT":
            return self.parse_print()
        if kind == "STORE":
            return self.parse_store_stmt()

        # Assignment, field assignment (`p.x = ...`), or indexed assignment (`a[i] = ...`).
        if kind == "IDENT":
            if self.peek().kind in _ASSIGN_OPS:
                name_tok = self.advance()
                op = _ASSIGN_OPS[self.advance().kind]
                val = self.parse_expr()
                return AssignStmt(name_tok.line, name_tok.col, name_tok.value, op, val)
            if self.peek().kind == "DOT" and self.peek(2).kind == "IDENT" and self.peek(3).kind in _ASSIGN_OPS:
                name_tok = self.advance()
                self.advance()  # '.'
                field_tok = self.advance()
                op = _ASSIGN_OPS[self.advance().kind]
                val = self.parse_expr()
                return FieldAssignStmt(name_tok.line, name_tok.col, name_tok.value, field_tok.value, op, val)
            if self.peek().kind == "LBRACKET":
                saved = self.pos
                name_tok = self.advance()
                indices = self.parse_index_args()
                if self.cur().kind in _ASSIGN_OPS:
                    op = _ASSIGN_OPS[self.advance().kind]
                    val = self.parse_expr()
                    return IndexAssignStmt(name_tok.line, name_tok.col, name_tok.value, indices, op, val)
                self.pos = saved

        expr = self.parse_expr()
        return ExprStmt(expr.line, expr.col, expr)

    def parse_let(self) -> LetStmt:
        tok = self.expect("LET", "'let'")
        name_tok = self.expect("IDENT", "a variable name", "Example: let lr: float = 0.01")
        t_name: str | None = None
        if self.cur().kind == "COLON":
            self.advance()
            t_name = self.parse_type_name()
        self.expect("ASSIGN", "'='", "Assign a starting value, e.g. let x = 0")
        val = self.parse_expr()
        return LetStmt(tok.line, tok.col, name_tok.value, t_name, val)

    def parse_tensor_decl(self) -> LetStmt:
        tok = self.expect("TENSOR", "'tensor'")
        name_tok = self.expect("IDENT", "a tensor name", "Example: tensor w = zeros(4, 4)")
        self.expect("ASSIGN", "'='", "Example: tensor w = zeros(4, 4)")
        val = self.parse_expr()
        return LetStmt(tok.line, tok.col, name_tok.value, TENSOR, val)

    def parse_if(self) -> IfStmt:
        tok = self.expect("IF", "'if'")
        cond = self.parse_expr()
        then_body = self.parse_block()
        else_body: tuple[Stmt, ...] = ()
        self.skip_newlines()
        if self.cur().kind == "ELSE":
            self.advance()
            self.skip_newlines()
            if self.cur().kind == "IF":
                else_body = (self.parse_if(),)
            else:
                else_body = self.parse_block()
        return IfStmt(tok.line, tok.col, cond, then_body, else_body)

    def _parse_match_arms(self, *, as_expr: bool) -> tuple[MatchArm, ...]:
        self.skip_newlines()
        self.expect("LBRACE", "'{' to start match arms")
        arms: list[MatchArm] = []
        self.skip_seps()
        while self.cur().kind not in ("RBRACE", "EOF"):
            arm_tok = self.cur()
            if arm_tok.kind == "IDENT" and arm_tok.value == "_":
                self.advance()
                pat: Expr | None = None
            else:
                pat = self.parse_expr()
            self.expect("FAT_ARROW", "'=>' after match pattern", "Example: Mode.Fast => 1")
            self.skip_newlines()
            if as_expr:
                val = self.parse_expr()
                arms.append(MatchArm(arm_tok.line, arm_tok.col, pat, (), val))
            elif self.cur().kind == "LBRACE":
                stmts = self.parse_block()
                arms.append(MatchArm(arm_tok.line, arm_tok.col, pat, stmts, None))
            else:
                stmt = self.parse_stmt()
                arms.append(MatchArm(arm_tok.line, arm_tok.col, pat, (stmt,), None))
            if self.cur().kind == "COMMA":
                self.advance()
            self.skip_seps()
        self.expect("RBRACE", "'}' to close match")
        return tuple(arms)

    def parse_match_stmt(self) -> MatchStmt:
        tok = self.expect("MATCH", "'match'")
        subject = self.parse_expr()
        arms = self._parse_match_arms(as_expr=False)
        return MatchStmt(tok.line, tok.col, subject, arms)

    def parse_match_expr(self) -> MatchExpr:
        tok = self.expect("MATCH", "'match'")
        subject = self.parse_expr()
        arms = self._parse_match_arms(as_expr=True)
        return MatchExpr(tok.line, tok.col, subject, arms)

    def parse_for(self) -> ForStmt:
        tok = self.expect("FOR", "'for'")
        var_tok = self.expect("IDENT", "a loop variable name", "Example: for i in 0..10 { ... }")
        self.expect("IN", "'in'", "Example: for i in 0..10 { ... }")
        start = self.parse_expr()
        self.expect("DOTDOT", "'..'", "Use start..end for ranges, e.g. for i in 0..n { ... }")
        end = self.parse_expr()
        body = self.parse_block()
        return ForStmt(tok.line, tok.col, var_tok.value, start, end, body)

    def parse_while(self) -> WhileStmt:
        tok = self.expect("WHILE", "'while'")
        cond = self.parse_expr()
        body = self.parse_block()
        return WhileStmt(tok.line, tok.col, cond, body)

    def parse_train(self) -> TrainStmt:
        tok = self.expect("TRAIN", "'train'")
        steps = self.parse_expr()
        lr_kw = self.cur()
        if lr_kw.kind != "IDENT" or lr_kw.value != "lr":
            raise NaluLangError(
                "Expected 'lr' after step count in train loop.",
                line=lr_kw.line,
                col=lr_kw.col,
                hint="Write training loops like: train 1000 lr 0.01 { ... }",
                phase="Syntax",
            )
        self.advance()
        rate = self.parse_expr()
        body = self.parse_block()
        return TrainStmt(tok.line, tok.col, steps, rate, body)

    def parse_return(self) -> ReturnStmt:
        tok = self.expect("RETURN", "'return'")
        if self.cur().kind in ("NEWLINE", "SEMI", "RBRACE", "EOF"):
            return ReturnStmt(tok.line, tok.col, None)
        return ReturnStmt(tok.line, tok.col, self.parse_expr())

    def parse_assert(self) -> AssertStmt:
        tok = self.expect("ASSERT", "'assert'")
        cond = self.parse_expr()
        msg: Expr | None = None
        if self.cur().kind == "COMMA":
            self.advance()
            msg = self.parse_expr()
        return AssertStmt(tok.line, tok.col, cond, msg)

    def parse_print(self) -> PrintStmt:
        tok = self.expect("PRINT", "'print'")
        args = self.parse_call_args()
        return PrintStmt(tok.line, tok.col, args)

    def parse_store_stmt(self) -> Stmt:
        tok = self.expect("STORE", "'store'")
        name = self.parse_expr()
        action = self.cur()
        if action.kind == "IDENT" and action.value == "save":
            self.advance()
            args = self.parse_call_args()
            if len(args) != 2:
                raise NaluLangError(
                    "store save(...) takes exactly 2 arguments: key and value.",
                    line=action.line,
                    col=action.col,
                    hint='Example: store "docs" save("welcome", "Hello from Nalu")',
                    phase="Syntax",
                )
            return StoreSaveStmt(tok.line, tok.col, name, args[0], args[1])
        if action.kind == "IDENT" and action.value == "find":
            self.advance()
            args = self.parse_call_args()
            if len(args) != 1:
                raise NaluLangError(
                    "store find(...) takes exactly 1 argument: the search query.",
                    line=action.line,
                    col=action.col,
                    hint='Example: let hit = store "docs" find("welcome")',
                    phase="Syntax",
                )
            return ExprStmt(tok.line, tok.col, StoreFindExpr(tok.line, tok.col, name, args[0]))
        raise NaluLangError(
            f"Expected 'save(...)' or 'find(...)' after store name, found '{action.value}'.",
            line=action.line,
            col=action.col,
            hint='Use: store "docs" save(key, value) or store "docs" find(query)',
            phase="Syntax",
        )

    # --- Expressions (precedence climbing) ---

    def parse_expr(self) -> Expr:
        return self.parse_or()

    def parse_or(self) -> Expr:
        left = self.parse_and()
        while self.cur().kind == "OR":
            tok = self.advance()
            left = BinaryOp(tok.line, tok.col, "or", left, self.parse_and())
        return left

    def parse_and(self) -> Expr:
        left = self.parse_equality()
        while self.cur().kind == "AND":
            tok = self.advance()
            left = BinaryOp(tok.line, tok.col, "and", left, self.parse_equality())
        return left

    def parse_equality(self) -> Expr:
        left = self.parse_compare()
        while self.cur().kind in ("EQ", "NEQ"):
            tok = self.advance()
            left = BinaryOp(tok.line, tok.col, tok.value, left, self.parse_compare())
        return left

    def parse_compare(self) -> Expr:
        left = self.parse_add()
        while self.cur().kind in ("LT", "LE", "GT", "GE"):
            tok = self.advance()
            left = BinaryOp(tok.line, tok.col, tok.value, left, self.parse_add())
        return left

    def parse_add(self) -> Expr:
        left = self.parse_mul()
        while self.cur().kind in ("PLUS", "MINUS"):
            tok = self.advance()
            left = BinaryOp(tok.line, tok.col, tok.value, left, self.parse_mul())
        return left

    def parse_mul(self) -> Expr:
        left = self.parse_unary()
        while self.cur().kind in ("STAR", "SLASH", "FLOOR_DIV", "PERCENT"):
            tok = self.advance()
            left = BinaryOp(tok.line, tok.col, tok.value, left, self.parse_unary())
        return left

    def parse_unary(self) -> Expr:
        tok = self.cur()
        if tok.kind == "MINUS":
            self.advance()
            return UnaryOp(tok.line, tok.col, "-", self.parse_unary())
        if tok.kind in ("NOT", "BANG"):
            self.advance()
            return UnaryOp(tok.line, tok.col, "not", self.parse_unary())
        return self.parse_postfix()

    def parse_postfix(self) -> Expr:
        expr = self.parse_primary()
        while True:
            if self.cur().kind == "LBRACKET":
                tok = self.cur()
                indices = self.parse_index_args()
                expr = IndexExpr(tok.line, tok.col, expr, indices)
            elif self.cur().kind == "DOT":
                tok = self.advance()
                f_tok = self.expect("IDENT", "a field or variant name after '.'")
                expr = FieldExpr(tok.line, tok.col, expr, f_tok.value)
            else:
                break
        return expr

    def parse_primary(self) -> Expr:
        tok = self.cur()
        if tok.kind == "INT":
            self.advance()
            return IntLit(tok.line, tok.col, int(tok.value))
        if tok.kind == "FLOAT":
            self.advance()
            return FloatLit(tok.line, tok.col, float(tok.value))
        if tok.kind == "TRUE":
            self.advance()
            return BoolLit(tok.line, tok.col, True)
        if tok.kind == "FALSE":
            self.advance()
            return BoolLit(tok.line, tok.col, False)
        if tok.kind == "STR":
            self.advance()
            return StrLit(tok.line, tok.col, tok.value)
        if tok.kind == "MATCH":
            return self.parse_match_expr()
        if tok.kind == "LBRACKET":
            return self.parse_list_lit()
        if tok.kind == "LPAREN":
            self.advance()
            self.skip_newlines()
            expr = self.parse_expr()
            self.skip_newlines()
            self.expect("RPAREN", "')'")
            return expr
        if tok.kind == "STORE":
            return self.parse_store_find_expr()
        if tok.kind == "IDENT":
            self.advance()
            if self.cur().kind == "LPAREN":
                args = self.parse_call_args()
                return Call(tok.line, tok.col, tok.value, args)
            if self.cur().kind == "COLONCOLON":
                self.advance()
                v_tok = self.expect("IDENT", "an enum variant name after '::'")
                return EnumVariantExpr(tok.line, tok.col, tok.value, v_tok.value)
            # Struct literal `Point { x: 1.0, y: 2.0 }` (unambiguous: `{ IDENT : ... }`).
            if (
                self.cur().kind == "LBRACE"
                and self.peek_non_nl(1).kind == "IDENT"
                and self.peek_non_nl(2).kind == "COLON"
            ):
                return self.parse_struct_lit(tok)
            return Var(tok.line, tok.col, tok.value)

        got = "end of file" if tok.kind == "EOF" else f"'{tok.value}'"
        raise NaluLangError(
            f"Expected a value or expression, but found {got}.",
            line=tok.line,
            col=tok.col,
            hint="Check for missing values, extra operators, or typos.",
            phase="Syntax",
        )

    def parse_struct_lit(self, name_tok: Token) -> StructLit:
        self.expect("LBRACE", "'{'")
        fields: list[tuple[str, Expr]] = []
        self.skip_newlines()
        while self.cur().kind not in ("RBRACE", "EOF"):
            f_tok = self.expect("IDENT", "a field name")
            self.expect("COLON", "':' after field name")
            val = self.parse_expr()
            fields.append((f_tok.value, val))
            self.skip_newlines()
            if self.cur().kind == "COMMA":
                self.advance()
                self.skip_newlines()
            else:
                break
        self.expect("RBRACE", "'}'")
        return StructLit(name_tok.line, name_tok.col, name_tok.value, tuple(fields))

    def parse_store_find_expr(self) -> StoreFindExpr:
        tok = self.expect("STORE", "'store'")
        name = self.parse_expr()
        action = self.cur()
        if action.kind != "IDENT" or action.value != "find":
            raise NaluLangError(
                "Only store ... find(query) returns a value.",
                line=action.line,
                col=action.col,
                hint='Example: let hit = store "docs" find("shipping")',
                phase="Syntax",
            )
        self.advance()
        args = self.parse_call_args()
        if len(args) != 1:
            raise NaluLangError(
                "store find(...) takes exactly 1 argument: the search query.",
                line=action.line,
                col=action.col,
                phase="Syntax",
            )
        return StoreFindExpr(tok.line, tok.col, name, args[0])

    def parse_list_lit(self) -> ListLit:
        tok = self.expect("LBRACKET", "'['")
        items: list[Expr] = []
        self.skip_newlines()
        while self.cur().kind != "RBRACKET":
            items.append(self.parse_expr())
            self.skip_newlines()
            if self.cur().kind == "COMMA":
                self.advance()
                self.skip_newlines()
            else:
                break
        self.expect("RBRACKET", "']'")
        return ListLit(tok.line, tok.col, tuple(items))

    def parse_call_args(self) -> tuple[Expr, ...]:
        self.expect("LPAREN", "'('")
        args: list[Expr] = []
        self.skip_newlines()
        while self.cur().kind != "RPAREN":
            args.append(self.parse_expr())
            self.skip_newlines()
            if self.cur().kind == "COMMA":
                self.advance()
                self.skip_newlines()
            else:
                break
        self.expect("RPAREN", "')'")
        return tuple(args)

    def parse_index_args(self) -> tuple[Expr, ...]:
        self.expect("LBRACKET", "'['")
        indices: list[Expr] = []
        self.skip_newlines()
        indices.append(self.parse_expr())
        self.skip_newlines()
        if self.cur().kind == "COMMA":
            self.advance()
            self.skip_newlines()
            indices.append(self.parse_expr())
            self.skip_newlines()
        self.expect("RBRACKET", "']'")
        return tuple(indices)


def parse(source: str) -> Program:
    """Tokenize and parse NaluLang source into a Program AST."""
    return _Parser(tokenize(source)).parse_program()
