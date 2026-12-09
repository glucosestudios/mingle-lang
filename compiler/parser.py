from dataclasses import dataclass
from typing import Optional

from lexer import tokenize
from diagnostics import (Collector, CompileError, DiagnosticError, Label, Span,  # noqa: F401  (re-exported)
                         Suggestion)


@dataclass
class Node:
    kind: str
    value: object = None
    items: tuple = ()
    file: str = ""
    line: int = 0
    col: int = 0
    end_line: int = 0
    end_col: int = 0
    aux: Optional[Span] = None      # binary/unary: the operator; call: the "(...)"; decl/param/assign: the name


def span_of(node):
    return Span(node.file, node.line, node.col, node.end_line or node.line,
                node.end_col if node.end_col > 0 else node.col + 1)


def aux_span(node):
    return node.aux if node.aux is not None else span_of(node)


LEVELS = [("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="), ("+", "-"), ("*", "/")]
ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "r": "\r"}
MAX_PARSE_ERRORS = 40

# Words from other languages, and what to write in Mingle instead.
FOREIGN = {
    "if": ("Mingle has no `if` statement",
           "`if` is a library function: std.if(condition, { ...then... }, { ...else... });"),
    "else": ("`else` is not a keyword in Mingle",
             "the else branch is the third input of `std.if(condition, { then }, { else })`"),
    "elif": ("`elif` is not a keyword in Mingle", "nest another std.if inside the else block"),
    "while": ("Mingle has no `while` statement",
              "`while` is a library function: std.while({ return(condition); }, { ...body... });"),
    "for": ("Mingle has no `for` loop",
            "use std.while with a counter variable, or write a recursive function"),
    "loop": ("Mingle has no `loop` keyword", "use std.while({ return(true); }, { ... })"),
    "break": ("Mingle has no `break`",
              "make the std.while condition false and guard the remaining work with std.if"),
    "continue": ("Mingle has no `continue`", "guard the rest of the loop body with std.if"),
    "let": ("Mingle has no `let`", "declare variables with their type: `types.int x = 0;`"),
    "var": ("Mingle has no `var`", "declare variables with their type: `types.int x = 0;`"),
    "const": ("Mingle has no `const`", "declare variables with their type: `types.int x = 0;`"),
    "fn": ("Mingle has no `fn` keyword",
           "declare functions as `types.function name = std.function((types.int a), types.int, { ... });`"),
    "func": ("Mingle has no `func` keyword",
             "declare functions as `types.function name = std.function((types.int a), types.int, { ... });`"),
    "function": ("`function` on its own is not a keyword in Mingle",
                 "declare functions as `types.function name = std.function((types.int a), types.int, { ... });`"),
    "def": ("Mingle has no `def` keyword",
            "declare functions as `types.function name = std.function((types.int a), types.int, { ... });`"),
    "null": ("Mingle has no null value", "return a `(value, ok)` tuple instead, like types.tryCast does"),
    "nil": ("Mingle has no nil value", "return a `(value, ok)` tuple instead, like types.tryCast does"),
    "switch": ("Mingle has no `switch`", "chain std.if calls: std.if(a, { ... }, { return(std.if(b, ...)); })"),
    "match": ("Mingle has no `match`", "chain std.if calls: std.if(a, { ... }, { return(std.if(b, ...)); })"),
    "try": ("Mingle has no exceptions",
            "operations that can fail have a `try` version returning `(value, ok)`, e.g. types.tryCast"),
    "catch": ("Mingle has no exceptions",
              "operations that can fail have a `try` version returning `(value, ok)`, e.g. types.tryCast"),
    "throw": ("Mingle has no exceptions", "stop the program with os.exit(code), or return a `(value, ok)` tuple"),
    "import": ("Mingle has no `import`", 'load a library with use(":/name");'),
    "include": ("Mingle has no `include`", 'load a library with use(":/name");'),
    "class": ("Mingle has no classes", "group values with types.tuple(...) and write functions that take them"),
    "struct": ("Mingle has no `struct` keyword", "group values with types.tuple(...)"),
}


class ParseError(Exception):
    """Internal: the diagnostic has already been recorded; unwind to the next statement."""


def describe(tok):
    if tok.kind == "EOF":
        return "the end of the file"
    if tok.kind == "STRING":
        return "a string literal"
    if tok.kind in ("NUMBER", "FLOAT"):
        return f"the number `{tok.text}`"
    if tok.kind == "NAME":
        return f"the name `{tok.text}`"
    return f"`{tok.text}`"


