"""Clean single-pass tokenizer for NaluLang (.nalu)."""
from __future__ import annotations

from dataclasses import dataclass

from .ast_nodes import NaluLangError

KEYWORDS = frozenset({
    "fn", "let", "tensor", "if", "else", "for", "in", "while",
    "train", "store", "return", "break", "continue", "print",
    "true", "false", "and", "or", "not",
    "match", "assert",
})

TWO_CHAR_OPS = {
    "..": "DOTDOT",
    "->": "ARROW",
    "=>": "FAT_ARROW",
    "::": "COLONCOLON",
    "==": "EQ",
    "!=": "NEQ",
    "<=": "LE",
    ">=": "GE",
    "&&": "AND",
    "||": "OR",
    "+=": "PLUSEQ",
    "-=": "MINUSEQ",
    "*=": "STAREQ",
    "/=": "SLASHEQ",
    "//": "FLOOR_DIV",
}

ONE_CHAR = {
    "+": "PLUS",
    "-": "MINUS",
    "*": "STAR",
    "/": "SLASH",
    "%": "PERCENT",
    "=": "ASSIGN",
    "<": "LT",
    ">": "GT",
    "!": "BANG",
    "(": "LPAREN",
    ")": "RPAREN",
    "{": "LBRACE",
    "}": "RBRACE",
    "[": "LBRACKET",
    "]": "RBRACKET",
    ",": "COMMA",
    ":": "COLON",
    ";": "SEMI",
    ".": "DOT",
}

ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "0": "\0",
    "\\": "\\",
    '"': '"',
    "'": "'",
}

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    line: int
    col: int


def tokenize(source: str) -> list[Token]:
    """Convert .nalu source text into a flat token stream ending in EOF."""
    tokens: list[Token] = []
    n = len(source)
    i = 0
    line = 1
    col = 1

    while i < n:
        ch = source[i]

        # Skip horizontal whitespace.
        if ch in " \t\r":
            i += 1
            col += 1
            continue

        # Track newlines so statements do not need semicolons.
        if ch == "\n":
            tokens.append(Token("NEWLINE", "\n", line, col))
            i += 1
            line += 1
            col = 1
            continue

        # Line comments (# or //).
        if ch == "#" or (ch == "/" and i + 1 < n and source[i + 1] == "/"):
            # Keep `//` as floor division only when it follows a value token.
            if ch == "/" and tokens and tokens[-1].kind in (
                "IDENT", "INT", "FLOAT", "RPAREN", "RBRACKET",
            ):
                tokens.append(Token("FLOOR_DIV", "//", line, col))
                i += 2
                col += 2
                continue
            while i < n and source[i] != "\n":
                i += 1
                col += 1
            continue

        # Block comments /* ... */.
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            start_line, start_col = line, col
            i += 2
            col += 2
            closed = False
            while i + 1 < n:
                if source[i] == "*" and source[i + 1] == "/":
                    i += 2
                    col += 2
                    closed = True
                    break
                if source[i] == "\n":
                    line += 1
                    col = 1
                else:
                    col += 1
                i += 1
            if not closed:
                raise NaluLangError(
                    "Unclosed /* comment.",
                    line=start_line,
                    col=start_col,
                    hint="Add */ to close the comment block.",
                    phase="Syntax",
                )
            continue

        # String literals.
        if ch in ('"', "'"):
            quote = ch
            start_line, start_col = line, col
            i += 1
            col += 1
            buf: list[str] = []
            closed = False
            while i < n:
                c = source[i]
                if c == "\\":
                    if i + 1 >= n:
                        break
                    nxt = source[i + 1]
                    if nxt == "x" and i + 3 < n and source[i + 2] in _HEX_DIGITS and source[i + 3] in _HEX_DIGITS:
                        buf.append(chr(int(source[i + 2 : i + 4], 16)))
                        i += 4
                        col += 4
                        continue
                    buf.append(ESCAPES.get(nxt, nxt))
                    i += 2
                    col += 2
                    continue
                if c == quote:
                    i += 1
                    col += 1
                    closed = True
                    break
                if c == "\n":
                    raise NaluLangError(
                        "Text string ended before its closing quote.",
                        line=start_line,
                        col=start_col,
                        hint=f"Close the string with {quote} on the same line.",
                        phase="Syntax",
                    )
                buf.append(c)
                i += 1
                col += 1
            if not closed:
                raise NaluLangError(
                    "Text string is missing its closing quote.",
                    line=start_line,
                    col=start_col,
                    hint=f"Add {quote} at the end of the text.",
                    phase="Syntax",
                )
            tokens.append(Token("STR", "".join(buf), start_line, start_col))
            continue

        # Numbers (int, float, scientific).
        if ch.isdigit():
            start = i
            start_col = col
            is_float = False
            while i < n and (source[i].isdigit() or source[i] == "_"):
                i += 1
                col += 1
            # Decimal point (avoid consuming range `..`).
            if i < n and source[i] == "." and (i + 1 < n and source[i + 1].isdigit()):
                is_float = True
                i += 1
                col += 1
                while i < n and (source[i].isdigit() or source[i] == "_"):
                    i += 1
                    col += 1
            # Scientific notation e.g. 1e-4.
            if i < n and source[i] in "eE":
                is_float = True
                i += 1
                col += 1
                if i < n and source[i] in "+-":
                    i += 1
                    col += 1
                if i >= n or not source[i].isdigit():
                    raise NaluLangError(
                        "Invalid number exponent.",
                        line=line,
                        col=start_col,
                        hint="Write scientific numbers like 1e-3 or 2.5e4.",
                        phase="Syntax",
                    )
                while i < n and source[i].isdigit():
                    i += 1
                    col += 1
            raw = source[start:i].replace("_", "")
            tokens.append(Token("FLOAT" if is_float else "INT", raw, line, start_col))
            continue

        # Identifiers & keywords.
        if ch.isalpha() or ch == "_":
            start = i
            start_col = col
            while i < n and (source[i].isalnum() or source[i] == "_"):
                i += 1
                col += 1
            word = source[start:i]
            kind = word.upper() if word in KEYWORDS else "IDENT"
            tokens.append(Token(kind, word, line, start_col))
            continue

        # Two-character operators.
        if i + 1 < n and source[i : i + 2] in TWO_CHAR_OPS:
            pair = source[i : i + 2]
            tokens.append(Token(TWO_CHAR_OPS[pair], pair, line, col))
            i += 2
            col += 2
            continue

        # Single-character operators and delimiters.
        if ch in ONE_CHAR:
            tokens.append(Token(ONE_CHAR[ch], ch, line, col))
            i += 1
            col += 1
            continue

        raise NaluLangError(
            f"Unexpected character '{ch}'.",
            line=line,
            col=col,
            hint="Remove or quote this character.",
            phase="Syntax",
        )

    tokens.append(Token("EOF", "", line, col))
    return tokens
