"""Diagnostics for the Mingle compiler.

Design goals (borrowed from the best of other languages):

* Rust      - stable error codes, labelled source spans, notes, `help:` lines,
              `--explain CODE`, an error/warning summary.
* Elm       - messages say what went wrong *and why*, in plain words, and say
              what the compiler expected.
* Clang     - fix-it suggestions that show the corrected line, and
              "did you mean ...?" for misspelled names.
* Python    - runtime errors show the offending source line (see runtime/mgrt.c).
* TypeScript- every related location (where a name was declared, where an
              expected type came from) is shown, not just the failing line.
"""
import json
import os
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------

@dataclass
class Span:
    """A region of a source file. Lines and columns are 1-based.
    `end_col` is exclusive and refers to `end_line`."""
    file: str
    start_line: int
    start_col: int
    end_line: int = 0
    end_col: int = 0

    def __post_init__(self):
        if self.end_line <= 0:
            self.end_line = self.start_line
        if self.end_col <= 0:
            self.end_col = self.start_col + 1


@dataclass
class Label:
    span: Span
    text: str = ""
    primary: bool = False


@dataclass
class Suggestion:
    """Replace the text covered by `span` with `replacement`."""
    span: Span
    replacement: str
    message: str = ""


@dataclass
class Diagnostic:
    code: str
    severity: str                    # "error" or "warning"
    title: str
    message: str
    span: Optional[Span] = None
    help: Optional[str] = None
    labels: List[Label] = field(default_factory=list)   # secondary labels
    label: str = ""                                       # text of the primary label
    notes: List[str] = field(default_factory=list)
    suggestion: Optional[Suggestion] = None


class DiagnosticError(Exception):
    def __init__(self, diagnostics: List[Diagnostic]):
        super().__init__("; ".join(d.message for d in diagnostics[:3]))
        self.diagnostics = diagnostics


class CompileError(Exception):
    """A failure that is not tied to a source location (back end, linker, ...)."""


# --------------------------------------------------------------------------
# The error catalogue
# --------------------------------------------------------------------------