CLOSERS = {"(": ")", "[": "]", "{": "}"}


class Parser:
    def __init__(self, source, file, collector: Collector):
        self.file = file
        self.collector = collector
        self.source = source
        collector.sources.setdefault(file, source)
        issues = []
        self.tokens = list(tokenize(source, issues))
        if issues:
            for i in issues:
                collector.add(i.code, msg=i.message, span=Span(file, i.line, i.column, i.line, i.column + i.length),
                              label=i.label, help=i.help, notes=i.notes)
            raise DiagnosticError(collector.diags)
        self.pos = 0
        self.prev = self.tokens[0]
        self.hint = None
        self.open = []                       # stack of currently open bracket tokens

    # ------------------------------------------------------------------ tokens
    @property
    def tok(self):
        return self.tokens[self.pos]

    def peek(self, n=1):
        return self.tokens[min(self.pos + n, len(self.tokens) - 1)]

    def advance(self):
        tok = self.tokens[self.pos]
        self.prev = tok
        if tok.kind != "EOF":
            self.pos += 1
        self.hint = None
        return tok

    def accept(self, text):
        if self.tok.kind == "PUNCT" and self.tok.text == text:
            self.advance()
            return True
        return False

    def at(self, text):
        return self.tok.kind == "PUNCT" and self.tok.text == text

    # ------------------------------------------------------------------ spans
    def tspan(self, tok):
        return Span(self.file, tok.line, tok.column, tok.line, tok.end_column)

    def make(self, kind, value, items, start_line, start_col, aux=None):
        end = self.prev
        return Node(kind, value, tuple(items), self.file, start_line, start_col, end.line, end.end_column, aux)

    def node_at(self, kind, value, items, tok, aux=None):
        return self.make(kind, value, items, tok.line, tok.column, aux)

    # ------------------------------------------------------------------ errors
    def fail(self, code, msg, span, label="", labels=None, notes=None, help=None, suggestion=None):
        self.collector.add(code, msg=msg, span=span, label=label, labels=labels, notes=notes, help=help,
                           suggestion=suggestion)
        if len(self.collector.errors) >= MAX_PARSE_ERRORS:
            raise DiagnosticError(self.collector.diags)
        raise ParseError()

    def unclosed(self, opener, closer, found_context=""):
        """The closing bracket for `opener` is missing."""
        tok = self.tok
        labels = [Label(self.tspan(opener), f"unclosed `{opener.text}`")]
        if tok.kind == "EOF":
            self.fail("E0012", f"this `{opener.text}` is never closed", self.tspan(opener),
                      label=f"`{opener.text}` opened here, but the file ends before a matching `{closer}`",
                      labels=[Label(Span(self.file, tok.line, max(tok.column - 1, 1), tok.line, max(tok.column, 2)),
                                    f"expected `{closer}` before the end of the file")],
                      help=f"add the missing `{closer}`")
        self.fail("E0001", f"expected {found_context or f'`{closer}`'}, found {describe(tok)}", self.tspan(tok),
                  label=f"expected {found_context or f'`{closer}`'} here",
                  labels=[Label(self.tspan(opener), f"the `{opener.text}` opened here is not closed yet")])

    def expect(self, text, opener=None):
        if self.accept(text):
            return
        if opener is not None:
            self.unclosed(opener, text)
        tok = self.tok
        self.fail("E0001", f"expected `{text}`, found {describe(tok)}", self.tspan(tok),
                  label=f"expected `{text}` here")

    def expect_semi(self):
        if self.accept(";"):
            return
        tok, prev = self.tok, self.prev
        at_boundary = tok.kind == "EOF" or tok.line > prev.line or self.at("}")
        if at_boundary:
            here = Span(self.file, prev.line, prev.end_column, prev.line, prev.end_column + 1)
            self.fail("E0001", "expected `;` at the end of this statement", here,
                      label="expected `;` here",
                      labels=[],
                      help="every statement in Mingle ends with a semicolon",
                      suggestion=Suggestion(Span(self.file, prev.line, prev.end_column, prev.line, prev.end_column),
                                            ";", "add the missing semicolon"))
        if tok.kind == "PUNCT" and tok.text == "=":
            self.fail("E0001", "chained assignment is not supported", self.tspan(tok),
                      label="assignment is a statement, not a value",
                      help="write each assignment as its own statement: `a = 1;` then `b = a;`")
        self.fail("E0001", f"expected `;`, found {describe(tok)}", self.tspan(tok),
                  label="unexpected token here",
                  labels=[Label(self.tspan(prev), "the statement seems to end here")],
                  help="statements end with `;`. If you meant to continue the expression, "
                       "a comma or operator may be missing")

    # ------------------------------------------------------------------ recovery
    def synchronize(self, start):
        """Skip to the end of the broken statement so parsing can continue."""
        depth = 0
        while self.tok.kind != "EOF":
            tok = self.tok
            if tok.kind == "PUNCT":
                if tok.text in "({[":
                    depth += 1
                elif tok.text in ")]":
                    depth = max(depth - 1, 0)
                elif tok.text == "}":
                    if depth == 0:
                        return                      # belongs to the enclosing block
                    depth -= 1
                elif tok.text == ";" and depth == 0:
                    self.advance()
                    return
            self.advance()

    def statement_recovering(self):
        start, saved_open = self.pos, len(self.open)
        try:
            return self.statement()
        except ParseError:
            del self.open[saved_open:]
            self.synchronize(start)
            return None

    # ------------------------------------------------------------------ grammar
    def program(self):
        stmts = []
        while self.tok.kind != "EOF":
            start = self.pos
            stmt = self.statement_recovering()
            if stmt is not None:
                stmts.append(stmt)
            elif self.pos == start:
                self.advance()                    # always make progress
        if self.collector.errors:
            raise DiagnosticError(self.collector.diags)
        return stmts

    def statement(self):
        start = self.tok
        first = self.expression()
        tok = self.tok
        if tok.kind == "NAME":
            if tok.text in ("and", "or"):
                self.fail("E0001", f"`{tok.text}` is not an operator in Mingle", self.tspan(tok),
                          label="not an operator",
                          help=f"use `{'&&' if tok.text == 'and' else '||'}` instead")
            if tok.line > self.prev.line:
                self.expect_semi()                 # the next line starts a new statement: `;` was forgotten
            name, name_span = self.dotted()
            if not self.at("="):
                tok = self.tok
                if tok.kind == "PUNCT" and tok.text == ";":
                    self.fail("E0001", f"the declaration of `{name}` has no value", self.tspan(tok),
                              label="expected `= value` before the `;`",
                              labels=[Label(name_span, "declared here")],
                              help="every declaration needs a starting value, e.g. `types.int count = 0;`")
                self.fail("E0001", f"expected `=` after the name `{name}`, found {describe(tok)}", self.tspan(tok),
                          label="expected `=` here",
                          labels=[Label(name_span, "the variable being declared")],
                          help=f"declarations look like `types.int {name} = 0;`")
            self.advance()
            self.hint = "after `=`"
            value = self.expression()
            result = self.make("decl", name, (first, value), start.line, start.column, name_span)
        elif self.accept("="):
            self.hint = "after `=`"
            rhs = self.expression()
            if first.kind == "name":
                result = self.make("assign", first.value, (rhs,), start.line, start.column, span_of(first))
            elif first.kind == "index":
                result = self.make("assign_index", None, (first, rhs), start.line, start.column)
            else:
                what = {"call": "the result of a function call", "int": "a number", "float": "a number",
                        "str": "a string literal", "binary": "an expression", "unary": "an expression",
                        "block": "a block", "group": "a group of values"}.get(first.kind, "this expression")
                self.fail("E0006", f"cannot assign to {what}", span_of(first),
                          label="this cannot be assigned to",
                          help="only a variable name (`x = 1;`) or an array element (`a[i] = 1;`) can be on the left of `=`")
        else:
            result = self.make("expr", None, (first,), start.line, start.column)
        self.expect_semi()
        result.end_line, result.end_col = self.prev.line, self.prev.end_column
        return result

    def dotted(self):
        if self.tok.kind != "NAME":
            tok = self.tok
            self.fail("E0001", f"expected a name, found {describe(tok)}", self.tspan(tok), label="expected a name")
        first = self.advance()
        parts, last = [first.text], first
        while self.at("."):
            dot = self.tok
            nxt = self.peek()
            if nxt.kind != "NAME":
                self.advance()
                self.fail("E0001", "expected a name after `.`", self.tspan(nxt if nxt.kind != "EOF" else dot),
                          label="expected a name here",
                          labels=[Label(self.tspan(dot), "after this `.`")])
            self.advance()
            last = self.advance()
            parts.append(last.text)
        return ".".join(parts), Span(self.file, first.line, first.column, last.line, last.end_column)

    def check_compound(self, optok):
        """Catch `x += 1`, `x++`, `x--` which Mingle does not have."""
        nxt = self.peek()
        adjacent = nxt.line == optok.line and nxt.column == optok.end_column
        if optok.text in "+-*/" and nxt.kind == "PUNCT" and nxt.text == "=" and adjacent:
            self.fail("E0001", f"compound assignment `{optok.text}=` is not supported", Span(
                self.file, optok.line, optok.column, optok.line, nxt.end_column),
                label="no compound assignment in Mingle",
                help=f"write it out in full: `x = x {optok.text} 1;`")
        if optok.text in "+-" and nxt.kind == "PUNCT" and nxt.text == optok.text and adjacent:
            after = self.peek(2)
            if optok.text == "+" or (after.kind == "PUNCT" and after.text in (";", ")", ",")):
                op = optok.text * 2
                self.fail("E0001", f"`{op}` is not supported", Span(
                    self.file, optok.line, optok.column, optok.line, nxt.end_column),
                    label=f"no `{op}` operator in Mingle",
                    help=f"write `x = x {optok.text} 1;` instead")

    def expression(self, level=0):
        if level == len(LEVELS):
            return self.unary()
        left = self.expression(level + 1)
        while True:
            tok = self.tok
            if tok.kind == "PUNCT" and tok.text in LEVELS[level]:
                self.check_compound(tok)
                self.advance()
                right = self.expression(level + 1)
                left = self.make("binary", tok.text, (left, right), left.line, left.col, self.tspan(tok))
            elif level == 0 and tok.kind == "NAME" and tok.text in ("and", "or"):
                self.fail("E0001", f"`{tok.text}` is not an operator in Mingle", self.tspan(tok),
                          label="not an operator",
                          help=f"use `{'&&' if tok.text == 'and' else '||'}` instead")
            else:
                return left

    def unary(self):
        start = self.tok
        for op in ("-", "!"):
            if self.at(op):
                optok = self.advance()
                operand = self.unary()
                return self.node_at("unary", op, (operand,), start, self.tspan(optok))
        value = self.primary()
        while True:
            if self.at("("):
                opener = self.advance()
                self.open.append(opener)
                callee = value.value if value.kind == "name" else None
                args = self.items(opener, callee)
                self.open.pop()
                value = self.make("call", None, (value, *args), value.line, value.col,
                                  Span(self.file, opener.line, opener.column, self.prev.line, self.prev.end_column))
            elif self.at("["):
                opener = self.advance()
                self.open.append(opener)
                self.hint = "inside `[ ]`"
                index = self.expression()
                self.expect("]", opener)
                self.open.pop()
                value = self.make("index", None, (value, index), value.line, value.col)
            else:
                return value

    def items(self, opener, callee=None):
        result = []
        while True:
            if self.accept(")"):
                return result
            item = self.expression()
            if self.tok.kind == "NAME":
                nametok = self.advance()
                item = self.make("param", nametok.text, (item,), item.line, item.col, self.tspan(nametok))
            elif self.at("=") and item.kind == "name":
                eq = self.tok
                if callee == "types.struct":
                    self.fail("E0017", "structs are not supported by this version of Mingle", self.tspan(eq),
                              label=f"`{item.value}=value` field syntax",
                              labels=[Label(span_of(item), "field name")],
                              help="group values with `types.tuple(...)` and read them with constant indexes `t[0]`")
                self.fail("E0017", "named arguments are not supported", self.tspan(eq),
                          label="`name=value` is not Mingle syntax",
                          labels=[Label(span_of(item), "argument name")],
                          help="pass the inputs in order, without names: `f(1, 2)`")
            result.append(item)
            if self.accept(","):
                continue
            if self.accept(")"):
                return result
            self.unclosed(opener, ")", "`,` or `)`")

    def primary(self):
        tok = self.tok
        if tok.kind == "NUMBER":
            self.advance()
            return self.node_at("int", int(tok.text), (), tok)
        if tok.kind == "FLOAT":
            self.advance()
            value = float(tok.text)
            if value in (float("inf"), float("-inf")):
                self.fail("E0013", f"the number {tok.text[:24]}... is too large for a float", self.tspan(tok),
                          label="larger than the biggest 64-bit float (about 1.8e308)")
            return self.node_at("float", value, (), tok)
        if tok.kind == "STRING":
            self.advance()
            return self.node_at("str", self.unescape(tok), (), tok)
        if tok.kind == "NAME":
            return self.name_expression()
        if tok.kind == "PUNCT" and tok.text == "(":
            opener = self.advance()
            self.open.append(opener)
            items = self.items(opener)
            self.open.pop()
            if len(items) == 1 and items[0].kind != "param":
                return items[0]
            return self.node_at("group", None, items, tok)
        if tok.kind == "PUNCT" and tok.text == "{":
            opener = self.advance()
            self.open.append(opener)
            body = []
            while not self.accept("}"):
                if self.tok.kind == "EOF":
                    self.unclosed(opener, "}")
                stmt = self.statement_recovering()
                if stmt is not None:
                    body.append(stmt)
            self.open.pop()
            return self.node_at("block", None, body, tok)
        self.unexpected(tok)

    def name_expression(self):
        tok = self.tok
        nxt = self.peek()
        single = not (nxt.kind == "PUNCT" and nxt.text == ".")
        if single and tok.text in FOREIGN:
            what, help_ = FOREIGN[tok.text]
            self.fail("E0001", what, self.tspan(tok), label=f"`{tok.text}` is not part of Mingle", help=help_)
        if single and tok.text == "return" and not (nxt.kind == "PUNCT" and nxt.text == "("):
            self.fail("E0001", "`return` is written like a function call", self.tspan(tok),
                      label="expected `(` after `return`",
                      help="write `return(value);`, or `std.quit();` to leave a block without a value")
        name, span = self.dotted()
        return Node("name", name, (), self.file, span.start_line, span.start_col, span.end_line, span.end_col)

    def unexpected(self, tok):
        where = f" {self.hint}" if self.hint else ""
        if tok.kind == "PUNCT" and tok.text in (")", "]", "}"):
            labels = []
            if self.open:
                op = self.open[-1]
                labels.append(Label(self.tspan(op), f"this `{op.text}` is still open"))
            self.fail("E0012", f"unexpected closing `{tok.text}`", self.tspan(tok),
                      label="no matching opening bracket" if not labels else "closes nothing here",
                      labels=labels,
                      help="check that every `(`, `[` and `{` has exactly one matching closing bracket")
        if tok.kind == "EOF":
            self.fail("E0001", f"expected an expression{where}, but the file ended", self.tspan(tok),
                      label="the file ends here",
                      help="the previous statement or block is unfinished")
        help_ = None
        if tok.kind == "PUNCT" and tok.text == ";":
            help_ = "a value is missing before this `;`"
        elif tok.kind == "PUNCT" and tok.text in ("*", "/", "&&", "||", "==", "!=", "<", ">", "<=", ">="):
            help_ = f"the operator `{tok.text}` needs a value on its left side"
        elif tok.kind == "PUNCT" and tok.text == "+":
            help_ = "there is no unary `+`; just write the number"
        elif tok.kind == "PUNCT" and tok.text == ",":
            help_ = "a value is missing before this comma"
        elif tok.kind == "PUNCT" and tok.text == ".":
            help_ = "a `.` must sit between two parts of a name, like `io.printLn`"
        self.fail("E0001", f"expected an expression{where}, found {describe(tok)}", self.tspan(tok),
                  label="expected a value here", help=help_)

    def unescape(self, tok):
        text = tok.text[1:-1]
        chars, i = [], 0
        while i < len(text):
            if text[i] == "\\":
                nxt = text[i + 1] if i + 1 < len(text) else ""
                if nxt in ESCAPES:
                    chars.append(ESCAPES[nxt])
                    i += 2
                else:
                    col = tok.column + 1 + i
                    self.fail("E0011", f"unknown escape sequence `\\{nxt}`",
                              Span(self.file, tok.line, col, tok.line, col + 2),
                              label="not a valid escape",
                              help='the valid escapes are \\n \\t \\r \\" and \\\\ ; write \\\\ for a literal backslash')
            else:
                chars.append(text[i])
                i += 1
        return "".join(chars)