"""Recursive descent parser. Types are parsed as expressions and interpreted later."""
from dataclasses import dataclass

from lexer import tokenize


class CompileError(Exception):
    pass


@dataclass
class Node:
    kind: str          # int str name call index block group binary unary decl assign expr
    value: object = None
    items: tuple = ()
    line: int = 0
    file: str = ""


LEVELS = [("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="), ("+", "-"), ("*", "/")]
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "": ""}


class Parser:
    def __init__(self, source, file):
        self.file = file
        try:
            self.tokens = list(tokenize(source))
        except SyntaxError as error:
            raise CompileError(f"{file}:{error}")
        self.pos = 0

    @property
    def token(self):
        return self.tokens[self.pos]

    def node(self, kind, value=None, items=(), line=None):
        return Node(kind, value, tuple(items), line or self.token.line, self.file)

    def fail(self, message):
        raise CompileError(f"{self.file}:{self.token.line}:{self.token.column}: {message}")

    def accept(self, text):
        if self.token.kind == "PUNCT" and self.token.text == text:
            self.pos += 1
            return True
        return False

    def expect(self, text):
        if not self.accept(text):
            self.fail(f"expected '{text}', found '{self.token.text or 'end of file'}'")

    def program(self):
        statements = []
        while self.token.kind != "EOF":
            statements.append(self.statement())
        return statements

    def statement(self):
        line = self.token.line
        first = self.expression()
        if self.token.kind == "NAME":                      # type name = value;
            name = self.dotted()
            self.expect("=")
            result = self.node("decl", name, (first, self.expression()), line)
        elif self.accept("="):
            if first.kind == "name":
                result = self.node("assign", first.value, (self.expression(),), line)
            elif first.kind == "index":
                result = self.node("assign_index", None, (first, self.expression()), line)
            else:
                self.fail("only a name or an indexed element can be assigned to")
        else:
            result = self.node("expr", None, (first,), line)
        self.expect(";")
        return result

    def dotted(self):
        if self.token.kind != "NAME":
            self.fail("expected a name")
        parts = [self.token.text]
        self.pos += 1
        while self.accept("."):
            if self.token.kind != "NAME":
                self.fail("expected a name after '.'")
            parts.append(self.token.text)
            self.pos += 1
        return ".".join(parts)

    def expression(self, level=0):
        if level == len(LEVELS):
            return self.unary()
        left = self.expression(level + 1)
        while self.token.kind == "PUNCT" and self.token.text in LEVELS[level]:
            operator, line = self.token.text, self.token.line
            self.pos += 1
            left = self.node("binary", operator, (left, self.expression(level + 1)), line)
        return left

    def unary(self):
        line = self.token.line
        for operator in ("-",):
            if self.accept(operator):
                return self.node("unary", operator, (self.unary(),), line)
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
        """Comma separated entries up to ')'. 'type name' pairs become param nodes."""
        result = []
        while not self.accept(")"):
            item = self.expression()
            if self.token.kind == "PUNCT" and self.token.text == "=":
                self.pos += 1
                value = self.expression()
                item = self.node("assign", item.value, (value,))
            if self.token.kind == "NAME":
                item = self.node("param", self.token.text, (item,), item.line)
                self.pos += 1
            result.append(item)
            if not self.accept(","):
                self.expect(")")
                break
        return result

    def primary(self):
        token = self.token
        if token.kind == "FLOAT":
            self.pos += 1
            return self.node("float", float(token.text), line=token.line)
        if token.kind == "NUMBER":
            self.pos += 1
            return self.node("int", int(token.text), line=token.line)
        if token.kind == "STRING":
            self.pos += 1
            text, chars = token.text[1:-1], []
            i = 0
            while i < len(text):
                if text[i] == "\\":
                    if text[i + 1] not in ESCAPES:
                        self.fail(f"unknown escape \\{text[i + 1]}")
                    chars.append(ESCAPES[text[i + 1]])
                    i += 2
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
        self.fail(f"unexpected '{token.text or 'end of file'}'")