DIAGNOSTICS_DB = {
    "E0001": {
        "title": "Syntax error",
        "message": "{msg}",
        "help": "",
        "explain": """\
The compiler could not understand the shape of your code. Common causes:

  * a missing `;` at the end of a statement
  * a missing or extra `)`, `]` or `}`
  * writing C/JavaScript-style syntax Mingle does not have (`if`, `else`,
    `while`, `for`, `x += 1`, `x++`, `a % b`, `!x`)

Mingle has no `if`/`while`/`for` keywords. They are library calls:

    std.if(n < 0, { return(-1); }, { return(1); });
    std.while({ return(i < 3); }, { i = i + 1; });
""",
    },
    "E0002": {
        "title": "Unknown name",
        "message": "'{name}' is not declared.",
        "help": "Declare it or check the spelling.",
        "explain": """\
A name was used that the compiler has not seen. Either it is misspelled, it is
declared later in the same block (locals must be declared before use), it lives
in a block you have already left, or it comes from a library you forgot to
import with `use(":/name");`.

    use(":/io");                  # needed for io.printLn
    types.int total = 0;
    io.printLn(types.cast(totl, types.string));   # error: did you mean `total`?
""",
    },
    "E0003": {
        "title": "Incomplete type",
        "message": "A full function type is required here.",
        "help": "Write types.function((inputs), output).",
        "explain": """\
Plain `types.function name = ...` lets the compiler infer a function's type, but
only in simple cases. A function that is recursive, or that is assigned after it
is declared, must spell out its full type:

    types.function((types.int), types.int) fact = std.function((types.int n), types.int, {
        return(std.if(n <= 1, { return(1); }, { return(n * fact(n - 1)); }));
    });
""",
    },
    "E0004": {
        "title": "Mismatched types",
        "message": "Expected '{expected}', found '{found}'.",
        "help": "",
        "explain": """\
A value has a different type than the place it is used in expects. Mingle never
converts types implicitly.

    types.int count = "three";            # error: expected `int`, found `string`
    types.string s = 3 + "x";             # error: cannot apply `+` to `int` and `string`

Convert explicitly instead:

    types.string s = types.cast(3, types.string) + "x";
    types.int n = types.cast("42", types.int);   # stops the program if it is not a number
    types.tuple(types.int, types.bool) r = types.tryCast("42", types.int);   # never stops

Both branches of `std.if` must give the same type, and every `return` in a
function must give the function's declared output type.
""",
    },
    "E0005": {
        "title": "Invalid call",
        "message": "Wrong number or type of inputs.",
        "help": "Check the function signature.",
        "explain": """\
A function was called with the wrong number of inputs, called with inputs of the
wrong types (for library functions with several versions), or the thing being
called is not a function at all.

    types.function add = std.function((types.int a, types.int b), types.int, {
        return(a + b);
    });
    add(1);            # error: add takes 2 inputs but 1 was given
    add(1, "2");       # error: expected `int`, found `string`
""",
    },
    "E0006": {
        "title": "Invalid assignment",
        "message": "Cannot assign to this expression.",
        "help": "Assign to a local variable or an array element.",
        "explain": """\
Only local variables (`x = 1;`) and array elements (`a[i] = 1;`) can be assigned.
Tuples are immutable, strings are immutable, and top-level functions cannot be
reassigned. A variable must be declared with a type before it is assigned:

    types.int x = 0;
    x = x + 1;
""",
    },
    "E0007": {
        "title": "Unused result",
        "message": "A value of type '{type}' is ignored.",
        "help": "Store the value in a variable, or remove the call.",
        "explain": """\
A statement produced a value and then threw it away. Mingle treats that as a
mistake because it usually means a forgotten assignment or a forgotten `return`.

    types.function f = std.function((), types.void, {
        1 + 2;                      # error: the int value is ignored
        types.int sum = 1 + 2;      # fine: the value is stored
    });

Only `void` calls may be used as statements.
""",
    },
    "E0008": {
        "title": "Not allowed at top level",
        "message": "Only declarations are allowed here.",
        "help": "Move the code into a function.",
        "explain": """\
At the top level of a `.mgl` file only these are allowed:

    use(":/std");                                              # imports
    types.function name = std.function((inputs), out, { ... });   # functions
    types.function std.entry = main;                           # the entry point

Everything else (variables, calls, loops) belongs inside a function body.
""",
    },
    "E0009": {
        "title": "Duplicate name",
        "message": "'{name}' is already declared.",
        "help": "Use a different name, or assign to the existing variable.",
        "explain": """\
A name may only be declared once per block. To change an existing variable, assign
to it without repeating the type:

    types.int x = 1;
    types.int x = 2;    # error: already declared in this block
    x = 2;              # fine
""",
    },
    "E0010": {
        "title": "No entry point",
        "message": "This program has no entry point.",
        "help": "Add `types.function std.entry = main;` at the end of the file.",
        "explain": """\
Every program needs exactly one entry function, which takes no inputs:

    types.function main = std.function((), types.void, {
        io.printLn("Hello, World!");
    });

    types.function std.entry = main;
""",
    },
    "E0011": {
        "title": "Invalid text",
        "message": "{msg}",
        "help": "",
        "explain": """\
The lexer found a character or literal it cannot read:

  * an unterminated string (strings must end on the same line they start)
  * an unknown escape sequence (the valid ones are \\n \\t \\r \\" \\\\)
  * a character Mingle does not use, such as `'`, `%`, `&`, `?` or a typographic quote
  * a malformed number such as `12abc` or `3.`
""",
    },
    "E0012": {
        "title": "Unbalanced brackets",
        "message": "{msg}",
        "help": "",
        "explain": """\
Every `(` needs a `)`, every `[` a `]` and every `{` a `}`. The compiler points at
the bracket that was opened but never closed (or closed without being opened).
An editor with bracket matching makes these much easier to find.
""",
    },
    "E0013": {
        "title": "Number out of range",
        "message": "{msg}",
        "help": "",
        "explain": """\
`types.int` is a signed 64-bit integer: -9223372036854775808 to 9223372036854775807.
Float literals must be finite.
""",
    },
    "E0014": {
        "title": "Library not found",
        "message": "{msg}",
        "help": "",
        "explain": """\
`use(":/name");` loads `compiler/lib/name.mgllib`. The path must start with `:/`,
and the library must exist. Nested libraries use slashes: `use(":/types/string");`.
""",
    },
    "E0015": {
        "title": "Missing return",
        "message": "{msg}",
        "help": "",
        "explain": """\
A function with a non-void output must reach `return(value);` on every path.

`return(x)` only leaves the NEAREST braces, so returning from inside `std.if`
does not leave the function. Return the value of the whole `std.if` instead:

    # WRONG: the inner return only leaves the if-branch
    std.if(done, { return(0); }, {});
    return(compute());

    # RIGHT
    return(std.if(done, { return(0); }, { return(compute()); }));
""",
    },
    "E0016": {
        "title": "Invalid index",
        "message": "{msg}",
        "help": "",
        "explain": """\
Only tuples and arrays can be indexed with `[...]`.

  * Tuple indexes must be constant integers that are in range: `t[0]`, `t[1]`.
  * Array indexes can be any int expression: `a[i + 1]`.
  * To read one character of a string use `types.charAt(s, i)`.
""",
    },
    "E0017": {
        "title": "Unsupported feature",
        "message": "{msg}",
        "help": "",
        "explain": """\
The syntax or feature you used is not implemented by this version of Mingle
(for example structs, `name=value` arguments, or exponent notation in numbers).
""",
    },
    "E0018": {
        "title": "Private compiler name",
        "message": "{msg}",
        "help": "Only `.mgllib` library files may use `core.*`.",
        "explain": """\
Names starting with `core.` are the compiler's internal building blocks. Only
library files (`.mgllib`) may use them; programs (`.mgl`) must use the public
library functions built on top of them.
""",
    },
    "E0023": {
        "title": "Invalid type",
        "message": "Unsupported type expression.",
        "help": "Use a type such as types.int, types.string, types.bool, types.tuple(...).",
        "explain": """\
A type was expected but something else was written. All types are prefixed:

    types.int  types.string  types.bool  types.void  types.float
    types.tuple(types.int, types.string)
    types.array(types.int)
    types.function((types.int a), types.int)

`int`, `string` and `bool` on their own are not types in Mingle.
""",
    },
    "W0001": {
        "title": "Unused variable",
        "message": "{msg}",
        "help": "",
        "explain": """\
A local variable was declared but its value is never read. Remove it, use it, or
start its name with `_` to say it is intentionally unused.
""",
    },
    "W0002": {
        "title": "Unreachable code",
        "message": "{msg}",
        "help": "",
        "explain": """\
Code after `return(...)` or `std.quit()` in the same block never runs. The compiler
skips it entirely (it is not even type-checked).
""",
    },
}


