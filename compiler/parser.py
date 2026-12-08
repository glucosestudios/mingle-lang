from dataclasses import dataclass
from lexer import tokenize
from diagnostics import DiagnosticError, Collector, Span

@dataclass
class Node:
    kind: str
    value: object = None
    items: tuple = ()
    file: str = ""
    line: int = 0
    col: int = 0

LEVELS = [("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="), ("+", "-"), ("*", "/")]
ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "r": "\r"}

class Parser:
    def __init__(self, source, file, collector: Collector):
        self.file = file
        self.collector = collector
        try:
            self.tokens = list(tokenize(source))
        except SyntaxError as e:
            parts = str(e).split(":")
            ln = int(parts[0]) if parts[0].strip().isdigit() else 1
            cl = int(parts[1]) if len(parts) > 1 and parts[1].strip().isdigit() else 1
            msg = parts[2].strip() if len(parts) > 2 else str(e)
            self.collector.add("E0001", msg=msg, span=Span(file=file, start_line=ln, start_col=cl))
            raise DiagnosticError(self.collector.diags)
        self.pos = 0

    @property
    def tok(self):
        return self.tokens[self.pos]

    def node(self, kind, value=None, items=(), line=None):
        return Node(kind, value, tuple(items), self.file, line or self.tok.line, self.tok.column)

    def fail(self, code, msg, **kwargs):
        self.collector.add(code, msg=msg, span=Span(file=self.file, start_line=self.tok.line, start_col=self.tok.column), **kwargs)
        raise DiagnosticError(self.collector.diags)

    def accept(self, text):
        if self.tok.kind == "PUNCT" and self.tok.text == text:
            self.pos += 1
            return True
        return False

    def expect(self, text):
        if not self.accept(text):
            self.fail("E0001", msg=f"expected '{text}', found '{self.tok.text or 'end of file'}'")

    def program(self):
        stmts = []
        while self.tok.kind != "EOF":
            stmts.append(self.statement())
        return stmts

    def statement(self):
        line = self.tok.line
        first = self.expression()
        if self.tok.kind == "NAME":
            name = self.dotted()
            self.expect("=")
            result = self.node("decl", name, (first, self.expression()), line)
        elif self.accept("="):
            if first.kind == "name":
                result = self.node("assign", first.value, (self.expression(),), line)
            elif first.kind == "index":
                result = self.node("assign_index", None, (first, self.expression()), line)
            else:
                self.fail("E0006", msg="only a name or an indexed element can be assigned to")
        else:
            result = self.node("expr", None, (first,), line)
        self.expect(";")
        return result

    def dotted(self):
        if self.tok.kind != "NAME":
            self.fail("E0001", msg="expected a name")
        parts = [self.tok.text]
        self.pos += 1
        while self.accept("."):
            if self.tok.kind != "NAME":
                self.fail("E0001", msg="expected a name after '.'")
            parts.append(self.tok.text)
            self.pos += 1
        return ".".join(parts)

    def expression(self, level=0):
        if level == len(LEVELS):
            return self.unary()
        left = self.expression(level + 1)
        while self.tok.kind == "PUNCT" and self.tok.text in LEVELS[level]:
            op = self.tok.text
            self.pos += 1
            left = self.node("binary", op, (left, self.expression(level + 1)), self.tok.line)
        return left

    def unary(self):
        line = self.tok.line
        for op in ("-", "!"):
            if self.accept(op):
                return self.node("unary", op, (self.unary(),), line)
        value = self.primary()
        while True:
            if self.accept("("):
                value = self.node("call", None, (value, *self.items()), value.line)
            elif self.accept("["):
                index = self.expression()
                self.expect("]")
                value = self.node("index", None, (value, index), value.line)
            else:
                return value

    def items(self):
        result = []
        while not self.accept(")"):
            item = self.expression()
            if self.tok.kind == "NAME":
                item = self.node("param", self.tok.text, (item,), item.line)
                self.pos += 1
            result.append(item)
            if not self.accept(","):
                self.expect(")")
                break
        return result

    def primary(self):
        token = self.tok
        if token.kind == "NUMBER":
            self.pos += 1
            return self.node("int", int(token.text), line=token.line)
        if token.kind == "STRING":
            self.pos += 1
            text = token.text[1:-1]
            chars, i = [], 0
            while i < len(text):
                if text[i] == "\\":
                    if i + 1 < len(text) and text[i + 1] in ESCAPES:
                        chars.append(ESCAPES[text[i + 1]])
                        i += 2
                    else:
                        self.fail("E0001", msg=f"unknown escape {text[i+1:i+2]}")
                else:
                    chars.append(text[i])
                    i += 1
            return self.node("str", "".join(chars), line=token.line)
        if token.kind == "NAME":
            return self.node("name", self.dotted(), line=token.line)
        if self.accept("("):
            items = self.items()
            if len(items) == 1 and items[0].kind != "param":
                return items[0]
            return self.node("group", None, items, token.line)
        if self.accept("{"):
            body = []
            while not self.accept("}"):
                body.append(self.statement())
            return self.node("block", None, body, token.line)
        self.fail("E0001", msg=f"unexpected '{token.text or 'end of file'}'")