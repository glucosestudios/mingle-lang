import re
from dataclasses import dataclass, field
from typing import List, Optional

SPEC = [
    ("COMMENT", r"#[^\n]*"),
    ("NEWLINE", r"\n"),
    ("SPACE", r"[ \t\r]+"),
    ("STRING", r'"(?:\\.|[^"\\\n])*"'),
    ("BADSTRING", r'"(?:\\.|[^"\\\n])*'),            # no closing quote before the end of the line
    ("BADNUM", r"\d+(?:\.\d+)?[A-Za-z_]\w*"),         # 12abc, 1.5f, 1e10
    ("BADFLOAT", r"\d+\.(?!\d)"),                     # 3.
    ("FLOAT", r"\d+\.\d+"),
    ("NUMBER", r"\d+"),
    ("NAME", r"[A-Za-z_]\w*"),
    ("PUNCT", r"==|!=|<=|>=|&&|\|\||[-+*/=<>!(){}\[\],;.]"),
    ("ERROR", r"."),
]
PATTERN = re.compile("|".join(f"(?P<{name}>{regex})" for name, regex in SPEC))


@dataclass
class Token:
    kind: str
    text: str
    line: int
    column: int
    offset: int

    @property
    def end_column(self):
        return self.column + len(self.text)


@dataclass
class LexIssue:
    code: str
    message: str
    line: int
    column: int
    length: int = 1
    label: str = ""
    help: Optional[str] = None
    notes: List[str] = field(default_factory=list)


# Why a character is not allowed, and what to write instead.
CHAR_HELP = {
    "'": ("strings use double quotes", 'write "text" instead of \'text\'; there is no character literal'),
    "%": ("Mingle has no `%` operator", "compute the remainder with `a - (a / b) * b`"),
    "&": ("a single `&` is not an operator", "did you mean `&&` (logical and)?"),
    "|": ("a single `|` is not an operator", "did you mean `||` (logical or)?"),
    "?": ("Mingle has no `?:` operator", "use `std.if(condition, { return(a); }, { return(b); })`"),
    ":": ("`:` is only used inside library paths such as \":/io\"", "there is no `a ? b : c`; use `std.if(...)`"),
    "\u201c": ("typographic quote", 'use straight double quotes (") instead of “ ” (often pasted from a word processor)'),
    "\u201d": ("typographic quote", 'use straight double quotes (") instead of “ ” (often pasted from a word processor)'),
    "\u2018": ("typographic quote", "use straight double quotes (\") for strings"),
    "\u2019": ("typographic quote", "use straight double quotes (\") for strings"),
    "\u2013": ("typographic dash", "use a plain hyphen-minus `-`"),
    "\u2014": ("typographic dash", "use a plain hyphen-minus `-`"),
    "\u00a0": ("non-breaking space", "replace it with a normal space"),
    "`": ("backticks are not used in Mingle", 'strings use double quotes: "text"'),
    "@": ("`@` is not used in Mingle", None),
    "$": ("`$` is not used in Mingle", "names may contain only letters, digits and `_`"),
    "\\": ("a stray backslash", 'backslashes only appear inside strings as escapes such as "\\n"'),
    "^": ("Mingle has no bitwise operators", None),
    "~": ("Mingle has no bitwise operators", None),
}


def _describe(ch):
    if ch.isprintable() and not ch.isspace():
        return f"`{ch}`"
    return f"U+{ord(ch):04X}"


def tokenize(source, errors=None):
    """Yield tokens. Lexical problems are appended to `errors` (a list of LexIssue)
    and lexing carries on, so several can be reported at once. Without an `errors`
    list the first problem raises SyntaxError."""
    line, line_start = 1, 0

    def report(issue):
        if errors is None:
            raise SyntaxError(f"{issue.line}:{issue.column}: {issue.message}")
        errors.append(issue)

    for match in PATTERN.finditer(source):
        kind = match.lastgroup
        text = match.group()
        col = match.start() - line_start + 1
        if kind == "NEWLINE":
            line += 1
            line_start = match.end()
        elif kind == "BADSTRING":
            report(LexIssue("E0011", "unterminated string literal", line, col, len(text),
                            label="this string is never closed",
                            help='strings must end with a closing `"` on the same line; '
                                 'use "\\n" inside a string for a line break',
                            notes=["Mingle strings cannot span several lines."]))
        elif kind == "BADNUM":
            m = re.match(r"\d+(?:\.\d+)?", text)
            digits = m.group()
            rest = text[len(digits):]
            if re.fullmatch(r"[eE]\d*", rest) or re.fullmatch(r"[eE][+-]?\d+", rest):
                help_ = "exponent notation is not supported; write the number out in full"
            elif rest in ("f", "F", "d", "D", "L", "l", "u", "U"):
                help_ = f"remove the `{rest}` suffix; numbers have no type suffixes in Mingle"
            elif digits and (rest[:1].isalpha() or rest[:1] == "_"):
                help_ = "a name cannot start with a digit; if this is a number, remove the letters"
            else:
                help_ = None
            report(LexIssue("E0011", f"invalid number `{text}`", line, col, len(text),
                            label=f"`{digits}` is immediately followed by `{rest}`", help=help_))
        elif kind == "BADFLOAT":
            report(LexIssue("E0011", f"decimal number `{text}` has no digits after the point", line, col, len(text),
                            label="expected digits after the `.`",
                            help=f"write `{text}0` if you mean a float, or remove the `.`"))
        elif kind == "ERROR":
            what, help_ = CHAR_HELP.get(text, (None, None))
            if what is None:
                what = "this character is not part of the language"
            if help_ is None and what.startswith("this character"):
                help_ = "remove it; Mingle source may contain letters, digits, `_`, brackets, and the operators " \
                        "`+ - * / = == != < <= > >= && || !`"
            report(LexIssue("E0011", f"unexpected character {_describe(text)}", line, col, 1,
                            label=what, help=help_))
        elif kind not in ("SPACE", "COMMENT"):
            yield Token(kind, text, line, col, match.start())
    yield Token("EOF", "", line, len(source) - line_start + 1, len(source))