def get_info(code):
    return DIAGNOSTICS_DB.get(code, {"title": "Error", "message": "Unknown error.", "help": "", "explain": ""})


# --------------------------------------------------------------------------
# Helpers: spelling suggestions
# --------------------------------------------------------------------------

def edit_distance(a, b, limit=None):
    if abs(len(a) - len(b)) > (limit if limit is not None else 99):
        return 99
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def suggest(name, candidates):
    """Best 'did you mean' candidate for `name`, or None."""
    best, best_score = None, None
    lowered = name.lower()
    for cand in sorted(set(candidates)):
        if cand == name:
            continue
        score = None
        if cand.lower() == lowered:
            score = 0
        elif cand.endswith("." + name) or name.endswith("." + cand):
            score = 1                                   # forgot / added a library prefix
        else:
            limit = max(1, len(name) // 3)
            d = edit_distance(lowered, cand.lower(), limit)
            if d <= limit:
                score = d + 1
        if score is not None and (best_score is None or score < best_score):
            best, best_score = cand, score
    return best


# --------------------------------------------------------------------------
# Collector
# --------------------------------------------------------------------------

class Collector:
    def __init__(self):
        self.diags: List[Diagnostic] = []
        self.sources: Dict[str, str] = {}
        self._seen = set()

    # -- source text -------------------------------------------------------
    def text_of(self, span: Span) -> Optional[str]:
        """The exact source text covered by a span."""
        src = self.sources.get(span.file)
        if src is None:
            return None
        lines = src.split("\n")
        if not (1 <= span.start_line <= len(lines)):
            return None
        if span.start_line == span.end_line:
            return lines[span.start_line - 1][span.start_col - 1:span.end_col - 1]
        parts = [lines[span.start_line - 1][span.start_col - 1:]]
        for n in range(span.start_line + 1, min(span.end_line, len(lines) + 1)):
            parts.append(lines[n - 1])
        if span.end_line <= len(lines):
            parts.append(lines[span.end_line - 1][:span.end_col - 1])
        return "\n".join(parts)

    # -- adding ------------------------------------------------------------
    def add(self, code, msg="", span=None, label="", labels=None, notes=None, help=None,
            suggestion=None, severity=None, **kwargs):
        info = get_info(code)
        if severity is None:
            severity = "warning" if code.startswith("W") else "error"
        if msg:
            message = msg
        else:
            try:
                message = info["message"].format(msg=msg, **kwargs)
            except (KeyError, IndexError):
                message = info["message"]
        if help is None:
            help = info.get("help") or None
        elif help == "":
            help = None
        key = (code, span.file if span else "", span.start_line if span else 0,
               span.start_col if span else 0, message)
        if key in self._seen:
            return
        self._seen.add(key)
        self.diags.append(Diagnostic(code=code, severity=severity, title=info["title"], message=message,
                                     span=span, help=help, labels=list(labels or []), label=label,
                                     notes=list(notes or []), suggestion=suggestion))

    def warn(self, code, msg="", span=None, **kwargs):
        self.add(code, msg=msg, span=span, severity="warning", **kwargs)

    @property
    def errors(self):
        return [d for d in self.diags if d.severity == "error"]

    @property
    def warnings(self):
        return [d for d in self.diags if d.severity == "warning"]

    def raise_if_errors(self):
        if self.errors:
            raise DiagnosticError(self.diags)


DiagnosticCollector = Collector


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

class Style:
    def __init__(self, enabled):
        self.on = enabled

    def _wrap(self, code, text):
        return f"\033[{code}m{text}\033[0m" if self.on and text else text

    def error(self, t): return self._wrap("1;31", t)
    def warning(self, t): return self._wrap("1;33", t)
    def gutter(self, t): return self._wrap("1;34", t)
    def bold(self, t): return self._wrap("1", t)
    def note(self, t): return self._wrap("1;36", t)
    def help(self, t): return self._wrap("1;32", t)


def use_color(mode="auto", stream=None):
    if mode == "always":
        return True
    if mode == "never":
        return False
    if os.environ.get("NO_COLOR"):
        return False
    stream = stream or sys.stderr
    return hasattr(stream, "isatty") and stream.isatty()


TAB = 4


def _expand(line):
    return line.replace("\t", " " * TAB)


def _col(line, col):
    """1-based source column -> 0-based display column (tabs expanded)."""
    return len(_expand(line[:max(col - 1, 0)]))


def display_path(path):
    try:
        rel = os.path.relpath(path)
        if not rel.startswith(".."):
            return rel
    except ValueError:
        pass
    return path


def _find_source(span, sources):
    src = sources.get(span.file)
    if src is not None:
        return src
    base = os.path.basename(span.file)
    for p, s in sources.items():
        if os.path.basename(p) == base:
            return s
    return None


def _underline_rows(line_text, labels, style, severity):
    """Rows (without gutter) that underline `labels`, which all sit on one source line."""
    paint = style.error if severity == "error" else style.warning
    labels = sorted(labels, key=lambda l: l.span.start_col)
    width = 0
    marks = []                                   # (start, end, char, label)
    for l in labels:
        start = _col(line_text, l.span.start_col)
        if l.span.end_line == l.span.start_line:
            end = _col(line_text, l.span.end_col)
        else:
            end = len(_expand(line_text))
        end = max(end, start + 1)
        marks.append((start, end, "^" if l.primary else "-", l))
        width = max(width, end)
    row = [" "] * width
    for start, end, ch, _ in marks:
        for i in range(start, end):
            row[i] = ch

    def colored(chars):
        out, i = [], 0
        while i < len(chars):
            ch, j = chars[i], i
            while j < len(chars) and chars[j] == ch:
                j += 1
            run = "".join(chars[i:j])
            out.append(paint(run) if ch == "^" else style.gutter(run) if ch == "-" else run)
            i = j
        return "".join(out)

    def text_for(mark):
        return paint(mark[3].text) if mark[3].primary else style.gutter(mark[3].text)

    rows = []
    with_text = [m for m in marks if m[3].text]
    pending = []
    if with_text:
        last = with_text[-1]
        if last is marks[-1]:                    # rightmost mark: text goes inline
            rows.append(colored(row) + " " + text_for(last))
            pending = with_text[:-1]
        else:
            rows.append(colored(row))
            pending = with_text
    else:
        rows.append(colored(row))

    def bars(upto):
        chars = [" "] * (max(m[0] for m in upto) + 1)
        for m in upto:
            chars[m[0]] = "|"
        return "".join(chars)

    pending = list(pending)
    while pending:
        rows.append(style.gutter(bars(pending)))
        cur = pending.pop()
        prefix = (bars(pending) if pending else "").ljust(cur[0])
        rows.append(style.gutter(prefix) + text_for(cur))
    return rows


def _render_one(d, sources, style):
    out = []
    paint = style.error if d.severity == "error" else style.warning
    out.append(f"{paint(f'{d.severity}[{d.code}]')}{style.bold(': ' + d.message)}")

    primary = Label(d.span, d.label, True) if d.span else None
    all_labels = ([primary] if primary else []) + [l for l in d.labels if l.span]
    by_file: Dict[str, List[Label]] = {}
    for l in all_labels:
        by_file.setdefault(l.span.file, []).append(l)

    biggest = max([l.span.start_line for l in all_labels] + [1])
    if d.suggestion and d.suggestion.span:
        biggest = max(biggest, d.suggestion.span.start_line)
    gw = len(str(biggest))
    pad = " " * gw

    first_file = True
    for file, labels in by_file.items():
        src = _find_source(labels[0].span, sources)
        head = next((l for l in labels if l.primary), labels[0])
        arrow = style.gutter("-->" if first_file else ":::")
        out.append(f"{pad}{arrow} {display_path(file)}:{head.span.start_line}:{head.span.start_col}")
        first_file = False
        if src is None:
            continue
        lines = src.split("\n")
        by_line: Dict[int, List[Label]] = {}
        for l in labels:
            by_line.setdefault(l.span.start_line, []).append(l)
        out.append(f"{pad} {style.gutter('|')}")
        prev = None
        for ln in sorted(by_line):
            if not (1 <= ln <= len(lines)):
                continue
            if prev is not None:
                if ln - prev == 2:
                    mid = prev + 1
                    out.append(f"{style.gutter(str(mid).rjust(gw))} {style.gutter('|')} "
                               f"{_expand(lines[mid - 1].rstrip())}".rstrip())
                elif ln - prev > 2:
                    out.append(style.gutter("..."))
            text = lines[ln - 1].rstrip("\r")
            out.append(f"{style.gutter(str(ln).rjust(gw))} {style.gutter('|')} {_expand(text)}")
            for row in _underline_rows(text, by_line[ln], style, d.severity):
                out.append(f"{pad} {style.gutter('|')} {row}")
            prev = ln

    if d.suggestion and d.suggestion.span:
        s = d.suggestion
        src = _find_source(s.span, sources)
        if src is not None:
            lines = src.split("\n")
            if 1 <= s.span.start_line <= len(lines) and s.span.start_line == s.span.end_line:
                text = lines[s.span.start_line - 1].rstrip("\r")
                new = text[:s.span.start_col - 1] + s.replacement + text[s.span.end_col - 1:]
                out.append(f"{pad} {style.gutter('=')} {style.help('help')}: {s.message or 'try this'}")
                out.append(f"{pad} {style.gutter('|')}")
                out.append(f"{style.gutter(str(s.span.start_line).rjust(gw))} {style.gutter('|')} {_expand(new)}")
                start = _col(new, s.span.start_col)
                width = max(len(_expand(s.replacement)), 1)
                mark = "+" if s.span.end_col == s.span.start_col else "~"
                out.append(f"{pad} {style.gutter('|')} {' ' * start}{style.help(mark * width)}")
    for n in d.notes:
        lines = n.split("\n")
        out.append(f"{pad} {style.gutter('=')} {style.note('note')}: {lines[0]}")
        for extra in lines[1:]:
            out.append(f"{pad}   {extra}")
    if d.help:
        lines = d.help.split("\n")
        out.append(f"{pad} {style.gutter('=')} {style.help('help')}: {lines[0]}")
        for extra in lines[1:]:
            out.append(f"{pad}   {extra}")
    return out


MAX_SHOWN = 30


def render(diags, sources=None, is_json=False, color="never"):
    sources = sources or {}
    if is_json:
        def span_dict(s):
            return {"file": s.file, "line": s.start_line, "column": s.start_col,
                    "end_line": s.end_line, "end_column": s.end_col}
        items = []
        for d in diags:
            item = {"code": d.code, "severity": d.severity, "title": d.title, "message": d.message,
                    "file": d.span.file if d.span else "", "line": d.span.start_line if d.span else 0,
                    "column": d.span.start_col if d.span else 0,
                    "end_line": d.span.end_line if d.span else 0,
                    "end_column": d.span.end_col if d.span else 0,
                    "label": d.label,
                    "labels": [{**span_dict(l.span), "text": l.text} for l in d.labels if l.span],
                    "notes": d.notes, "help": d.help}
            if d.suggestion:
                item["suggestion"] = {**span_dict(d.suggestion.span), "replacement": d.suggestion.replacement,
                                      "message": d.suggestion.message}
            items.append(item)
        return json.dumps({"diagnostics": items,
                           "errors": sum(d.severity == "error" for d in diags),
                           "warnings": sum(d.severity == "warning" for d in diags)}, indent=2)

    style = Style(color is True or color == "always")
    out = []
    shown = diags[:MAX_SHOWN]
    for d in shown:
        out.extend(_render_one(d, sources, style))
        out.append("")
    if len(diags) > len(shown):
        out.append(f"... and {len(diags) - len(shown)} more diagnostics not shown")
        out.append("")
    errors = sum(d.severity == "error" for d in diags)
    warnings = sum(d.severity == "warning" for d in diags)
    if errors:
        plural = "error" if errors == 1 else "errors"
        tail = f"; {warnings} warning{'s' if warnings != 1 else ''} emitted" if warnings else ""
        out.append(style.error("error") + style.bold(f": aborting due to {errors} previous {plural}{tail}"))
    elif warnings:
        out.append(style.warning("warning") + style.bold(f": {warnings} warning{'s' if warnings != 1 else ''} emitted"))
    codes = sorted({d.code for d in diags if d.severity == "error" and get_info(d.code).get("explain")})
    if codes:
        out.append("")
        shown_codes = ", ".join(codes[:6]) + (", ..." if len(codes) > 6 else "")
        out.append(f"Some errors have detailed explanations: {shown_codes}.")
        out.append(f"For more information about an error, try `mglc --explain {codes[0]}`.")
    return "\n".join(out)


def explain(code):
    code = code.upper()
    if code not in DIAGNOSTICS_DB:
        known = ", ".join(sorted(DIAGNOSTICS_DB))
        guess = suggest(code, DIAGNOSTICS_DB.keys())
        extra = f" Did you mean {guess}?" if guess else ""
        return f"error: no such error code `{code}`.{extra}\nKnown codes: {known}"
    info = DIAGNOSTICS_DB[code]
    return f"{code}: {info['title']}\n\n{info['explain'].rstrip()}\n"