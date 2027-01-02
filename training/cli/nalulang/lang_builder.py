"""Language Builder Kit: help anyone invent, customize, and compile their own language."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import tempfile

from .ast_nodes import NaluLangError
from .compiler import RunResult, build_file, compile_source, run_file

# Canonical NaluLang keywords that users can rename in a .naludef spec.
CANONICAL_KEYWORDS = (
    "let", "tensor", "fn", "return", "if", "else", "for", "in",
    "while", "train", "lr", "print", "store", "save", "find",
    "true", "false", "and", "or", "not", "break", "continue",
)

STYLE_PRESETS: dict[str, dict[str, str]] = {
    "english": {
        "comment": "#",
        "let": "set",
        "tensor": "grid",
        "fn": "define",
        "return": "give",
        "if": "when",
        "else": "otherwise",
        "for": "repeat",
        "in": "from",
        "while": "while",
        "train": "learn",
        "lr": "rate",
        "print": "say",
        "store": "vault",
        "save": "save",
        "find": "find",
        "true": "yes",
        "false": "no",
        "and": "both",
        "or": "either",
        "not": "invert",
        "break": "stop",
        "continue": "skip",
    },
    "ai": {
        "comment": "#",
        "let": "param",
        "tensor": "weights",
        "fn": "layer",
        "return": "out",
        "if": "if",
        "else": "else",
        "for": "for",
        "in": "in",
        "while": "while",
        "train": "train",
        "lr": "lr",
        "print": "log",
        "store": "memory",
        "save": "save",
        "find": "find",
        "true": "true",
        "false": "false",
        "and": "and",
        "or": "or",
        "not": "not",
        "break": "break",
        "continue": "continue",
    },
    "minimal": {
        "comment": "//",
        "let": "v",
        "tensor": "t",
        "fn": "f",
        "return": "ret",
        "if": "if",
        "else": "el",
        "for": "for",
        "in": "in",
        "while": "wh",
        "train": "fit",
        "lr": "lr",
        "print": "out",
        "store": "db",
        "save": "put",
        "find": "get",
        "true": "T",
        "false": "F",
        "and": "and",
        "or": "or",
        "not": "not",
        "break": "brk",
        "continue": "nxt",
    },
}


@dataclass
class LanguageSpec:
    name: str
    extension: str
    comment: str = "#"
    keywords: dict[str, str] = field(default_factory=dict)  # canonical -> custom word

    def custom_to_canonical(self) -> dict[str, str]:
        return {custom: canon for canon, custom in self.keywords.items() if custom}


def _safe_lang_name(name: str) -> str:
    raw = (name or "").strip()
    if (
        not raw
        or "/" in raw
        or "\\" in raw
        or ".." in raw
        or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", raw)
    ):
        raise NaluLangError(
            f"Language name '{name}' must start with a letter and only use letters, digits, '-' or '_'.",
            hint="Try a short name like 'spark', 'berry', or 'myai'.",
            phase="LanguageBuilder",
        )
    return raw.lower().replace("-", "_")


def load_language_spec(path: str | Path) -> LanguageSpec:
    """Read a plain-English .naludef language definition file."""
    spec_path = Path(path).expanduser().resolve()
    if not spec_path.is_file():
        raise NaluLangError(f"Could not find language spec '{path}'.", phase="LanguageBuilder")

    name = spec_path.stem
    ext = f".{name}"
    comment = "#"
    keywords: dict[str, str] = {k: k for k in CANONICAL_KEYWORDS}

    for lineno, raw in enumerate(spec_path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if "=" not in line:
            raise NaluLangError(
                f"Expected 'key = value' in {spec_path.name}.",
                line=lineno,
                hint="Example: print = say",
                phase="LanguageBuilder",
            )
        key, val = [part.strip() for part in line.split("=", 1)]
        if key == "name":
            name = _safe_lang_name(val)
        elif key == "extension":
            if not re.fullmatch(r"\.?[A-Za-z][A-Za-z0-9_]*", val):
                raise NaluLangError(
                    f"Invalid file extension '{val}' in {spec_path.name}.",
                    line=lineno,
                    hint="Use a simple extension like '.spark' or '.myai' (letters/digits/_ only).",
                    phase="LanguageBuilder",
                )
            ext = val if val.startswith(".") else f".{val}"
        elif key == "comment":
            comment = val or "#"
        elif key in CANONICAL_KEYWORDS:
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", val):
                raise NaluLangError(
                    f"Keyword '{val}' for '{key}' must be a simple word (letters/digits/_).",
                    line=lineno,
                    phase="LanguageBuilder",
                )
            keywords[key] = val

    # Ensure two canonical keywords don't collide on the exact same custom word.
    seen: dict[str, str] = {}
    for canon, custom in keywords.items():
        if custom in seen:
            raise NaluLangError(
                f"Both '{seen[custom]}' and '{canon}' are mapped to '{custom}' in {spec_path.name}.",
                hint="Give each language keyword its own unique word.",
                phase="LanguageBuilder",
            )
        seen[custom] = canon

    return LanguageSpec(name=name, extension=ext, comment=comment, keywords=keywords)


def format_spec_file(spec: LanguageSpec) -> str:
    """Format a LanguageSpec into a clean, beginner-editable .naludef file."""
    lines = [
        f"# {spec.name} language definition (.naludef)",
        "# Edit any word on the right side to change your language syntax!",
        f"name = {spec.name}",
        f"extension = {spec.extension}",
        f"comment = {spec.comment}",
        "",
        "# Core keywords (left = NaluLang meaning, right = YOUR language word)",
    ]
    for canon in CANONICAL_KEYWORDS:
        lines.append(f"{canon} = {spec.keywords.get(canon, canon)}")
    return "\n".join(lines) + "\n"


def translate_custom_to_nalu(source: str, spec: LanguageSpec) -> str:
    """Lex-aware lowering from a custom language to clean NaluLang source."""
    mapping = spec.custom_to_canonical()
    c_tok = spec.comment
    out: list[str] = []
    n = len(source)
    i = 0

    while i < n:
        # Preserve string literals verbatim (never rewrite keywords inside quotes).
        if source[i] in ('"', "'"):
            quote = source[i]
            j = i + 1
            while j < n:
                if source[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if source[j] == quote:
                    j += 1
                    break
                j += 1
            out.append(source[i:j])
            i = j
            continue

        # Convert custom single-line comment token to NaluLang `#` comment.
        if c_tok and source.startswith(c_tok, i):
            # Keep `//` floor division intact when preceded on this line by a value token.
            if c_tok == "//":
                prev_char = ""
                for chunk in reversed(out):
                    for ch in reversed(chunk):
                        if ch in " \t":
                            continue
                        prev_char = ch
                        break
                    if prev_char:
                        break
                if prev_char and prev_char != "\n" and (prev_char.isalnum() or prev_char in ")]_"):
                    out.append("//")
                    i += 2
                    continue
            j = source.find("\n", i)
            if j == -1:
                j = n
            out.append("#" + source[i + len(c_tok) : j])
            i = j
            continue

        # Rewrite whole identifier words that match the custom keyword map.
        if source[i].isalpha() or source[i] == "_":
            j = i + 1
            while j < n and (source[j].isalnum() or source[j] == "_"):
                j += 1
            word = source[i:j]
            out.append(mapping.get(word, word))
            i = j
            continue

        out.append(source[i])
        i += 1

    return "".join(out)


def run_custom_language(
    spec_path: str | Path,
    program_path: str | Path,
    *,
    target: str = "c",
) -> RunResult:
    """Lower a program written in a custom .naludef language and run it on any target."""
    spec = load_language_spec(spec_path)
    prog_file = Path(program_path).expanduser().resolve()
    if not prog_file.is_file():
        raise NaluLangError(f"Could not find program file '{program_path}'.", phase="LanguageBuilder")

    custom_src = prog_file.read_text(encoding="utf-8")
    nalu_src = translate_custom_to_nalu(custom_src, spec)
    with tempfile.TemporaryDirectory(prefix=f"nalulang_custom_{spec.name}_") as tmp:
        lowered = Path(tmp) / f"{prog_file.stem}.nalu"
        lowered.write_text(nalu_src, encoding="utf-8")
        return run_file(lowered, target=target)


def _render_starter_program(spec: LanguageSpec) -> str:
    k = spec.keywords
    c = spec.comment
    return (
        f"{c} Starter program written in your own '{spec.name}' language!\n"
        f"{k['fn']} predict(w: float, x: float) -> float {{\n"
        f"    {k['return']} w * x\n"
        f"}}\n\n"
        f"{k['let']} w: float = 0.0\n"
        f"{k['let']} x: float = 2.0\n"
        f"{k['let']} target: float = 10.0\n\n"
        f"{k['train']} 250 {k['lr']} 0.05 {{\n"
        f"    {k['let']} err = predict(w, x) - target\n"
        f"    w = w - lr * err * x\n"
        f"}}\n\n"
        f"{k['if']} predict(w, x) > 9.9 {k['and']} {k['true']} {{\n"
        f'    {k["print"]}("Learned weight:", w, "prediction:", predict(w, x))\n'
        f"}} {k['else']} {{\n"
        f'    {k["print"]}("Still learning...")\n'
        f"}}\n"
    )


def _render_standalone_compiler(spec: LanguageSpec, nalulang_parent: Path) -> str:
    return f'''#!/usr/bin/env python3
"""Standalone compiler & runner for the '{spec.name}' language (powered by NaluLang)."""
from __future__ import annotations

from pathlib import Path
import sys

# Locate NaluLang compiler automatically if installed or in the repo.
_HERE = Path(__file__).resolve().parent
for _cand in (_HERE, Path({repr(str(nalulang_parent))})):
    if (_cand / "nalulang").is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from nalulang import NaluLangError, build_file, compile_source, run_file
from nalulang.lang_builder import load_language_spec, translate_custom_to_nalu

SPEC_PATH = _HERE / "{spec.name}.naludef"


def lower_source(source: str) -> str:
    """Translate {spec.name} source into NaluLang AST source."""
    return translate_custom_to_nalu(source, load_language_spec(SPEC_PATH))


def compile_program(source: str, target: str = "c") -> str:
    """Compile {spec.name} code to clean C, C++, Rust, JS, TS, or Python."""
    return compile_source(lower_source(source), target=target, name="{spec.name}").code


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 2 or args[0] not in ("run", "build", "lower"):
        print("Usage:")
        print("  python3 {spec.name}_compiler.py run <file{spec.extension}> [--target c|cpp|rust|js|python]")
        print("  python3 {spec.name}_compiler.py build <file{spec.extension}> [--target c|cpp|rust|js|ts|python]")
        print("  python3 {spec.name}_compiler.py lower <file{spec.extension}>")
        return 1

    cmd, src_arg = args[0], args[1]
    target = "c"
    if "--target" in args:
        idx = args.index("--target")
        if idx + 1 < len(args):
            target = args[idx + 1]

    src_file = Path(src_arg).expanduser().resolve()
    if not src_file.is_file():
        print(f"Could not find file '{{src_arg}}'.", file=sys.stderr)
        return 1

    try:
        raw_src = src_file.read_text(encoding="utf-8")
        nalu_code = lower_source(raw_src)
        if cmd == "lower":
            print(nalu_code, end="")
            return 0

        import tempfile
        with tempfile.TemporaryDirectory(prefix="{spec.name}_") as tmp:
            nalu_file = Path(tmp) / (src_file.stem + ".nalu")
            nalu_file.write_text(nalu_code, encoding="utf-8")
            if cmd == "run":
                res = run_file(nalu_file, target=target)
                if res.stdout:
                    print(res.stdout, end="")
                if res.stderr:
                    print(res.stderr, end="", file=sys.stderr)
                return res.returncode
            built = build_file(nalu_file, target=target, out=src_file.parent / "build")
            print(f"Built {{src_file.name}} -> {{built.source_path}}")
            if built.binary_path:
                print(f"Native binary: {{built.binary_path}}")
            return 0
    except NaluLangError as exc:
        print(exc.format_plain(), file=sys.stderr)
        return 1
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"{spec.name} compiler problem: {{exc}}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _render_custom_test(spec: LanguageSpec) -> str:
    return f'''"""Tests for the custom '{spec.name}' language."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import {spec.name}_compiler as lang_comp
