"""Static type checker, contract checker, and typed side-effect analyzer for NaluLang v3."""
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
    FnSig,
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
    NaluLangError,
    PrintStmt,
    Program,
    PropertyDecl,
    ReturnStmt,
    STR,
    Stmt,
    StoreFindExpr,
    StoreSaveStmt,
    StrLit,
    StructLit,
    TENSOR,
    TestDecl,
    TrainStmt,
    UnaryOp,
    VALID_TYPES,
    VOID,
    Var,
    WhileStmt,
)

_NUMERIC = frozenset({INT, FLOAT})


def _is_numeric(t: str) -> bool:
    return t in _NUMERIC


class _Checker:
    def __init__(self, program: Program) -> None:
        self.program = program
        self.result = CheckResult(program=program)
        self.scopes: list[dict[str, str]] = []
        self.current_fn: str = "__main__"
        self.current_fn_decl: FnDecl | None = None
        self.expected_return: str | None = VOID
        self.inferred_return: str | None = None
        self.loop_depth = 0
        self.fn_direct_effects: dict[str, set[str]] = {}
        self.fn_calls: dict[str, set[str]] = {}

    def _valid_type(self, name: str, line: int, col: int) -> None:
        if name in VALID_TYPES or name in self.result.structs or name in self.result.enums:
            return
        known = sorted(VALID_TYPES | set(self.result.structs) | set(self.result.enums))
        raise NaluLangError(
            f"Unknown type '{name}'.",
            line=line,
            col=col,
            hint=f"Use one of: {', '.join(known)}.",
            phase="Type check",
        )

    def check(self) -> CheckResult:
        # 1. Register structs & enums first.
        for st in self.program.structs:
            if st.name in VALID_TYPES or st.name in self.result.structs or st.name in self.result.enums:
                raise NaluLangError(f"Type '{st.name}' is already defined.", line=st.line, col=st.col, phase="Type check")
            if not st.fields:
                raise NaluLangError(f"Struct '{st.name}' must have at least one field.", line=st.line, col=st.col, phase="Type check")
            seen_f: set[str] = set()
            for f in st.fields:
                if f.name in seen_f:
                    raise NaluLangError(f"Duplicate field '{f.name}' in struct '{st.name}'.", line=f.line, col=f.col, phase="Type check")
                seen_f.add(f.name)
            self.result.structs[st.name] = st

        for en in self.program.enums:
            if en.name in VALID_TYPES or en.name in self.result.structs or en.name in self.result.enums:
                raise NaluLangError(f"Type '{en.name}' is already defined.", line=en.line, col=en.col, phase="Type check")
            if not en.variants:
                raise NaluLangError(f"Enum '{en.name}' must have at least one variant.", line=en.line, col=en.col, phase="Type check")
            if len(set(en.variants)) != len(en.variants):
                raise NaluLangError(f"Enum '{en.name}' has duplicate variant names.", line=en.line, col=en.col, phase="Type check")
            self.result.enums[en.name] = en

        for st in self.program.structs:
            for f in st.fields:
                self._valid_type(f.type_name, f.line, f.col)
                if f.type_name == TENSOR:
                    self.result.uses_tensor = True

        # Detect direct and mutual struct recursion cycles (e.g. A -> B -> A).
        visited_s: set[str] = set()
        visiting_s: list[str] = []

        def _check_struct_cycle(name: str) -> None:
            if name in visited_s:
                return
            if name in visiting_s:
                idx = visiting_s.index(name)
                chain = " -> ".join(visiting_s[idx:] + [name])
                st_node = self.result.structs[name]
                raise NaluLangError(
                    f"Recursive struct cycle detected: {chain}.",
                    line=st_node.line,
                    col=st_node.col,
                    hint="Structs cannot contain themselves directly or through another struct.",
                    phase="Type check",
                )
            visiting_s.append(name)
            for f in self.result.structs[name].fields:
                if f.type_name in self.result.structs:
                    _check_struct_cycle(f.type_name)
            visiting_s.pop()
            visited_s.add(name)

        for st in self.program.structs:
            _check_struct_cycle(st.name)

        # 2. Register all function signatures.
        for fn in self.program.functions:
            if fn.name in self.result.fn_sigs:
                raise NaluLangError(
                    f"Function '{fn.name}' is already defined.",
                    line=fn.line,
                    col=fn.col,
                    hint="Give each function its own unique name.",
                    phase="Type check",
                )
            for p in fn.params:
                self._valid_type(p.type_name, p.line, p.col)
            if fn.return_type is not None:
                self._valid_type(fn.return_type, fn.line, fn.col)
            self.result.fn_sigs[fn.name] = FnSig(
                name=fn.name,
                param_types=tuple(p.type_name for p in fn.params),
                return_type=fn.return_type or VOID,
                effects=fn.effects,
            )
            self.fn_direct_effects[fn.name] = set()
            self.fn_calls[fn.name] = set()
            if any(p.type_name == TENSOR for p in fn.params) or fn.return_type == TENSOR:
                self.result.uses_tensor = True

        # 3. Check each function body + contracts.
        for fn in self.program.functions:
            self._check_fn(fn)

        # 4. Transitive typed side-effect verification (`pure fn` & `uses [...]`).
        self._verify_effects()

        # 5. Check top-level body, test blocks, and property blocks.
        self.current_fn = "__main__"
        self.current_fn_decl = None
        self.expected_return = VOID
        self.inferred_return = None
        self.result.mutated_vars.setdefault("__main__", set())
        self.scopes = [{}]
        for stmt in self.program.body:
            self._check_stmt(stmt)
        self.scopes.pop()

        for td in self.program.tests:
            self._check_test(td)
        for pd in self.program.properties:
            self._check_property(pd)

        return self.result

    def _record_effect(self, eff: str, line: int, col: int, via: str) -> None:
        if self.current_fn in self.fn_direct_effects:
            self.fn_direct_effects[self.current_fn].add(eff)
        decl = self.current_fn_decl
        if decl is not None and decl.effects is not None and eff not in decl.effects:
            if decl.is_pure:
                raise NaluLangError(
                    f"Pure function '{decl.name}' cannot use side effect '{eff}' (via {via}).",
                    line=line,
                    col=col,
                    hint=f"Remove {via} or replace 'pure fn' with 'fn ... uses [{eff}]'.",
                    phase="Effect check",
                )
            declared = ", ".join(sorted(decl.effects)) or "none"
            raise NaluLangError(
                f"Function '{decl.name}' uses effect '{eff}' (via {via}), which is not in uses [{declared}].",
                line=line,
                col=col,
                hint=f"Add '{eff}' to the function's uses [...] list.",
                phase="Effect check",
            )

    def _verify_effects(self) -> None:
        # Compute transitive closure of effects for every function.
        inferred: dict[str, set[str]] = {k: set(v) for k, v in self.fn_direct_effects.items()}
        changed = True
        while changed:
            changed = False
            for fn_name, callees in self.fn_calls.items():
                for callee in callees:
                    callee_effs = inferred.get(callee, set())
                    sig = self.result.fn_sigs.get(callee)
                    if sig and sig.effects is not None:
                        callee_effs = callee_effs | set(sig.effects)
                    before = len(inferred[fn_name])
                    inferred[fn_name] |= callee_effs
                    if len(inferred[fn_name]) != before:
                        changed = True

        for fn in self.program.functions:
            self.result.fn_sigs[fn.name].inferred_effects = frozenset(inferred[fn.name])
            if fn.effects is not None:
                disallowed = sorted(inferred[fn.name] - set(fn.effects))
                if disallowed:
                    effs = ", ".join(disallowed)
                    if fn.is_pure:
                        raise NaluLangError(
                            f"Pure function '{fn.name}' transitively performs side effect(s): {effs}.",
                            line=fn.line,
                            col=fn.col,
                            hint=f"Call only pure functions from '{fn.name}', or declare 'uses [{effs}]'.",
                            phase="Effect check",
                        )
                    raise NaluLangError(
                        f"Function '{fn.name}' transitively performs undeclared effect(s): {effs}.",
                        line=fn.line,
                        col=fn.col,
                        hint=f"Add {effs} to '{fn.name}' uses [...].",
                        phase="Effect check",
                    )

    def _check_fn(self, fn: FnDecl) -> None:
        self.current_fn = fn.name
        self.current_fn_decl = fn
        self.expected_return = fn.return_type
        self.inferred_return = None
        self.result.mutated_vars.setdefault(fn.name, set())
        scope: dict[str, str] = {}
        for p in fn.params:
            if p.name in scope:
                raise NaluLangError(
                    f"Duplicate parameter '{p.name}' in function '{fn.name}'.",
                    line=p.line,
                    col=p.col,
                    phase="Type check",
                )
            scope[p.name] = p.type_name
        self.scopes = [scope]

        # Check `requires` preconditions in parameter scope.
        for req in fn.requires:
            rt = self._check_expr(req)
            if rt != BOOL:
                raise NaluLangError(
                    f"'requires' precondition in '{fn.name}' must be true/false (bool), got {rt}.",
                    line=req.line,
                    col=req.col,
                    phase="Contract check",
                )

        for stmt in fn.body:
            self._check_stmt(stmt)

        final_ret = fn.return_type if fn.return_type is not None else (self.inferred_return or VOID)
        self.result.fn_sigs[fn.name].return_type = final_ret

        # Check `ensures` postconditions with `result` bound to the return type.
        if fn.ensures:
            if final_ret == VOID:
                raise NaluLangError(
                    f"Function '{fn.name}' has an 'ensures' contract but returns nothing (void).",
                    line=fn.ensures[0].line,
                    col=fn.ensures[0].col,
                    hint="Add a return type such as `-> float` or `-> int`.",
                    phase="Contract check",
                )
            self.scopes.append({"result": final_ret})
            for ens in fn.ensures:
                et = self._check_expr(ens)
                if et != BOOL:
                    raise NaluLangError(
                        f"'ensures' postcondition in '{fn.name}' must be true/false (bool), got {et}.",
                        line=ens.line,
                        col=ens.col,
                        phase="Contract check",
                    )
            self.scopes.pop()

        self.scopes.pop()
        self.current_fn_decl = None

    def _check_test(self, td: TestDecl) -> None:
        self.current_fn = f"__test_{td.name}"
        self.current_fn_decl = None
        self.expected_return = VOID
        self.result.mutated_vars.setdefault(self.current_fn, set())
        self.scopes = [{}]
        for s in td.body:
            self._check_stmt(s)
        self.scopes.pop()

    def _check_property(self, pd: PropertyDecl) -> None:
        self.current_fn = f"__prop_{pd.name}"
        self.current_fn_decl = None
        self.expected_return = VOID
        self.result.mutated_vars.setdefault(self.current_fn, set())
        scope: dict[str, str] = {}
        self.scopes = [scope]
        for p in pd.params:
            if p.type_name not in (INT, FLOAT):
                raise NaluLangError(
                    f"Property parameter '{p.name}' must be int or float, got {p.type_name}.",
                    line=p.line,
                    col=p.col,
                    phase="Type check",
                )
            st = self._check_expr(p.start)
            et = self._check_expr(p.end)
            if not (_is_numeric(st) and _is_numeric(et)):
                raise NaluLangError(
                    f"Property range for '{p.name}' must use numbers.",
                    line=p.line,
                    col=p.col,
                    phase="Type check",
                )
            scope[p.name] = p.type_name
        for s in pd.body:
            self._check_stmt(s)
        self.scopes.pop()

    def _lookup(self, name: str) -> str | None:
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        return None

    def _mark_mutated(self, name: str) -> None:
        self.result.mutated_vars.setdefault(self.current_fn, set()).add(name)

    def _check_match_pattern(self, pat: Expr, subj_t: str) -> str:
        # Allow bare enum variant names inside match arms (e.g. `Fast => ...`).
        if subj_t in self.result.enums and isinstance(pat, Var):
            en = self.result.enums[subj_t]
            if pat.name in en.variants:
                self.result.expr_types[id(pat)] = subj_t
                return subj_t
        pt = self._check_expr(pat)
        if pt != subj_t and not (_is_numeric(pt) and _is_numeric(subj_t)):
            raise NaluLangError(
                f"Match pattern has type {pt}, which does not match {subj_t}.",
                line=pat.line,
                col=pat.col,
                phase="Type check",
            )
        return pt

    def _check_match_exhaustiveness(self, subj_t: str, arms: tuple[MatchArm, ...], line: int, col: int) -> None:
        has_wildcard = any(a.pattern is None for a in arms)
        if subj_t in self.result.enums and not has_wildcard:
            en = self.result.enums[subj_t]
            covered: set[str] = set()
            for arm in arms:
                if isinstance(arm.pattern, EnumVariantExpr) and arm.pattern.enum_name == subj_t:
                    covered.add(arm.pattern.variant)
                elif isinstance(arm.pattern, FieldExpr) and isinstance(arm.pattern.target, Var) and arm.pattern.target.name == subj_t:
                    covered.add(arm.pattern.field)
                elif isinstance(arm.pattern, Var) and arm.pattern.name in en.variants:
                    covered.add(arm.pattern.name)
            missing = [v for v in en.variants if v not in covered]
            if missing:
                raise NaluLangError(
                    f"Non-exhaustive match on enum '{subj_t}': missing {', '.join(missing)}.",
                    line=line,
                    col=col,
                    hint="Handle every variant or add a `_ => ...` fallback arm.",
                    phase="Type check",
                )

    def _check_stmt(self, stmt: Stmt) -> None:
        if isinstance(stmt, LetStmt):
            if stmt.name in self.scopes[-1]:
                raise NaluLangError(
                    f"Variable '{stmt.name}' is already declared in this block.",
                    line=stmt.line,
                    col=stmt.col,
                    hint=f"To update an existing variable, write: {stmt.name} = ...",
                    phase="Type check",
                )
            val_t = self._check_expr(stmt.value)
            declared = stmt.type_name
            if declared is not None:
                self._valid_type(declared, stmt.line, stmt.col)
                if declared == FLOAT and val_t == INT:
                    final_t = FLOAT
                elif declared != val_t:
                    raise NaluLangError(
                        f"Cannot store a {val_t} value in '{stmt.name}' (which expects {declared}).",
                        line=stmt.line,
                        col=stmt.col,
                        hint=f"Change the type annotation or convert the value to {declared}.",
                        phase="Type check",
                    )
                else:
                    final_t = declared
            else:
                if val_t == VOID:
                    raise NaluLangError(
                        f"Cannot assign an empty (void) result to '{stmt.name}'.",
                        line=stmt.line,
                        col=stmt.col,
                        phase="Type check",
                    )
                final_t = val_t
            if final_t == TENSOR:
                self.result.uses_tensor = True
            self.scopes[-1][stmt.name] = final_t
            self.result.let_types[id(stmt)] = final_t
            return

        if isinstance(stmt, AssignStmt):
            existing = self._lookup(stmt.name)
            if existing is None:
                raise NaluLangError(
                    f"Variable '{stmt.name}' has not been created yet.",
                    line=stmt.line,
                    col=stmt.col,
                    hint=f"Create it first with: let {stmt.name} = ...",
                    phase="Type check",
                )
            val_t = self._check_expr(stmt.value)
            if stmt.op == "/=" and (
                (isinstance(stmt.value, IntLit) and stmt.value.value == 0)
                or (isinstance(stmt.value, FloatLit) and stmt.value.value == 0.0)
            ):
                raise NaluLangError("Cannot divide by zero.", line=stmt.value.line, col=stmt.value.col, phase="Type check")
            self._check_assign_compat(existing, val_t, stmt.op, stmt.name, stmt.line, stmt.col)
            self.result.assign_types[id(stmt)] = existing
            self._mark_mutated(stmt.name)
            return

        if isinstance(stmt, FieldAssignStmt):
            existing = self._lookup(stmt.target)
            if existing is None or existing not in self.result.structs:
                raise NaluLangError(
                    f"Cannot set field '.{stmt.field}' on '{stmt.target}' because it is not a struct.",
                    line=stmt.line,
                    col=stmt.col,
                    phase="Type check",
                )
            st = self.result.structs[existing]
            fdecl = next((f for f in st.fields if f.name == stmt.field), None)
            if fdecl is None:
                raise NaluLangError(
                    f"Struct '{st.name}' has no field named '{stmt.field}'.",
                    line=stmt.line,
                    col=stmt.col,
                    phase="Type check",
                )
            val_t = self._check_expr(stmt.value)
            if stmt.op == "/=" and (
                (isinstance(stmt.value, IntLit) and stmt.value.value == 0)
                or (isinstance(stmt.value, FloatLit) and stmt.value.value == 0.0)
            ):
                raise NaluLangError("Cannot divide by zero.", line=stmt.value.line, col=stmt.value.col, phase="Type check")
            self._check_assign_compat(fdecl.type_name, val_t, stmt.op, f"{stmt.target}.{stmt.field}", stmt.line, stmt.col)
            self.result.assign_types[id(stmt)] = fdecl.type_name
            self._mark_mutated(stmt.target)
            return

        if isinstance(stmt, IndexAssignStmt):
            existing = self._lookup(stmt.target)
            if existing != TENSOR:
                raise NaluLangError(
                    f"Cannot index into '{stmt.target}' because it is not a tensor.",
                    line=stmt.line,
                    col=stmt.col,
                    hint="Use tensor indexing on vectors or matrices created with zeros(), ones(), or vec().",
                    phase="Type check",
                )
            for idx in stmt.indices:
                it = self._check_expr(idx)
                if it != INT:
                    raise NaluLangError(f"Tensor index must be an int, got {it}.", line=idx.line, col=idx.col, phase="Type check")
            vt = self._check_expr(stmt.value)
            if stmt.op == "/=" and (
                (isinstance(stmt.value, IntLit) and stmt.value.value == 0)
                or (isinstance(stmt.value, FloatLit) and stmt.value.value == 0.0)
            ):
                raise NaluLangError("Cannot divide by zero.", line=stmt.value.line, col=stmt.value.col, phase="Type check")
            if not _is_numeric(vt):
                raise NaluLangError(f"Tensor elements must be numbers, got {vt}.", line=stmt.value.line, col=stmt.value.col, phase="Type check")
            self.result.uses_tensor = True
            self._mark_mutated(stmt.target)
            return

        if isinstance(stmt, IfStmt):
            ct = self._check_expr(stmt.cond)
            if ct != BOOL:
                raise NaluLangError(
                    f"'if' condition must be true/false (bool), got {ct}.",
                    line=stmt.cond.line,
                    col=stmt.cond.col,
                    hint="Use a comparison like x > 0 or a == b.",
                    phase="Type check",
                )
            self.scopes.append({})
            for s in stmt.then_body:
                self._check_stmt(s)
            self.scopes.pop()
            if stmt.else_body:
                self.scopes.append({})
                for s in stmt.else_body:
                    self._check_stmt(s)
                self.scopes.pop()
            return

        if isinstance(stmt, MatchStmt):
            subj_t = self._check_expr(stmt.subject)
            if not stmt.arms:
                raise NaluLangError("'match' must have at least one arm.", line=stmt.line, col=stmt.col, phase="Type check")
            for arm in stmt.arms:
                if arm.pattern is not None:
                    self._check_match_pattern(arm.pattern, subj_t)
                self.scopes.append({})
                for s in arm.body:
                    self._check_stmt(s)
                self.scopes.pop()
            self._check_match_exhaustiveness(subj_t, stmt.arms, stmt.line, stmt.col)
            return

        if isinstance(stmt, ForStmt):
            st = self._check_expr(stmt.start)
            et = self._check_expr(stmt.end)
            if st != INT or et != INT:
                raise NaluLangError(
                    f"'for' range bounds must be integers (int), got {st}..{et}.",
                    line=stmt.line,
                    col=stmt.col,
                    hint="Example: for i in 0..10 { ... }",
                    phase="Type check",
                )
            self.scopes.append({stmt.var: INT})
            self.loop_depth += 1
            for s in stmt.body:
                self._check_stmt(s)
            self.loop_depth -= 1
            self.scopes.pop()
            return

        if isinstance(stmt, WhileStmt):
            ct = self._check_expr(stmt.cond)
            if ct != BOOL:
                raise NaluLangError(f"'while' condition must be true/false (bool), got {ct}.", line=stmt.cond.line, col=stmt.cond.col, phase="Type check")
            self.scopes.append({})
            self.loop_depth += 1
            for s in stmt.body:
                self._check_stmt(s)
            self.loop_depth -= 1
            self.scopes.pop()
            return

        if isinstance(stmt, TrainStmt):
            self._record_effect("ai", stmt.line, stmt.col, "train")
            self.result.uses_train = True
            st = self._check_expr(stmt.steps)
            lt = self._check_expr(stmt.lr)
            if st != INT:
                raise NaluLangError(
                    f"'train' step count must be an int, got {st}.",
                    line=stmt.steps.line,
                    col=stmt.steps.col,
                    hint="Example: train 1000 lr 0.01 { ... }",
                    phase="Type check",
                )
            if not _is_numeric(lt):
                raise NaluLangError(
                    f"'train' learning rate (lr) must be a number, got {lt}.",
                    line=stmt.lr.line,
                    col=stmt.lr.col,
                    hint="Example: train 1000 lr 0.01 { ... }",
                    phase="Type check",
                )
            self.scopes.append({"step": INT, "lr": FLOAT})
            self.loop_depth += 1
            for s in stmt.body:
                self._check_stmt(s)
            self.loop_depth -= 1
            self.scopes.pop()
            return

        if isinstance(stmt, ReturnStmt):
            if self.current_fn.startswith("__"):
                raise NaluLangError("'return' can only be used inside a function (fn).", line=stmt.line, col=stmt.col, phase="Type check")
            rt = VOID if stmt.value is None else self._check_expr(stmt.value)
            if self.expected_return is None:
                self.inferred_return = rt
            else:
                if self.expected_return == FLOAT and rt == INT:
                    return
                if rt != self.expected_return:
                    raise NaluLangError(
                        f"Function '{self.current_fn}' promised to return {self.expected_return}, but returned {rt}.",
                        line=stmt.line,
                        col=stmt.col,
                        phase="Type check",
                    )
            return

        if isinstance(stmt, (BreakStmt, ContinueStmt)):
            if self.loop_depth <= 0:
                kw = "break" if isinstance(stmt, BreakStmt) else "continue"
                raise NaluLangError(f"'{kw}' can only be used inside a for, while, or train loop.", line=stmt.line, col=stmt.col, phase="Type check")
            return

        if isinstance(stmt, AssertStmt):
            ct = self._check_expr(stmt.cond)
            if ct != BOOL:
                raise NaluLangError(f"'assert' condition must be true/false (bool), got {ct}.", line=stmt.cond.line, col=stmt.cond.col, phase="Type check")
            if stmt.message is not None:
                mt = self._check_expr(stmt.message)
                if mt != STR:
                    raise NaluLangError(f"'assert' message must be text (str), got {mt}.", line=stmt.message.line, col=stmt.message.col, phase="Type check")
            return

        if isinstance(stmt, PrintStmt):
            self._record_effect("io", stmt.line, stmt.col, "print")
            for arg in stmt.args:
                self._check_expr(arg)
            return

        if isinstance(stmt, StoreSaveStmt):
            self._record_effect("store", stmt.line, stmt.col, "store save")
            self.result.uses_store = True
            nt = self._check_expr(stmt.store_name)
            kt = self._check_expr(stmt.key)
            vt = self._check_expr(stmt.value)
            if nt != STR or kt != STR or vt != STR:
                raise NaluLangError(
                    "store save(key, val) expects text strings (str) for store name, key, and value.",
                    line=stmt.line,
                    col=stmt.col,
                    hint='Example: store "docs" save("hello", "world")',
                    phase="Type check",
                )
            return

        if isinstance(stmt, ExprStmt):
            self._check_expr(stmt.expr)
            return

    def _check_assign_compat(self, existing: str, val_t: str, op: str, name: str, line: int, col: int) -> None:
        if op == "=":
            if existing == FLOAT and val_t == INT:
                return
            if existing != val_t:
                raise NaluLangError(f"Cannot assign {val_t} to '{name}' (type {existing}).", line=line, col=col, phase="Type check")
            return
        if existing == STR and op == "+=" and val_t == STR:
            self.result.uses_str_concat = True
            return
        if existing == TENSOR and op in ("+=", "-=", "*=") and (val_t == TENSOR or _is_numeric(val_t)):
            self.result.uses_tensor = True
            return
        if _is_numeric(existing) and _is_numeric(val_t):
            if existing == INT and (op == "/=" or val_t == FLOAT):
                raise NaluLangError(
                    f"Cannot store a decimal (float) result into integer variable '{name}'.",
                    line=line,
                    col=col,
                    hint=f"Declare '{name}' as float instead: let {name}: float = ...",
                    phase="Type check",
                )
            return
        raise NaluLangError(f"Operator '{op}' does not work between {existing} and {val_t}.", line=line, col=col, phase="Type check")

    def _check_expr(self, expr: Expr) -> str:
        t = self._infer_expr(expr)
        self.result.expr_types[id(expr)] = t
        return t

    def _infer_expr(self, expr: Expr) -> str:
        if isinstance(expr, IntLit):
            return INT
        if isinstance(expr, FloatLit):
            return FLOAT
        if isinstance(expr, BoolLit):
            return BOOL
        if isinstance(expr, StrLit):
            return STR
        if isinstance(expr, ListLit):
            self.result.uses_tensor = True
            if not expr.items:
                raise NaluLangError("Vector/matrix list cannot be empty.", line=expr.line, col=expr.col, hint="Provide at least one number, e.g. vec([1.0, 2.0]).", phase="Type check")
            if isinstance(expr.items[0], ListLit):
                expected_cols = len(expr.items[0].items)
                if expected_cols == 0:
                    raise NaluLangError("Matrix rows cannot be empty.", line=expr.items[0].line, col=expr.items[0].col, phase="Type check")
                for row in expr.items:
                    if not isinstance(row, ListLit):
                        raise NaluLangError("Matrix literal rows must all be [...] lists of numbers.", line=row.line, col=row.col, phase="Type check")
                    if len(row.items) != expected_cols:
                        raise NaluLangError(f"Matrix rows must all have the same length (expected {expected_cols}, got {len(row.items)}).", line=row.line, col=row.col, phase="Type check")
                    for cell in row.items:
                        if isinstance(cell, ListLit):
                            raise NaluLangError("Tensors support 1D vectors and 2D matrices (3D nested lists are not supported).", line=cell.line, col=cell.col, phase="Type check")
                        ct = self._check_expr(cell)
                        if not _is_numeric(ct):
                            raise NaluLangError(f"Matrix elements must be numbers, got {ct}.", line=cell.line, col=cell.col, phase="Type check")
                    self.result.expr_types[id(row)] = TENSOR
                return TENSOR
            for item in expr.items:
                if isinstance(item, ListLit):
                    raise NaluLangError("Cannot mix numbers and nested rows inside the same list.", line=item.line, col=item.col, phase="Type check")
                it = self._check_expr(item)
                if not _is_numeric(it):
                    raise NaluLangError(f"Vectors can only hold numbers, not {it}.", line=item.line, col=item.col, phase="Type check")
            return TENSOR

        if isinstance(expr, StructLit):
            st = self.result.structs.get(expr.struct_name)
            if st is None:
                raise NaluLangError(f"Unknown struct '{expr.struct_name}'.", line=expr.line, col=expr.col, phase="Type check")
            expected = {f.name: f.type_name for f in st.fields}
            provided: set[str] = set()
            for fname, fval in expr.fields:
                if fname not in expected:
                    raise NaluLangError(f"Struct '{st.name}' has no field '{fname}'.", line=fval.line, col=fval.col, phase="Type check")
                if fname in provided:
                    raise NaluLangError(f"Duplicate field '{fname}' in '{st.name}' literal.", line=fval.line, col=fval.col, phase="Type check")
                provided.add(fname)
                vt = self._check_expr(fval)
                want = expected[fname]
                if vt != want and not (want == FLOAT and vt == INT):
                    raise NaluLangError(f"Field '{fname}' of '{st.name}' expects {want}, got {vt}.", line=fval.line, col=fval.col, phase="Type check")
            missing = [f.name for f in st.fields if f.name not in provided]
            if missing:
                raise NaluLangError(f"Missing field(s) in '{st.name}': {', '.join(missing)}.", line=expr.line, col=expr.col, phase="Type check")
            return st.name

        if isinstance(expr, EnumVariantExpr):
            en = self.result.enums.get(expr.enum_name)
            if en is None:
                raise NaluLangError(f"Unknown enum '{expr.enum_name}'.", line=expr.line, col=expr.col, phase="Type check")
            if expr.variant not in en.variants:
                raise NaluLangError(f"Enum '{en.name}' has no variant '{expr.variant}'.", line=expr.line, col=expr.col, hint=f"Valid variants: {', '.join(en.variants)}.", phase="Type check")
            return en.name

        if isinstance(expr, FieldExpr):
            # Support `EnumName.Variant` cleanly!
            if isinstance(expr.target, Var) and expr.target.name in self.result.enums and self._lookup(expr.target.name) is None:
                en = self.result.enums[expr.target.name]
                if expr.field not in en.variants:
                    raise NaluLangError(f"Enum '{en.name}' has no variant '{expr.field}'.", line=expr.line, col=expr.col, hint=f"Valid variants: {', '.join(en.variants)}.", phase="Type check")
                self.result.expr_types[id(expr.target)] = en.name
                return en.name
            tt = self._check_expr(expr.target)
            if tt not in self.result.structs:
                raise NaluLangError(f"Cannot read field '.{expr.field}' on type {tt}.", line=expr.line, col=expr.col, phase="Type check")
            st = self.result.structs[tt]
            fdecl = next((f for f in st.fields if f.name == expr.field), None)
            if fdecl is None:
                raise NaluLangError(f"Struct '{st.name}' has no field '{expr.field}'.", line=expr.line, col=expr.col, phase="Type check")
            return fdecl.type_name

        if isinstance(expr, MatchExpr):
            subj_t = self._check_expr(expr.subject)
            if not expr.arms:
                raise NaluLangError("'match' expression must have at least one arm.", line=expr.line, col=expr.col, phase="Type check")
            res_t: str | None = None
            for arm in expr.arms:
                if arm.pattern is not None:
                    self._check_match_pattern(arm.pattern, subj_t)
                assert arm.value_expr is not None
                at = self._check_expr(arm.value_expr)
                if res_t is None:
                    res_t = at
                elif res_t != at:
                    if _is_numeric(res_t) and _is_numeric(at):
                        res_t = FLOAT
                    else:
                        raise NaluLangError(f"Match arms must return compatible types (got {res_t} and {at}).", line=arm.value_expr.line, col=arm.value_expr.col, phase="Type check")
            self._check_match_exhaustiveness(subj_t, expr.arms, expr.line, expr.col)
            if subj_t not in self.result.enums and not any(a.pattern is None for a in expr.arms):
                raise NaluLangError(
                    "A match expression on non-enum values needs a `_ => ...` fallback arm.",
                    line=expr.line,
                    col=expr.col,
                    phase="Type check",
                )
            return res_t or VOID

        if isinstance(expr, Var):
            t = self._lookup(expr.name)
            if t is None:
                hint = (
                    f"Pass '{expr.name}' as a parameter to function '{self.current_fn}', or declare it with 'let'."
                    if not self.current_fn.startswith("__")
                    else f"Create it first with: let {expr.name} = ..."
                )
                raise NaluLangError(f"Unknown variable '{expr.name}'.", line=expr.line, col=expr.col, hint=hint, phase="Type check")
            return t

        if isinstance(expr, UnaryOp):
            ot = self._check_expr(expr.operand)
            if expr.op == "-":
                if _is_numeric(ot):
                    return ot
                if ot == TENSOR:
                    self.result.uses_tensor = True
                    return TENSOR
                raise NaluLangError(f"Cannot negate a {ot} value.", line=expr.line, col=expr.col, phase="Type check")
            if expr.op == "not":
                if ot != BOOL:
                    raise NaluLangError(f"'not' expects a true/false (bool) value, got {ot}.", line=expr.line, col=expr.col, phase="Type check")
                return BOOL

        if isinstance(expr, BinaryOp):
            lt = self._check_expr(expr.left)
            rt = self._check_expr(expr.right)
            op = expr.op
            if op in ("and", "or"):
                if lt != BOOL or rt != BOOL:
                    raise NaluLangError(f"'{op}' requires true/false (bool) values on both sides, got {lt} and {rt}.", line=expr.line, col=expr.col, phase="Type check")
                return BOOL
            if op in ("==", "!="):
                if lt == rt or (_is_numeric(lt) and _is_numeric(rt)):
                    return BOOL
                raise NaluLangError(f"Cannot compare {lt} with {rt} using '{op}'.", line=expr.line, col=expr.col, phase="Type check")
            if op in ("<", "<=", ">", ">="):
                if _is_numeric(lt) and _is_numeric(rt):
                    return BOOL
                raise NaluLangError(f"Operator '{op}' only compares numbers, got {lt} and {rt}.", line=expr.line, col=expr.col, phase="Type check")
            if op == "+" and lt == STR and rt == STR:
                self.result.uses_str_concat = True
                return STR
            if op in ("+", "-", "*") and (lt == TENSOR or rt == TENSOR):
                if (lt == TENSOR and (rt == TENSOR or _is_numeric(rt))) or (rt == TENSOR and _is_numeric(lt)):
                    self.result.uses_tensor = True
                    return TENSOR
                raise NaluLangError(f"Cannot use '{op}' between {lt} and {rt}.", line=expr.line, col=expr.col, phase="Type check")
            if op == "/":
                if (isinstance(expr.right, IntLit) and expr.right.value == 0) or (isinstance(expr.right, FloatLit) and expr.right.value == 0.0):
                    raise NaluLangError("Cannot divide by zero.", line=expr.right.line, col=expr.right.col, hint="Use a non-zero number on the right side of '/'.", phase="Type check")
                if lt == TENSOR and _is_numeric(rt):
                    self.result.uses_tensor = True
                    return TENSOR
                if _is_numeric(lt) and _is_numeric(rt):
                    return FLOAT
                raise NaluLangError(f"Cannot divide {lt} by {rt}.", line=expr.line, col=expr.col, phase="Type check")
            if op in ("//", "%"):
                if isinstance(expr.right, IntLit) and expr.right.value == 0:
                    raise NaluLangError("Cannot divide by zero.", line=expr.right.line, col=expr.right.col, hint=f"Use a non-zero integer on the right side of '{op}'.", phase="Type check")
                if lt == INT and rt == INT:
                    return INT
                raise NaluLangError(f"Operator '{op}' requires integers (int) on both sides, got {lt} and {rt}.", line=expr.line, col=expr.col, phase="Type check")
            if op in ("+", "-", "*"):
                if _is_numeric(lt) and _is_numeric(rt):
                    return FLOAT if (lt == FLOAT or rt == FLOAT) else INT
                raise NaluLangError(f"Cannot use '{op}' between {lt} and {rt}.", line=expr.line, col=expr.col, phase="Type check")

        if isinstance(expr, IndexExpr):
            tt = self._check_expr(expr.target)
            if tt != TENSOR:
                raise NaluLangError(f"Indexing [...] only works on tensors, got {tt}.", line=expr.line, col=expr.col, phase="Type check")
            for idx in expr.indices:
                it = self._check_expr(idx)
                if it != INT:
                    raise NaluLangError(f"Tensor index must be an int, got {it}.", line=idx.line, col=idx.col, phase="Type check")
            self.result.uses_tensor = True
            return FLOAT

        if isinstance(expr, StoreFindExpr):
            self._record_effect("store", expr.line, expr.col, "store find")
            self.result.uses_store = True
            nt = self._check_expr(expr.store_name)
            qt = self._check_expr(expr.query)
            if nt != STR or qt != STR:
                raise NaluLangError("store find(query) expects text strings (str) for store name and query.", line=expr.line, col=expr.col, phase="Type check")
            return STR

        if isinstance(expr, Call):
            return self._check_call(expr)

        raise NaluLangError("Unsupported expression.", line=expr.line, col=expr.col, phase="Type check")

    def _check_call(self, call: Call) -> str:
        name = call.name
        arg_types = [self._check_expr(a) for a in call.args]

        if name in ("zeros", "ones"):
            self.result.uses_tensor = True
            if len(arg_types) not in (1, 2) or not all(t == INT for t in arg_types):
                raise NaluLangError(f"{name}(...) takes 1 or 2 integer sizes, e.g. {name}(4) or {name}(4, 4).", line=call.line, col=call.col, phase="Type check")
            return TENSOR

        if name in ("vec", "matrix"):
            self.result.uses_tensor = True
            if len(arg_types) != 1 or arg_types[0] != TENSOR:
                raise NaluLangError(f"{name}(...) expects a number list, e.g. vec([1.0, 2.0, 3.0]).", line=call.line, col=call.col, phase="Type check")
            return TENSOR

        if name == "dot":
            self.result.uses_tensor = True
            if len(arg_types) != 2 or arg_types != [TENSOR, TENSOR]:
                raise NaluLangError("dot(a, b) expects two vectors/tensors.", line=call.line, col=call.col, phase="Type check")
            return FLOAT

        if name in ("matmul", "_nalu_matmul_relu", "_nalu_matmul_sigmoid"):
            self.result.uses_tensor = True
            if len(arg_types) != 2 or arg_types != [TENSOR, TENSOR]:
                raise NaluLangError(f"{name}(a, b) expects two tensors.", line=call.line, col=call.col, phase="Type check")
            return TENSOR

        if name == "linear_relu":
            self.result.uses_tensor = True
            if len(arg_types) != 3 or arg_types != [TENSOR, TENSOR, TENSOR]:
                raise NaluLangError("linear_relu(x, w, b) expects three tensors: input, weights, and bias.", line=call.line, col=call.col, phase="Type check")
            return TENSOR

        if name in ("softmax", "rmsnorm"):
            self.result.uses_tensor = True
            self.result.uses_math = True
            if len(arg_types) != 1 or arg_types[0] != TENSOR:
                raise NaluLangError(f"{name}(t) expects one tensor.", line=call.line, col=call.col, phase="Type check")
            return TENSOR

        if name == "quantize":
            self.result.uses_tensor = True
            self.result.uses_quant = True
            if len(arg_types) != 2 or arg_types != [TENSOR, STR]:
                raise NaluLangError('quantize(w, mode) expects a tensor and a mode string ("ternary" or "q4").', line=call.line, col=call.col, hint='Example: tensor qw = quantize(w, "ternary")', phase="Type check")
            if isinstance(call.args[1], StrLit) and call.args[1].value not in ("ternary", "q4"):
                raise NaluLangError(f"Unknown quantize mode '{call.args[1].value}'.", line=call.args[1].line, col=call.args[1].col, hint='Use "ternary" (BitNet 1.58-bit) or "q4" (4-bit Q4_0).', phase="Type check")
            return TENSOR

        if name == "qmatmul":
            self.result.uses_tensor = True
            self.result.uses_quant = True
            if len(arg_types) != 2 or arg_types != [TENSOR, TENSOR]:
                raise NaluLangError("qmatmul(x, qw) expects an input tensor and a quantized weight tensor.", line=call.line, col=call.col, phase="Type check")
            return TENSOR

        if name in ("relu", "sigmoid"):
            if name == "sigmoid":
                self.result.uses_math = True
            if len(arg_types) != 1 or (not _is_numeric(arg_types[0]) and arg_types[0] != TENSOR):
                raise NaluLangError(f"{name}(x) expects a number or tensor.", line=call.line, col=call.col, phase="Type check")
            if arg_types[0] == TENSOR:
                self.result.uses_tensor = True
                return TENSOR
            return FLOAT

        if name == "mse":
            if len(arg_types) != 2:
                raise NaluLangError("mse(pred, target) expects two numbers or two tensors.", line=call.line, col=call.col, phase="Type check")
            if arg_types == [TENSOR, TENSOR]:
                self.result.uses_tensor = True
                return FLOAT
            if _is_numeric(arg_types[0]) and _is_numeric(arg_types[1]):
                return FLOAT
            raise NaluLangError(f"mse(pred, target) expects matching numbers or tensors, got {arg_types[0]} and {arg_types[1]}.", line=call.line, col=call.col, phase="Type check")

        if name in ("sum", "mean"):
            self.result.uses_tensor = True
            if len(arg_types) != 1 or arg_types[0] != TENSOR:
                raise NaluLangError(f"{name}(t) expects one tensor.", line=call.line, col=call.col, phase="Type check")
            return FLOAT

        if name in ("len", "rows", "cols"):
            if len(arg_types) != 1 or (arg_types[0] != TENSOR and not (name == "len" and arg_types[0] == STR)):
                raise NaluLangError(f"{name}(x) expects a tensor.", line=call.line, col=call.col, phase="Type check")
            if arg_types[0] == TENSOR:
                self.result.uses_tensor = True
            return INT

        if name in ("abs", "sqrt", "exp", "log"):
            self.result.uses_math = True
            if len(arg_types) != 1 or not _is_numeric(arg_types[0]):
                raise NaluLangError(f"{name}(x) expects one number.", line=call.line, col=call.col, phase="Type check")
            return FLOAT

        if name in ("min", "max"):
            if len(arg_types) != 2 or not all(_is_numeric(t) for t in arg_types):
                raise NaluLangError(f"{name}(a, b) expects two numbers.", line=call.line, col=call.col, phase="Type check")
            return FLOAT if FLOAT in arg_types else INT

        if name == "float":
            if len(arg_types) != 1 or not _is_numeric(arg_types[0]):
                raise NaluLangError("float(x) expects a number.", line=call.line, col=call.col, phase="Type check")
            return FLOAT

        if name == "int":
            if len(arg_types) != 1 or not _is_numeric(arg_types[0]):
                raise NaluLangError("int(x) expects a number.", line=call.line, col=call.col, phase="Type check")
            return INT

        sig = self.result.fn_sigs.get(name)
        if sig is None:
            raise NaluLangError(f"Unknown function '{name}'.", line=call.line, col=call.col, hint="Check the spelling or define it with 'fn'.", phase="Type check")
        if self.current_fn in self.fn_calls:
            self.fn_calls[self.current_fn].add(name)
        if len(arg_types) != len(sig.param_types):
            raise NaluLangError(f"Function '{name}' expects {len(sig.param_types)} argument(s), got {len(arg_types)}.", line=call.line, col=call.col, phase="Type check")
        for idx, (got, want) in enumerate(zip(arg_types, sig.param_types), 1):
            if want == FLOAT and got == INT:
                continue
            if got != want:
                raise NaluLangError(f"Argument #{idx} of '{name}' must be {want}, got {got}.", line=call.line, col=call.col, phase="Type check")
        return sig.return_type


def check_program(program: Program) -> CheckResult:
    """Type-check, contract-check, and effect-check a parsed NaluLang program."""
    return _Checker(program).check()