from nalulang import find_toolchain, run_file


class Test{spec.name.title().replace("_", "")}Lang(unittest.TestCase):
    def test_hello_runs_in_native_c_and_js(self) -> None:
        here = Path(__file__).resolve().parent
        hello = here / "hello{spec.extension}"
        nalu_src = lang_comp.lower_source(hello.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            nalu_file = Path(tmp) / "hello.nalu"
            nalu_file.write_text(nalu_src, encoding="utf-8")
            c_res = run_file(nalu_file, target="c")
            self.assertEqual(c_res.returncode, 0, c_res.stderr)
            self.assertIn("Learned weight: 5.000000", c_res.stdout)
            if find_toolchain("js"):
                js_res = run_file(nalu_file, target="js")
                self.assertEqual(js_res.returncode, 0, js_res.stderr)
                self.assertEqual(js_res.stdout, c_res.stdout)


if __name__ == "__main__":
    unittest.main()
'''


def create_language(
    name: str,
    out_dir: str | Path | None = None,
    *,
    style: str = "english",
    spec_path: str | Path | None = None,
    force: bool = False,
) -> dict[str, object]:
    """Generate a complete, editable starter kit for the user's own programming language."""
    clean_name = _safe_lang_name(name)
    if spec_path is not None:
        spec = load_language_spec(spec_path)
        spec.name = clean_name
        spec.extension = f".{clean_name}"
    else:
        st = (style or "english").strip().lower()
        if st not in STYLE_PRESETS:
            raise NaluLangError(
                f"Unknown language style '{style}'.",
                hint=f"Choose one of: {', '.join(STYLE_PRESETS)}.",
                phase="LanguageBuilder",
            )
        preset = STYLE_PRESETS[st]
        spec = LanguageSpec(
            name=clean_name,
            extension=f".{clean_name}",
            comment=preset["comment"],
            keywords={k: preset[k] for k in CANONICAL_KEYWORDS},
        )

    dest = Path(out_dir).expanduser().resolve() if out_dir else Path.cwd() / f"{clean_name}-lang"
    dest.mkdir(parents=True, exist_ok=True)

    spec_file = dest / f"{clean_name}.naludef"
    compiler_file = dest / f"{clean_name}_compiler.py"
    hello_file = dest / f"hello{spec.extension}"
    test_file = dest / f"test_{clean_name}.py"
    readme_file = dest / "README.md"

    if not force and spec_file.exists():
        raise NaluLangError(
            f"'{spec_file}' already exists.",
            hint="Choose a new folder or pass --force to replace it.",
            phase="LanguageBuilder",
        )

    nalulang_parent = Path(__file__).resolve().parent.parent
    spec_file.write_text(format_spec_file(spec), encoding="utf-8")
    compiler_file.write_text(_render_standalone_compiler(spec, nalulang_parent), encoding="utf-8")
    hello_file.write_text(_render_starter_program(spec), encoding="utf-8")
    test_file.write_text(_render_custom_test(spec), encoding="utf-8")
    readme_file.write_text(
        f"# {clean_name} — Your Own Programming Language\n\n"
        f"Built with the NaluLang Language Builder Kit. Compiles straight to native `-O3` C, C++, Rust, JS, TS, and Python.\n\n"
        f"## Files\n"
        f"- `{spec_file.name}` — edit any keyword here to reshape your language in seconds.\n"
        f"- `{compiler_file.name}` — clean stdlib-only lexer/lowerer + runner.\n"
        f"- `{hello_file.name}` — working AI training program written in `{clean_name}`.\n"
        f"- `{test_file.name}` — passing test suite.\n\n"
        f"## Try it right now\n"
        f"```sh\n"
        f"python3 {compiler_file.name} run {hello_file.name} --target c\n"
        f"python3 {compiler_file.name} run {hello_file.name} --target js\n"
        f"python3 -m unittest {test_file.name}\n"
        f"```\n\n"
        f"Or run directly through Nalu CLI:\n"
        f"```sh\n"
        f"nalu lang run-custom {spec_file.name} {hello_file.name} --target c\n"
        f"```\n",
        encoding="utf-8",
    )

    return {
        "ok": True,
        "name": clean_name,
        "extension": spec.extension,
        "folder": str(dest),
        "spec": str(spec_file),
        "compiler": str(compiler_file),
        "hello": str(hello_file),
        "test": str(test_file),
        "files": [str(spec_file), str(compiler_file), str(hello_file), str(test_file), str(readme_file)],
    }
